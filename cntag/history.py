"""Apply tag changes with a crash-safe, undoable history log.

CNTag writes in place, so every apply must be undoable. Before a file is
touched, the values of exactly the fields about to change plus the original
path are appended to a journal (one JSON object per line), so a crash or a
failure halfway through a file still leaves a record that can restore it.
Appending keeps the cost per file constant regardless of batch size.

Journal events (version 2, `<timestamp>.jsonl`):
  header         {version, created}
  file           {id, original, old_tags}     written *before* the file is modified
  void           {id}                         the write failed and left the file untouched
  moved          {id, current}                the file was renamed
  folder         {fid, original, current}     an album folder was renamed
  undone         {id, current}                the file was restored
  folder_undone  {fid}                        the folder was renamed back

Version 1 logs (`<timestamp>.json`, one document rewritten after every file)
written by earlier releases stay readable and undoable.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .models import Row
from .settings import settings_path
from .tags import (
    NUMBER_FIELDS,
    TAG_FIELDS,
    is_transient_lock,
    read_tags,
    rename_for_tags,
    rename_with_retry,
    same_file,
    sanitize_filename,
    write_tags,
)
from .textutil import parse_int

HISTORY_VERSION = 2
_LEGACY_VERSION = 1


@dataclass
class ApplyReport:
    ok: int = 0
    skipped: int = 0
    renamed: int = 0
    folders_renamed: int = 0
    moved: dict[str, str] = field(default_factory=dict)          # old file path → new file path
    moved_folders: dict[str, str] = field(default_factory=dict)  # old folder path → new folder path
    succeeded: set[str] = field(default_factory=set)             # pre-op file paths that succeeded
    failures: list[tuple[str, str]] = field(default_factory=list)
    history_path: Path | None = None


@dataclass
class HistoryRecord:
    path: Path
    created: str
    file_count: int
    undone: bool
    pending: int = 0          # entries not yet undone


def _default_history_dir() -> Path:
    return settings_path().parent / "history"


class _Journal:
    """Append-only event log. The file is created on the first event, and
    every event is flushed before the caller goes on to touch audio files."""

    def __init__(self, path: Path, created: str = ""):
        self.path = Path(path)
        self._created = created
        self._handle = None

    def _open(self):
        is_new = not (self.path.exists() and self.path.stat().st_size > 0)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        delays = (0.02, 0.05, 0.1, 0.2, 0.4)
        for attempt in range(len(delays) + 1):
            try:
                self._handle = self.path.open("a", encoding="utf-8", newline="\n")
                break
            except OSError as exc:
                if attempt < len(delays) and is_transient_lock(exc):
                    time.sleep(delays[attempt])
                    continue
                raise
        if is_new:
            self._write({"type": "header", "version": HISTORY_VERSION, "created": self._created})

    def _write(self, event: dict) -> None:
        self._handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._handle.flush()

    def append(self, event: dict) -> None:
        if self._handle is None:
            self._open()
        self._write(event)

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    def discard(self) -> None:
        """Remove a journal that ended up recording no change at all."""
        self.close()
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def _write_history(path: Path, data: dict) -> None:
    """Atomically rewrite a version 1 history document, tolerating transient
    Windows Defender / indexer locks. Only used when undoing legacy logs."""
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    temporary = path.with_name(f"{path.stem}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    delays = (0.02, 0.04, 0.08, 0.12, 0.2, 0.3, 0.4, 0.5)
    try:
        temporary.write_text(payload, encoding="utf-8")
        for attempt in range(len(delays) + 1):
            try:
                os.replace(temporary, path)
                return
            except OSError as exc:
                if attempt < len(delays) and is_transient_lock(exc):
                    time.sleep(delays[attempt])
                    continue
                if is_transient_lock(exc):
                    # Last-resort fallback when external scanners block MoveFileEx/ReplaceFile.
                    path.write_text(payload, encoding="utf-8")
                    return
                raise
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _multi_disc_dirs(rows: list[Row]) -> set[Path]:
    """Directories that contain applied rows from more than one disc."""
    discs_by_dir: dict[Path, set[int]] = {}
    for row in rows:
        if not row.apply:
            continue
        file_str = row.file
        if not file_str:
            continue
        d = parse_int(row.get("new_discnumber") or row.get("old_discnumber"))
        if d is not None:
            discs_by_dir.setdefault(Path(file_str).parent, set()).add(d)
    return {folder for folder, discs in discs_by_dir.items() if len(discs) > 1}


def rebase_path(path_str: str, old_dir: Path, new_dir: Path) -> str:
    """If `path_str` is inside `old_dir`, rewrite its prefix to `new_dir`."""
    if not path_str:
        return path_str
    p = Path(path_str)
    try:
        rel = p.relative_to(old_dir)
    except ValueError:
        return path_str
    return str(new_dir / rel)


def _rename_folder_safe(folder: Path, new_name: str) -> Path:
    """Rename `folder` to `folder.parent / sanitize_filename(new_name)`,
    appending ` (2)` on collision with a different existing folder."""
    safe = sanitize_filename(new_name)
    if not safe or not folder.is_dir():
        return folder
    target = folder.parent / safe
    if str(target) == str(folder):
        return folder
    if target.exists() and not same_file(target, folder):
        i = 2
        while True:
            cand = folder.parent / f"{safe} ({i})"
            if not cand.exists():
                target = cand
                break
            i += 1
    rename_with_retry(folder, target)
    return target


def _tags_unchanged(path: Path, before: dict, fields) -> bool:
    """True when the fields about to be written still hold their pre-write
    values, i.e. a failed write left the file untouched. Unreadable → False,
    so the journal entry is kept and undo can still try to restore the file."""
    now = read_tags(path)
    if now is None:
        return False
    return all((now.get(f) or None) == (before.get(f) or None) for f in fields)


def apply_rows(
    rows: list[Row],
    rename: bool,
    history_dir: Path | None = None,
    folder_renames: dict[Path, str] | None = None,
) -> ApplyReport:
    """Apply rows with truthy `apply`. Optionally rename album folders given
    in `folder_renames` (`{folder_path: new_album_name}`). Returns an ApplyReport;
    when anything was written, `history_path` points at the undo log.

    A file whose tags were written but whose rename failed counts as written
    (it is in `succeeded` and in the undo log) and is also listed in `failures`."""
    report = ApplyReport()
    history_dir = Path(history_dir) if history_dir else _default_history_dir()
    now = datetime.now()
    journal = _Journal(history_dir / f"{now:%Y%m%d-%H%M%S-%f}.jsonl",
                       created=now.isoformat(timespec="seconds"))
    multi_disc_parents = _multi_disc_dirs(rows) if rename else set()
    recorded = 0          # journal entries that describe a real change
    next_id = 0

    try:
        for row in rows:
            if not row.apply:
                report.skipped += 1
                continue
            path = Path(row.file)
            new_tags = {}
            for f in TAG_FIELDS + NUMBER_FIELDS:
                v = (row.get(f"new_{f}") or "").strip()
                if v:
                    new_tags[f] = v
            if not new_tags:
                report.skipped += 1
                continue
            if not path.exists():
                report.failures.append((str(path), "file missing"))
                continue

            # Capture the pre-write values of exactly the fields we will change,
            # and log them before the file is modified.
            old = read_tags(path) or {}
            entry_id = next_id
            next_id += 1
            journal.append({"type": "file", "id": entry_id, "original": str(path),
                            "old_tags": {f: (old.get(f) or None) for f in new_tags}})
            try:
                write_tags(path, new_tags)
            except Exception as exc:
                report.failures.append((str(path), str(exc)))
                if _tags_unchanged(path, old, new_tags):
                    journal.append({"type": "void", "id": entry_id})
                else:
                    recorded += 1
                continue

            recorded += 1
            report.ok += 1
            report.succeeded.add(str(path))
            if not rename:
                continue
            try:
                new_path = rename_for_tags(
                    path, new_tags,
                    include_disc=path.parent in multi_disc_parents,
                    existing=(old.get("tracknumber", ""), old.get("discnumber", "")),
                )
            except OSError as exc:
                report.failures.append((str(path), f"tags written, rename failed: {exc}"))
                continue
            if str(new_path) != str(path):
                journal.append({"type": "moved", "id": entry_id, "current": str(new_path)})
                report.renamed += 1
                report.moved[str(path)] = str(new_path)

        # Rename album folders deepest-first after audio files are written.
        if folder_renames:
            ordered = sorted(
                ((Path(folder), name) for folder, name in folder_renames.items() if name),
                key=lambda item: len(item[0].parts),
                reverse=True,
            )
            for old_folder, new_name in ordered:
                if not old_folder.is_dir():
                    continue
                try:
                    new_folder = _rename_folder_safe(old_folder, new_name)
                except Exception as exc:
                    report.failures.append((str(old_folder), str(exc)))
                    continue
                if str(new_folder) == str(old_folder):
                    continue
                journal.append({"type": "folder", "fid": report.folders_renamed,
                                "original": str(old_folder), "current": str(new_folder)})
                recorded += 1
                report.folders_renamed += 1
                report.moved_folders[str(old_folder)] = str(new_folder)
                # Keep `moved` pointing at the actual on-disk location.
                for old_f, cur_f in list(report.moved.items()):
                    report.moved[old_f] = rebase_path(cur_f, old_folder, new_folder)
    finally:
        if recorded:
            journal.close()
            report.history_path = journal.path
        else:
            journal.discard()
    return report


def _replay_journal(path: Path) -> dict:
    history = {"version": 0, "created": "", "undone": False,
               "entries": [], "folder_entries": []}
    by_id: dict[int, dict] = {}
    folders: dict[int, dict] = {}

    def rebase_all(old_dir: Path, new_dir: Path) -> None:
        for entry in history["entries"]:
            entry["current"] = rebase_path(entry["current"], old_dir, new_dir)

    with Path(path).open(encoding="utf-8") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except ValueError:
                continue  # a line torn by a crash mid-write
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "header":
                history["version"] = event.get("version")
                history["created"] = str(event.get("created", ""))
            elif kind == "file":
                entry = {"id": event.get("id"), "original": event.get("original", ""),
                         "current": event.get("original", ""),
                         "old_tags": event.get("old_tags") or {}, "undone": False}
                history["entries"].append(entry)
                by_id[entry["id"]] = entry
            elif kind == "void":
                entry = by_id.pop(event.get("id"), None)
                if entry is not None:
                    history["entries"].remove(entry)
            elif kind == "moved":
                entry = by_id.get(event.get("id"))
                if entry is not None and event.get("current"):
                    entry["current"] = event["current"]
            elif kind == "undone":
                entry = by_id.get(event.get("id"))
                if entry is not None:
                    entry["undone"] = True
                    entry["current"] = event.get("current") or entry["current"]
            elif kind == "folder":
                folder = {"fid": event.get("fid"), "original": event.get("original", ""),
                          "current": event.get("current", ""), "undone": False}
                history["folder_entries"].append(folder)
                folders[folder["fid"]] = folder
                rebase_all(Path(folder["original"]), Path(folder["current"]))
            elif kind == "folder_undone":
                folder = folders.get(event.get("fid"))
                if folder is not None and not folder["undone"]:
                    rebase_all(Path(folder["current"]), Path(folder["original"]))
                    folder["current"] = folder["original"]
                    folder["undone"] = True

    if history["version"] != HISTORY_VERSION:
        raise ValueError(f"unsupported history file: {path}")
    everything = history["entries"] + history["folder_entries"]
    history["undone"] = bool(everything) and all(e["undone"] for e in everything)
    return history


def load_history(path: Path) -> dict:
    """Current state of a history log as
    `{version, created, undone, entries: [{original, current, old_tags, undone}],
    folder_entries: [{original, current, undone}]}`."""
    path = Path(path)
    if path.suffix.lower() == ".jsonl":
        return _replay_journal(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != _LEGACY_VERSION:
        raise ValueError(f"unsupported history file: {path}")
    return data


def list_history(history_dir: Path | None = None) -> list[HistoryRecord]:
    """Newest first."""
    history_dir = Path(history_dir) if history_dir else _default_history_dir()
    records: list[HistoryRecord] = []
    if not history_dir.is_dir():
        return records
    for path in [*history_dir.glob("*.jsonl"), *history_dir.glob("*.json")]:
        try:
            data = load_history(path)
        except (OSError, ValueError):
            continue
        entries = data.get("entries") or []
        folder_entries = data.get("folder_entries") or []
        records.append(HistoryRecord(
            path=path,
            created=str(data.get("created", "")),
            file_count=len(entries),
            undone=bool(data.get("undone")),
            pending=(
                sum(1 for e in entries if not e.get("undone"))
                + sum(1 for fe in folder_entries if not fe.get("undone"))
            ),
        ))
    records.sort(key=lambda r: r.created, reverse=True)
    return records


def undo(history_path: Path) -> ApplyReport:
    """Reverse an apply: restore old tags (absent fields are deleted), rename
    files back in their current directory, and then restore renamed album folders.
    Entries already undone are skipped so partial failures can be retried.
    Raises ValueError only when every entry is already undone."""
    history_path = Path(history_path)
    history = load_history(history_path)
    entries = history.get("entries") or []
    folder_entries = history.get("folder_entries") or []
    if all(e.get("undone") for e in entries) and all(fe.get("undone") for fe in folder_entries):
        raise ValueError(f"history already undone: {history_path}")

    legacy = history.get("version") == _LEGACY_VERSION
    journal = None if legacy else _Journal(history_path)

    def persist(event: dict | None = None) -> None:
        """Legacy logs are rewritten whole; journals only record state changes."""
        if legacy:
            _write_history(history_path, history)
        elif event is not None:
            journal.append(event)

    report = ApplyReport(history_path=history_path)
    has_pending_folders = any(not fe.get("undone") for fe in folder_entries)

    try:
        for entry in reversed(entries):
            if entry.get("undone"):
                report.skipped += 1
                continue
            current = Path(entry.get("current") or "")
            original = Path(entry.get("original") or "")
            if not current.exists():
                report.failures.append((str(current), "file missing"))
                continue
            restore = dict(entry.get("old_tags") or {})
            try:
                write_tags(current, restore, rename=False)
            except Exception as exc:
                report.failures.append((str(current), str(exc)))
                continue
            final = current
            # If the enclosing folder hasn't been restored yet, only restore the filename
            # inside `current.parent`; the folder restore step below moves the directory back.
            target = (current.parent / original.name) if (has_pending_folders and original.name) else original
            if target and str(target) != str(current):
                if target.exists() and not same_file(target, current):
                    report.failures.append(
                        (str(current), f"rename target exists: {target.name}"))
                    persist()
                    continue
                try:
                    rename_with_retry(current, target)
                    final = target
                    report.renamed += 1
                    report.moved[str(current)] = str(target)
                except OSError as exc:
                    report.failures.append((str(current), str(exc)))
                    persist()
                    continue
            entry["current"] = str(final)
            entry["undone"] = True
            report.ok += 1
            report.succeeded.add(str(current))
            persist({"type": "undone", "id": entry.get("id"), "current": str(final)})

        # Restore renamed album folders (reverse order of application).
        for fe in reversed(folder_entries):
            if fe.get("undone"):
                continue
            cur_dir = Path(fe.get("current") or "")
            orig_dir = Path(fe.get("original") or "")
            if not cur_dir.is_dir():
                report.failures.append((str(cur_dir), "folder missing"))
                continue
            if orig_dir and str(orig_dir) != str(cur_dir):
                if orig_dir.exists() and not same_file(orig_dir, cur_dir):
                    report.failures.append(
                        (str(cur_dir), f"rename target exists: {orig_dir.name}"))
                    continue
                try:
                    rename_with_retry(cur_dir, orig_dir)
                except OSError as exc:
                    report.failures.append((str(cur_dir), str(exc)))
                    continue
                report.folders_renamed += 1
                report.moved_folders[str(cur_dir)] = str(orig_dir)
                for entry in entries:
                    entry["current"] = rebase_path(entry["current"], cur_dir, orig_dir)
                for k, v in list(report.moved.items()):
                    report.moved[k] = rebase_path(v, cur_dir, orig_dir)
            fe["current"] = str(orig_dir or cur_dir)
            fe["undone"] = True
            persist({"type": "folder_undone", "fid": fe.get("fid")})

        if legacy:
            history["undone"] = (
                all(e.get("undone") for e in entries)
                and all(fe.get("undone") for fe in folder_entries)
            )
            _write_history(history_path, history)
    finally:
        if journal is not None:
            journal.close()
    return report
