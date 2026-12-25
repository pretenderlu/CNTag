"""Album-level scan orchestration: resolve → match → fallbacks → status."""
from __future__ import annotations

import math
import threading
from pathlib import Path

from .http import failures_noted
from .i18n import tr
from .matching import (
    DURATION_MISMATCH_DELTA,
    _pick_genre,
    album_support,
    build_row,
    build_rows,
    duration_diff,
    empty_new_tags,
    match_single_in_catalog,
    parse_stem,
    row_has_changes,
    rows_status,
    scan_folder_per_track,
)
from .models import AlbumGroup, AlbumResult, Candidate, Row
from .resolve import (
    _raw_album_artist_from_tagged,
    album_detail,
    artist_catalog_tracks,
    identify_album,
    itunes_artist_catalog_candidates,
    resolve_album_two_stage,
    resolve_artist_chinese,
    search_candidates,
)
from .tags import read_audio
from .textutil import artists_match, has_cjk, parse_int, to_zh_cn


def _candidate_from_resolution(source: str, album: dict, tracks: list[dict],
                               score: float, via: str) -> Candidate:
    return Candidate(
        source=source,
        album_id=str(album.get("id", "")),
        name=album.get("name", ""),
        artist=album.get("artist_name", ""),
        track_count=len(tracks) or (album.get("track_count") or 0),
        tracks=sorted(tracks, key=lambda t: (t.get("cd") or 1, t.get("no") or 0)),
        via=via,
        score=score,
        artwork_url=album.get("artwork_url", ""),
        release_date=album.get("release_date", ""),
        storefront=album.get("storefront", ""),
    )


def weak_match(rows: list[Row], file_count: int) -> bool:
    """True when fewer than half of the files matched a track — the resolved
    album is probably wrong and should be confirmed by the user instead of
    reported as matched."""
    matched = sum(1 for r in rows if r.external_id)
    return matched < math.ceil(file_count / 2)


def load_tagged(files: list[Path]) -> list[tuple[Path, dict]]:
    tagged: list[tuple[Path, dict]] = [(f, dict(read_audio(f) or {})) for f in files]
    add_filename_hints(tagged)
    return tagged


def add_filename_hints(tagged: list[tuple[Path, dict]]) -> None:
    """Let file names stand in for missing tags (untagged rips are usually
    still named `03 - Qing Tian.wav`). The hints live under `_stem_*` keys so
    the real tags stay as they are on disk.

    A title is taken whenever the title tag is empty. Numbers are taken only
    when the folder as a whole is numbered — most files carry one and no two
    share it — so a lone `99 Luftballons` isn't read as track 99."""
    parsed = {path: parse_stem(path.stem) for path, _tags in tagged}
    numbers = [(disc, track) for disc, track, _title in parsed.values() if track is not None]
    numbered = (bool(numbers) and len(numbers) >= math.ceil(len(tagged) * 0.6)
                and len(set(numbers)) == len(numbers))
    for path, tags in tagged:
        disc, track, title = parsed[path]
        if title and not (tags.get("title") or "").strip():
            tags["_stem_title"] = title
        if numbered and track is not None:
            if not parse_int(tags.get("tracknumber")):
                tags["_stem_track"] = track
            if disc is not None and not parse_int(tags.get("discnumber")):
                tags["_stem_disc"] = disc


def _duration_conflicts(rows: list[Row], tagged: list[tuple[Path, dict]], tracks: list[dict]) -> bool:
    """True when at least 3 matched files have duration data on both sides and
    more than half disagree by >15s — a strong sign of the wrong album or
    another edition (live, re-recording). Matches made by an embedded ID are
    left out: they identify the recording whatever its length."""
    dur_by_file = {str(p): t.get("_duration") for p, t in tagged}
    track_by_id = {str(t.get("id", "")): t for t in tracks if t.get("id")}
    checked = 0
    mismatches = 0
    for row in rows:
        if not row.external_id or row.match_method in ("isrc", "mb-track-id"):
            continue
        fd = dur_by_file.get(row.file)
        trk = track_by_id.get(row.external_id)
        if trk is None:
            continue
        delta = duration_diff(fd, trk.get("duration"))
        if delta is None:
            continue
        checked += 1
        if delta > DURATION_MISMATCH_DELTA:
            mismatches += 1
    return checked >= 3 and mismatches > checked / 2


