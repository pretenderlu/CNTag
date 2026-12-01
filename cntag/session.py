"""Saved scan sessions: what a scan found and what the user decided, per library.

Confirming albums is the slow, manual part of restoring a large library, so
its results outlive the window: they are written to
`<settings dir>/sessions/<hash of the library path>.json` and restored the
next time the library is opened. Each result carries a signature of the
files it was computed from (name, size, modification time); a result whose
files changed since is dropped and rescanned.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import asdict
from pathlib import Path

from .models import AlbumGroup, AlbumResult, Candidate, Row, Track
from .settings import settings_path

SESSION_VERSION = 1
# Results worth keeping across scans. "unmatched" and "error" are retried.
_REUSABLE_STATUSES = frozenset({"matched", "needs_confirm"})


def session_path(library: Path) -> Path:
    try:
        resolved = str(Path(library).resolve())
    except OSError:
        resolved = str(library)
    key = hashlib.sha1(os.path.normcase(resolved).encode("utf-8")).hexdigest()[:16]
    return settings_path().parent / "sessions" / f"{key}.json"


def files_signature(files) -> str:
    """Fingerprint of a set of files as they are on disk now, or "" when one
    of them is missing or unreadable."""
    digest = hashlib.sha1()
    try:
        for path in sorted(str(f) for f in files):
            st = os.stat(path)
            digest.update(f"{path}|{st.st_size}|{st.st_mtime_ns}\n".encode("utf-8"))
    except OSError:
        return ""
    return digest.hexdigest()


def is_current(result: AlbumResult) -> bool:
    """The files are still exactly as they were when the result was computed."""
    return bool(result.signature) and files_signature(result.group.files) == result.signature


def is_reusable(result: AlbumResult) -> bool:
    """A current result an incremental scan keeps instead of scanning again."""
    if result.stale or (result.incomplete and not result.applied):
        return False
    return result.applied or result.status in _REUSABLE_STATUSES


def snapshot_result(result: AlbumResult) -> dict:
    """Cheap copy of a result's current state, to be taken on the thread that
    owns the results (rows are copied, since the UI edits them in place;
    candidates are referenced, since they are never modified once listed).
    A matched album keeps only the candidate it was matched to; one still
    waiting for confirmation keeps them all."""
    group = result.group
    candidates = list(result.candidates)
    if result.chosen is not None and (result.status == "matched" or result.chosen not in candidates):
        candidates = [result.chosen]
    return {
        "folder": str(group.folder),
        "files": [str(f) for f in group.files],
        "disc_of": {str(f): d for f, d in group.disc_of.items()},
        "kind": group.kind,
        "label": group.label,
        "artist_hint": group.artist_hint,
        "status": result.status,
        "rows": [Row.from_dict(row).to_dict() for row in result.rows],
        "candidates": candidates,
        "chosen": candidates.index(result.chosen) if result.chosen is not None else -1,
        "error": result.error,
        "applied": bool(result.applied),
        "stale": bool(result.stale),
        "incomplete": bool(result.incomplete),
        "signature": result.signature,
    }


def _serializable(snapshot: dict) -> dict:
    return {**snapshot, "candidates": [asdict(c) if isinstance(c, Candidate) else c
                                       for c in snapshot["candidates"]]}


def result_to_dict(result: AlbumResult) -> dict:
    """JSON-ready copy of a result."""
    return _serializable(snapshot_result(result))


def result_from_dict(data: dict) -> AlbumResult:
    group = AlbumGroup(
        folder=Path(data["folder"]),
        files=[Path(f) for f in data.get("files") or []],
        disc_of={Path(f): int(d) for f, d in (data.get("disc_of") or {}).items()},
        kind=data.get("kind") or "album",
        label=data.get("label") or "",
        artist_hint=data.get("artist_hint") or "",
    )
    known = set(Candidate.__dataclass_fields__)
    candidates = [Candidate(**{k: v for k, v in c.items() if k in known})
                  for c in data.get("candidates") or []]
    for candidate in candidates:
        candidate.tracks = [Track.from_dict(t) for t in candidate.tracks]
    chosen_index = data.get("chosen", -1)
    return AlbumResult(
        group=group,
        status=data.get("status") or "unmatched",
        rows=[Row.from_dict(row) for row in data.get("rows") or []],
        candidates=candidates,
        chosen=candidates[chosen_index] if 0 <= chosen_index < len(candidates) else None,
        error=data.get("error") or "",
        applied=bool(data.get("applied")),
        stale=bool(data.get("stale")),
        incomplete=bool(data.get("incomplete")),
        signature=data.get("signature") or "",
    )


def write_session(library: Path, snapshots: list[dict]) -> list[str]:
    """Atomically write results (from snapshot_result) for `library`; safe to
    run off the UI thread. A result without a signature gets one from the
    files as they are now. Returns each result's signature, in order."""
    results = [_serializable(snapshot) for snapshot in snapshots]
    for data in results:
        if not data.get("signature"):
            data["signature"] = files_signature(data.get("files") or [])
    path = session_path(library)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": SESSION_VERSION, "library": str(library),
                          "saved": int(time.time()), "results": results},
                         ensure_ascii=False, separators=(",", ":"))
    temporary = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
    try:
        temporary.write_text(payload, encoding="utf-8")
        for delay in (0.02, 0.05, 0.1, 0.2, None):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if delay is None:
                    path.write_text(payload, encoding="utf-8")
                    break
                time.sleep(delay)
    finally:
        temporary.unlink(missing_ok=True)
    return [data["signature"] for data in results]


def save_session(library: Path, results: list[AlbumResult]) -> Path:
    write_session(library, [snapshot_result(r) for r in results])
    return session_path(library)


def load_session(library: Path, only_current: bool = True) -> list[AlbumResult]:
    """Results saved for `library`; with `only_current`, just those whose
    files are unchanged since. A missing or unreadable session is empty."""
    try:
        data = json.loads(session_path(library).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or data.get("version") != SESSION_VERSION:
        return []
    results = []
    for item in data.get("results") or []:
        try:
            result = result_from_dict(item)
        except (KeyError, TypeError, ValueError):
            continue
        if not only_current or is_current(result):
            results.append(result)
    return results


def discard_session(library: Path) -> None:
    try:
        session_path(library).unlink(missing_ok=True)
    except OSError:
        pass


def plan_incremental(groups: list[AlbumGroup],
                     previous: list[AlbumResult]) -> list[AlbumResult | AlbumGroup]:
    """What an incremental scan does with each folder found on disk (`groups`
    as returned by group_albums, before any tags are read): previous results
    are kept when they cover exactly the folder's files, those files are
    unchanged and the results are worth keeping; otherwise the folder's group
    is returned to be expanded and scanned. Order follows `groups`."""
    by_folder: dict[str, list[AlbumResult]] = {}
    for result in previous:
        by_folder.setdefault(str(result.group.folder), []).append(result)
    plan: list[AlbumResult | AlbumGroup] = []
    for group in groups:
        kept = by_folder.get(str(group.folder), [])
        covered = sorted(str(f) for r in kept for f in r.group.files)
        if (kept and covered == sorted(str(f) for f in group.files)
                and all(is_reusable(r) and is_current(r) for r in kept)):
            plan.extend(kept)
        else:
            plan.append(group)
    return plan