def album_match_is_weak(rows: list[Row], tagged: list[tuple[Path, dict]],
                        tracks: list[dict], confidence: float, opts) -> bool:
    """True when an album match should wait for the user to confirm it: fewer
    than half the files found a track, their lengths contradict the
    tracklist, or a low-scoring resolution has nothing in the files to back it."""
    return (weak_match(rows, len(tagged))
            or _duration_conflicts(rows, tagged, tracks)
            or (confidence < opts.threshold and album_support(rows) < 0.5))


def _track_already_chinese(tags: dict, simplified: bool) -> bool:
    title = (tags.get("title") or "").strip()
    artist = (tags.get("artist") or "").strip()
    album = (tags.get("album") or "").strip()
    if not (has_cjk(title) and has_cjk(artist)):
        return False
    if album and not has_cjk(album):
        return False
    if simplified:
        for val in (title, artist, album):
            if val and to_zh_cn(val, True) != val:
                return False
    return True


def _album_already_chinese(tagged: list[tuple[Path, dict]], simplified: bool) -> bool:
    """True when every track already has Chinese title & artist (and album if
    present) and needs no Traditional → Simplified conversion."""
    return bool(tagged) and all(_track_already_chinese(tags, simplified) for _path, tags in tagged)


def scan_artist_singles(
    group: AlbumGroup,
    tagged: list[tuple[Path, dict]],
    opts,
    log=None,
    cancel: threading.Event | None = None,
) -> AlbumResult:
    """Batch-match a folder of singles/mixed tracks by one artist:
    1. Resolve the artist's Chinese name once.
    2. Fetch the artist's track catalog from the enabled sources (cached).
    3. Match each file locally by title (pinyin/Wade-Giles/Cantonese) + duration + album hint.
    4. Fall back to artist-scoped per-track search for any remaining tracks."""
    result = AlbumResult(group=group, status="unmatched")
    if cancel is not None and cancel.is_set():
        return result

    def emit(message: str) -> None:
        if log:
            log(message)

    _, inferred_artist = _raw_album_artist_from_tagged(
        tagged, folder=group.folder, artist_hint=group.artist_hint
    )
    raw_artist = (group.artist_hint or inferred_artist or group.folder.name).strip()
    cn_artist = resolve_artist_chinese(raw_artist, opts, cancel=cancel) if raw_artist else ""
    if cn_artist and cn_artist != raw_artist:
        emit(tr("单曲批量模式：艺人 {0} → {1}", raw_artist, cn_artist))
    elif cn_artist:
        emit(tr("单曲批量模式：艺人 {0}", cn_artist))

    queries = [q for q in (cn_artist, raw_artist) if q]
    catalog = artist_catalog_tracks(queries, opts, cancel=cancel) if queries else []

    rows_by_path: dict[Path, dict] = {}
    fallback_tagged: list[tuple[Path, dict]] = []

    for path, tags in tagged:
        if cancel is not None and cancel.is_set():
            break
        if opts.skip_chinese and _track_already_chinese(tags, opts.simplified):
            rows_by_path[path] = build_row(
                path, tags, empty_new_tags(),
                apply=False, confidence=1.0, method="already-cn",
            )
            continue

        trk, conf, method = match_single_in_catalog(path, tags, catalog)
        if trk is not None:
            new = {
                "title": trk.get("name", ""),
                "artist": trk.get("artist_name", "") or cn_artist,
                "album": trk.get("album_name", ""),
                "albumartist": trk.get("album_artist_name", "") or trk.get("artist_name", "") or cn_artist,
                "genre": _pick_genre(tags, trk),
            }
            result_cn = has_cjk(new["title"]) or has_cjk(new["artist"])
            row = build_row(
                path, tags, new,
                apply=False, confidence=conf,
                source=trk.get("source", "itunes"),
                external_id=trk.get("id", ""),
                method=method, track=trk, multi_disc=False,
            )
            row.apply = bool(conf >= opts.threshold and result_cn and row_has_changes(row))
            rows_by_path[path] = row
        else:
            fallback_tagged.append((path, tags))

    if fallback_tagged and not (cancel is not None and cancel.is_set()):
        per_track_rows = scan_folder_per_track(
            fallback_tagged, opts, log=log, cancel=cancel, artist_override=cn_artist
        )
        for row in per_track_rows:
            rows_by_path[Path(row.file)] = row

    result.rows = [rows_by_path[p] for p, _ in tagged if p in rows_by_path]
    result.status = rows_status(result.rows)
    return result


def scan_album(group: AlbumGroup, opts, log=None,
               cancel: threading.Event | None = None) -> AlbumResult:
    """Scan one album group. A result that isn't a match is marked
    `incomplete` when a catalog couldn't be asked along the way (refused,
    timed out, cooling down): "not found" and "not looked up" call for
    different things from the user, and the second is worth retrying."""
    failures_before = failures_noted()
    result = _scan_album(group, opts, log=log, cancel=cancel)
    if result.status != "matched" and failures_noted() != failures_before:
        result.incomplete = True
        if log:
            log(tr("有曲库暂时无法访问，{0} 可稍后重试", group.folder.name))
    return result


def _scan_album(group: AlbumGroup, opts, log=None,
                cancel: threading.Event | None = None) -> AlbumResult:
    """The scan paths in order: embedded identifiers, then two-stage
    resolution (both → "matched" with `chosen` and rows, or "needs_confirm"
    when the match is weak or the artist differs), then album candidates for
    the user to pick from (→ "needs_confirm", no rows), then a per-track
    search (status from its rows). Nothing found → "unmatched"; an
    exception → "error"."""
    result = AlbumResult(group=group, status="unmatched")
    if cancel is not None and cancel.is_set():
        return result

    def emit(message: str) -> None:
        if log:
            log(message)

    try:
        files = sorted(group.files)
        tagged = load_tagged(files)
        emit(tr("扫描文件夹：{0}", group.folder))

        if opts.skip_chinese and _album_already_chinese(tagged, opts.simplified):
            result.rows = [
                build_row(f, tags, empty_new_tags(),
                          apply=False, confidence=1.0, method="already-cn")
                for f, tags in tagged
            ]
            result.status = "matched"
            return result

        if group.kind == "artist_singles":
            return scan_artist_singles(group, tagged, opts, log=log, cancel=cancel)

        # Path 0: exact identifier lookup (ISRC / MusicBrainz ID / Barcode)
        if any(t.get("_ids") for _, t in tagged):
            id_hit = identify_album(tagged, opts, cancel=cancel)
            if cancel is not None and cancel.is_set():
                return result
            if id_hit:
                id_source, album, id_tracks, via = id_hit
                emit(tr("通过内嵌标识匹配：{0} - {1}", album.get("artist_name", ""), album.get("name", "")))
                chosen = _candidate_from_resolution(id_source, album, id_tracks, 0.98, via)
                result.chosen = chosen
                result.candidates = [chosen]
                result.rows = build_rows(group, tagged, chosen, 0.98, opts)
                if album_match_is_weak(result.rows, tagged, id_tracks, 0.98, opts):
                    _demote_to_needs_confirm(result, tagged, opts, emit, cancel=cancel)
                else:
                    result.status = "matched"
                return result

        # Path 1: two-stage (offline alias / encyclopedia / MB or iTunes lookup)
        resolved = resolve_album_two_stage(
            tagged, opts, log,
            folder=group.folder, cancel=cancel, artist_hint=group.artist_hint,
        )
        if cancel is not None and cancel.is_set():
            return result
        if resolved:
            source, album_id, conf, expected_artist, *prefetched = resolved
            album, tracks = (prefetched + [None, None])[:2]
            if not (album and tracks):
                album, tracks = album_detail(source, album_id, opts, cancel=cancel)
            if album and tracks:
                chosen = _candidate_from_resolution(source, album, tracks, conf, "resolved")
                result.chosen = chosen
                result.candidates = [chosen]
                result.rows = build_rows(group, tagged, chosen, conf, opts)
                if artists_match(album.get("artist_name", ""), expected_artist) is False:
                    _demote_to_needs_confirm(result, tagged, opts, emit,
                                             tr("解析到的专辑歌手 {0} 与预期 {1} 不符，已标记为待确认",
                                                album.get("artist_name", ""), expected_artist),
                                             cancel=cancel)
                elif album_match_is_weak(result.rows, tagged, tracks, conf, opts):
                    _demote_to_needs_confirm(result, tagged, opts, emit, cancel=cancel)
                else:
                    result.status = "matched"
                return result

        if cancel is not None and cancel.is_set():
            return result

        # Path 2: album candidates for manual confirmation.
        candidates = _alternative_candidates(tagged, group, opts, cancel)
        if candidates:
            emit(tr("找到 {0} 个候选专辑", len(candidates)))
            result.candidates = candidates
            result.status = "needs_confirm"
            return result

        if cancel is not None and cancel.is_set():
            return result

        # Path 3: per-track fallback.
        emit(tr("未能解析专辑，回退到逐曲匹配"))
        rows = scan_folder_per_track(tagged, opts, log, cancel)
        result.rows = rows
        result.status = rows_status(rows)
        return result
    except Exception as exc:
        result.status = "error"
        result.error = str(exc)
        return result


def _alternative_candidates(tagged: list[tuple[Path, dict]], group: AlbumGroup, opts,
                            cancel: threading.Event | None = None) -> list[Candidate]:
    """Albums to offer the user when the automatic choice failed or is in
    doubt: the artist's catalog on iTunes, or — when iTunes isn't among the
    enabled sources — an album search in the ones that are."""
    candidates = itunes_artist_catalog_candidates(
        tagged, group.folder, opts, cancel=cancel, artist_hint=group.artist_hint
    )
    if candidates or "itunes" in opts.sources:
        return candidates
    raw_album, raw_artist = _raw_album_artist_from_tagged(
        tagged, folder=group.folder, artist_hint=group.artist_hint
    )
    return search_candidates(raw_album, raw_artist, len(tagged), opts, cancel=cancel)


def _demote_to_needs_confirm(result: AlbumResult, tagged, opts, emit,
                             message: str | None = None,
                             cancel: threading.Event | None = None) -> None:
    """A weak or wrong-artist auto-match: keep the rows (all apply=False),
    keep `chosen`, and offer artist-catalog alternatives for confirmation."""
    for row in result.rows:
        row.apply = False
    seen = {(result.chosen.source, result.chosen.album_id)} if result.chosen else set()
    candidates = [result.chosen] if result.chosen else []
    catalog = _alternative_candidates(tagged, result.group, opts, cancel)
    for c in catalog:
        if (c.source, c.album_id) not in seen:
            seen.add((c.source, c.album_id))
            candidates.append(c)
    result.candidates = candidates
    result.status = "needs_confirm"
    emit(message or tr("自动匹配的结果较弱，已标记为待确认"))


def rows_for_candidate(group: AlbumGroup, candidate: Candidate, opts) -> list[Row]:
    """Rows for a candidate the user is looking at or has picked: fetch the
    tracklist when the candidate came without one (it is then kept on the
    candidate), and build rows with base confidence 0.95."""
    if not candidate.tracks:
        _album, tracks = album_detail(candidate.source, candidate.album_id, opts)
        if tracks:
            candidate.tracks = sorted(tracks, key=lambda t: (t.get("cd") or 1, t.get("no") or 0))
            candidate.track_count = len(tracks)
    tagged = load_tagged(sorted(group.files))
    return build_rows(group, tagged, candidate, 0.95, opts)


def candidate_is_weak(group: AlbumGroup, candidate: Candidate, rows: list[Row], opts) -> bool:
    """Whether rows built for a hand-picked candidate still shouldn't be
    checked wholesale: few files found a track, or their lengths say this is
    another edition."""
    tagged = load_tagged(sorted(group.files))
    return album_match_is_weak(rows, tagged, candidate.tracks, 0.95, opts)
