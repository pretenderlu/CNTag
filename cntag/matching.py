"""File→track matching and result-row building."""
from __future__ import annotations

import re
from pathlib import Path

from .models import AlbumGroup, Candidate, Row, TaggedFile, Track, track_order
from .tags import TAG_FIELDS
from .textutil import (
    album_name_score,
    artists_match,
    clean_name,
    fold_key,
    has_cjk,
    looks_like_pinyin,
    name_match_score,
    parse_int,
    similarity,
)

ROW_NUMBER_FIELDS = ("tracknumber", "discnumber")
DURATION_MATCH_TOLERANCE = 3.0   # seconds: encoding/padding difference
DURATION_STRICT_TOLERANCE = 2.5  # seconds: pure duration fingerprint rescue
DURATION_MISMATCH_DELTA = 15.0   # seconds: clearly a different track/version
_MIN_FINGERPRINT_SECONDS = 30.0  # ignore short clips/test fixtures
# A suggestion without enough evidence: shown so the user can accept it, but
# below the lowest selectable threshold (0.3) so it is never auto-checked.
UNCONFIRMED_CONFIDENCE = 0.25
# Methods backed by an identifier or the title. "tracknumber", "position",
# "duration" and fuzzy aliases rest on the album itself being the right one.
_CORROBORATED_METHODS = frozenset({
    "mb-track-id", "isrc", "tracknumber+title", "tracknumber+duration",
    "tracknumber+alias", "alias-exact", "title-pinyin",
})
# Methods that tie a file to a track by something other than its number,
# and those where the number agreed with something else.
_NUMBER_FREE_METHODS = frozenset({"mb-track-id", "isrc", "title-pinyin", "alias-exact", "duration"})
_NUMBER_BACKED_METHODS = frozenset({"tracknumber+title", "tracknumber+duration", "tracknumber+alias"})
_STEM_PATTERNS = (
    re.compile(r"^(?P<disc>\d{1,2})\s*[-.]\s*(?P<track>\d{1,3})\s*[-._)\]]\s*(?P<title>\S.*)?$"),
    re.compile(r"^(?P<disc>\d{1,2})\s*[-.]\s*(?P<track>\d{2,3})\s+(?P<title>[^\s\-._)\]].*)$"),
    re.compile(r"^(?P<track>\d{1,3})\s*[-._)\]]\s*(?P<title>\S.*)?$"),
    re.compile(r"^(?P<track>\d{2,3})\s+(?P<title>[^\s\-._)\]].*)$"),
    re.compile(r"^(?:track|音轨|音軌)?\s*(?P<track>\d{1,3})$", re.IGNORECASE),
)
_TITLE_SEP_RE = re.compile(r"\s+[-–—]\s+")
_ALT_VERSION_RE = re.compile(
    r"\b(?:live|instrumental|karaoke|remix|dj|acoustic|demo|ver\.?|version)\b|伴奏|现场|純音樂|纯音乐|卡拉",
    re.IGNORECASE,
)


def duration_diff(file_dur, track_dur) -> float | None:
    if isinstance(file_dur, (int, float)) and isinstance(track_dur, (int, float)):
        if file_dur > 0 and track_dur > 0:
            return abs(float(file_dur) - float(track_dur))
    return None


def duration_match_ratio(tagged: list[TaggedFile], tracks: list[Track]) -> float | None:
    """Fraction of local files with real duration (>= 30s) that uniquely match
    a catalog track's duration within DURATION_MATCH_TOLERANCE. None if not enough
    duration data is available."""
    fit = duration_fit(tagged, tracks, minimum=2)
    return fit[0] / fit[1] if fit else None


def duration_fit(tagged: list[TaggedFile], tracks: list[Track],
                 minimum: int = 1) -> tuple[int, int] | None:
    """`(matching, measurable)`: of the local files with a real duration, how
    many pair off with a track of the same length (within
    DURATION_MATCH_TOLERANCE, each track used once). None when fewer than
    `minimum` files or tracks have a duration to compare."""
    file_durs = [
        t.get("_duration") for _, t in tagged
        if isinstance(t.get("_duration"), (int, float)) and t.get("_duration") >= _MIN_FINGERPRINT_SECONDS
    ]
    track_durs = [
        t.get("duration") for t in tracks
        if isinstance(t.get("duration"), (int, float)) and t.get("duration") >= _MIN_FINGERPRINT_SECONDS
    ]
    if len(file_durs) < minimum or len(track_durs) < minimum:
        return None
    remaining = list(track_durs)
    hits = 0
    for fd in file_durs:
        best_idx = None
        best_delta = DURATION_MATCH_TOLERANCE + 1.0
        for i, td in enumerate(remaining):
            d = abs(fd - td)
            if d <= DURATION_MATCH_TOLERANCE and d < best_delta:
                best_delta = d
                best_idx = i
        if best_idx is not None:
            hits += 1
            remaining.pop(best_idx)
    return hits, len(file_durs)


def parse_stem(stem: str) -> tuple[int | None, int | None, str]:
    """`(disc, track, title)` read from a file name: `03 - Qi Li Xiang`,
    `07.Title`, `03 Title`, `2-05 - Title`, `1-07 Title`, `01`, `Track 01`.
    A number followed only by a space must have two digits, so `7 Years`
    stays a title. `101` style numbers are read as disc 1, track 1."""
    text = (stem or "").strip()
    for pattern in _STEM_PATTERNS:
        m = pattern.match(text)
        if not m:
            continue
        groups = m.groupdict()
        disc = int(groups["disc"]) if groups.get("disc") else None
        track = int(groups["track"])
        if disc is None and track > 100 and track % 100:
            disc, track = divmod(track, 100)
        return disc, track, (groups.get("title") or "").strip()
    return None, None, text


def clean_stem_title(stem: str) -> str:
    """Strip leading track number prefix like '03 - Qi Li Xiang' → 'Qi Li Xiang'."""
    return parse_stem(stem)[2] or (stem or "").strip()


def _title_queries(tags: dict) -> list[str]:
    """Titles to match a file by: its title tag, else what the file name
    offers (`Jay Chou - Qing Tian` also as just `Qing Tian`)."""
    title = (tags.get("title") or "").strip()
    if title:
        return [title]
    stem_title = (tags.get("_stem_title") or "").strip()
    if not stem_title:
        return []
    queries = [stem_title]
    last = _TITLE_SEP_RE.split(stem_title)[-1].strip()
    if last and last != stem_title:
        queries.append(last)
    return queries


def empty_new_tags() -> dict:
    return {f: "" for f in TAG_FIELDS}


def row_has_changes(row: Row) -> bool:
    """True when at least one tag or number field differs between old_* and new_*."""
    for f in TAG_FIELDS + list(ROW_NUMBER_FIELDS):
        new_v = (row.get(f"new_{f}") or "").strip()
        if new_v and new_v != (row.get(f"old_{f}") or "").strip():
            return True
    return False


def auto_check(row: Row, threshold: float) -> bool:
    """Whether a row is checked without the user: confident enough,
    proposing Chinese, and changing something in the file."""
    return bool(row.confidence >= threshold
                and (has_cjk(row.new_title) or has_cjk(row.new_artist))
                and row_has_changes(row))


def build_row(path: Path, old: dict, new: dict, *, apply: bool,
              confidence: float, source: str = "", external_id: str = "",
              method: str = "", track: dict | None = None,
              multi_disc: bool = False) -> Row:
    row = Row(file=str(path), apply=bool(apply), confidence=float(confidence),
              source=source, external_id=str(external_id or ""), match_method=method)
    for f in TAG_FIELDS:
        row[f"old_{f}"] = (old or {}).get(f, "")
        row[f"new_{f}"] = clean_name((new or {}).get(f, ""))
    for f in ROW_NUMBER_FIELDS:
        old_v = (old or {}).get(f, "")
        row[f"old_{f}"] = old_v
        new_v = ""
        if track:
            if f == "discnumber" and not multi_disc:
                pass  # only write disc numbers for multi-disc albums
            else:
                raw = track.get("no") if f == "tracknumber" else track.get("cd")
                if parse_int(raw) is not None and parse_int(raw) != parse_int(old_v):
                    new_v = str(parse_int(raw))
        row[f"new_{f}"] = new_v
    return row


def is_multi_disc(tracks: list[dict], group: AlbumGroup) -> bool:
    """Multi-disc when any candidate track is on cd > 1, or the group spans
    more than one disc folder."""
    if any((t.get("cd") or 1) > 1 for t in tracks):
        return True
    return len(set(group.disc_of.values())) > 1


def find_top_song(
    songs: list[dict],
    expected_title: str = "",
    expected_artist: str = "",
    expected_duration: float | None = None,
) -> tuple[dict | None, float]:
    if not songs:
        return None, 0.0

    def has_cn(s):
        return has_cjk(s.get("name", "")) or has_cjk(s.get("artist_name", ""))

    ranked = [(i, s) for i, s in enumerate(songs) if has_cn(s)]
    if not ranked:
        return None, 0.0

    if not expected_title and not expected_artist and expected_duration is None:
        rank, best = ranked[0]
        base = 0.85 if rank == 0 else (0.70 if rank == 1 else 0.55)
        artist = best.get("artist_name", "")
        if artist:
            same = sum(1 for s in songs if s.get("artist_name", "") == artist)
            if same >= 3:
                base = min(1.0, base + 0.10)
        return best, round(base, 2)

    want_alt = bool(_ALT_VERSION_RE.search(expected_title or ""))
    romanized_title = looks_like_pinyin(expected_title or "")
    best_song = None
    best_score = 0.0
    best_raw = 0.0
    for rank, s in ranked:
        rank_base = 0.80 if rank == 0 else (0.70 if rank == 1 else max(0.45, 0.65 - rank * 0.04))
        ts = _title_score(expected_title, s) if expected_title else 0.0
        am = artists_match(expected_artist, s.get("artist_name", "")) if expected_artist else None
        if am is False:
            continue
        score = rank_base * 0.45 + ts * 0.40
        if am is True:
            score += 0.12
        diff = duration_diff(expected_duration, s.get("duration"))
        if diff is not None:
            if diff <= DURATION_MATCH_TOLERANCE:
                score += 0.14
            elif diff <= 6.0:
                score += 0.05
            elif diff > DURATION_MISMATCH_DELTA:
                score -= 0.16
        if not want_alt and _ALT_VERSION_RE.search(s.get("name", "")):
            score -= 0.08
        # Search rank and a matching artist don't identify the song: the top
        # hit may be another track by the same artist. Without title evidence
        # the result is a suggestion only.
        raw = score
        evidence = _song_evidence(ts, diff, am, romanized_title)
        if evidence == "duration":
            score = min(score, 0.70)
        elif evidence == "none":
            score = min(score, UNCONFIRMED_CONFIDENCE)
        if (score, raw) > (best_score, best_raw):
            best_score, best_raw = score, raw
            best_song = s
    if best_song is None:
        return None, 0.0
    return best_song, round(min(0.95, max(0.0, best_score)), 2)


def _song_evidence(title_score: float, diff: float | None, artist_match: bool | None,
                   romanized_title: bool = False) -> str:
    """What ties a search hit to the local file: "title" (strong title match,
    or a fair one backed by duration), "duration" (same artist and length
    within 1.5s, for a translated or missing title), or "none". A pinyin
    title that spells something else is evidence against the hit, so it
    never gets the duration benefit."""
    if title_score >= 0.85:
        return "title"
    if title_score >= 0.65 and diff is not None and diff <= DURATION_MATCH_TOLERANCE:
        return "title"
    if diff is not None and diff <= 1.5 and artist_match is True and not romanized_title:
        return "duration"
    return "none"


def _title_score(title: str, track: dict) -> float:
    """Best transliteration-aware score of a file title against a track's
    name and aliases."""
    best = 0.0
    for cand in [track.get("name", "")] + list(track.get("aliases") or []):
        if cand:
            best = max(best, name_match_score(title, cand))
    return best


def _best_by_duration(file_dur, tracks: list[dict], tolerance: float = DURATION_STRICT_TOLERANCE) -> dict | None:
    """Return the unique track whose duration is within `tolerance` seconds
    of `file_dur` (only for real tracks >= 30s), or None if 0 or ambiguous."""
    if not isinstance(file_dur, (int, float)) or file_dur < _MIN_FINGERPRINT_SECONDS:
        return None
    hits = []
    for t in tracks:
        d = duration_diff(file_dur, t.get("duration"))
        if d is not None and d <= tolerance:
            hits.append((d, t))
    if len(hits) == 1:
        return hits[0][1]
    if len(hits) > 1:
        hits.sort(key=lambda x: x[0])
        if hits[0][0] <= 1.0 and hits[1][0] - hits[0][0] >= 1.5:
            return hits[0][1]
    return None


def _match_by_embedded_id(tags: dict, tracks: list[dict]) -> tuple[dict | None, str]:
    """Exact match using embedded MusicBrainz Recording ID or ISRC."""
    ids = tags.get("_ids") or {}
    if not ids:
        return None, ""
    mb_tid = (ids.get("mb_track_id") or "").strip()
    if mb_tid:
        for t in tracks:
            if str(t.get("id") or "") == mb_tid:
                return t, "mb-track-id"
    isrc = (ids.get("isrc") or "").strip().upper()
    if isrc:
        for t in tracks:
            t_isrcs = t.get("isrcs") or ()
            if isrc in t_isrcs:
                return t, "isrc"
    return None, ""


def match_file_to_track(tags: dict, tracks: list[Track],
                        disc_hint: int | None = None) -> tuple[Track | None, str]:
    id_track, id_method = _match_by_embedded_id(tags, tracks)
    if id_track is not None:
        return id_track, id_method

    # Tags first; the file name fills in what they leave empty.
    titles = _title_queries(tags)
    title = titles[0] if titles else ""
    title_keys = {fold_key(q) for q in titles}
    track_no = parse_int(tags.get("tracknumber")) or tags.get("_stem_track")
    disc_no = parse_int(tags.get("discnumber")) or disc_hint or tags.get("_stem_disc")
    file_dur = tags.get("_duration")

    scores = {}
    if title:
        scores = {id(t): max(_title_score(q, t) for q in titles) for t in tracks}
        best_title_track = max(tracks, key=lambda t: scores[id(t)], default=None)
        best_title_score = scores.get(id(best_title_track), 0.0) if best_title_track else 0.0
    else:
        best_title_track, best_title_score = None, 0.0

    if track_no:
        cands = [t for t in tracks if t.get("no") == track_no]
        if disc_no:
            cands = [t for t in cands if t.get("cd") == disc_no] or cands
        if len(cands) == 1:
            track = cands[0]
            track_title_score = scores.get(id(track), 0.0)
            if track_title_score >= 0.9:
                return track, "tracknumber+title"
            d = duration_diff(file_dur, track.get("duration"))
            if best_title_track is not None and best_title_score >= 0.9:
                # The title names another track, which wins unless the numbered
                # track's title is nearly as close, or partly alike with a length
                # that agrees (`Qing Tian` numbered 2 is 晴天, not track 2 七里香,
                # whose pinyin scores 0.59).
                number_backed = d is not None and d <= DURATION_MATCH_TOLERANCE
                if track_title_score < 0.5 or (best_title_score - track_title_score >= 0.2
                                               and not number_backed):
                    return best_title_track, "title-pinyin"
            if d is not None:
                if d <= DURATION_MATCH_TOLERANCE:
                    return track, "tracknumber+duration"
                if d > DURATION_MISMATCH_DELTA:
                    dur_rescue = _best_by_duration(file_dur, tracks)
                    if dur_rescue is not None:
                        return dur_rescue, "duration"
                    if track_title_score < 0.75:
                        # Same number, clearly different length, nothing else
                        # in favor: likely another edition or the wrong album.
                        return track, "tracknumber-conflict"
            return track, "tracknumber"
        if cands:
            for t in cands:
                if title and any(fold_key(a) in title_keys for a in t.get("aliases", [])):
                    return t, "tracknumber+alias"
            best_in_cands = max(cands, key=lambda t: scores.get(id(t), 0.0))
            if scores.get(id(best_in_cands), 0.0) >= 0.9:
                return best_in_cands, "tracknumber+title"
            dur_cand = _best_by_duration(file_dur, cands, tolerance=DURATION_MATCH_TOLERANCE)
            if dur_cand is not None:
                return dur_cand, "tracknumber+duration"
            # Several discs carry this number and nothing tells them apart.
            return cands[0], "tracknumber-ambiguous"

    if title:
        exact_alias = [t for t in tracks
                       if any(fold_key(a) in title_keys for a in t.get("aliases", []))]
        if exact_alias:
            chosen = _best_by_duration(file_dur, exact_alias, tolerance=DURATION_MATCH_TOLERANCE) or exact_alias[0]
            return chosen, "alias-exact"
        if best_title_track is not None and best_title_score >= 0.9:
            tied = [t for t in tracks if scores.get(id(t), 0.0) >= best_title_score - 0.02]
            chosen = _best_by_duration(file_dur, tied, tolerance=DURATION_MATCH_TOLERANCE) or best_title_track
            return chosen, "title-pinyin"
        best, best_sim = None, 0.0
        for t in tracks:
            cands = list(t.get("aliases") or []) + [t.get("name", "")]
            for c in cands:
                if not c:
                    continue
                s = similarity(title, c)
                if s > best_sim:
                    best_sim, best = s, t
        if best and best_sim >= 0.85:
            return best, f"alias-fuzzy({best_sim:.2f})"

    # Pure duration fingerprint fallback (e.g. English-translated title with no track number)
    dur_match = _best_by_duration(file_dur, tracks, tolerance=DURATION_STRICT_TOLERANCE)
    if dur_match is not None:
        return dur_match, "duration"

    return None, "no-match"


def _method_confidence(method: str, base_confidence: float) -> float:
    if method in ("isrc", "mb-track-id"):
        return 1.0
    if method == "tracknumber+title":
        return 0.98
    if method == "tracknumber+duration":
        return 0.97
    if method == "tracknumber+alias":
        return 0.96
    if method in ("tracknumber-conflict", "tracknumber-ambiguous", "tracknumber-renumbered"):
        return UNCONFIRMED_CONFIDENCE
    if method.startswith(("tracknumber", "alias-exact")):
        return 0.95
    if method == "title-pinyin":
        return 0.90
    if method == "artist-catalog+duration":
        return 0.94
    if method == "artist-catalog":
        return 0.88
    if method == "duration":
        return 0.86
    if method.startswith("alias-fuzzy"):
        return 0.80
    if method == "position":
        return 0.65
    return base_confidence


def _numbering_disagrees(group: AlbumGroup, proposals: list) -> bool:
    """True when the files are numbered differently from this tracklist: of
    the numbered files whose track is known from an ID, title or length, fewer
    than half carry that track's disc and number (a live album numbered 1-21
    against a two-disc tracklist). The other files' numbers then point at
    the wrong tracks."""
    agree = known = 0
    for _prio, _idx, path, tags, track, method in proposals:
        if track is None or method not in _NUMBER_FREE_METHODS | _NUMBER_BACKED_METHODS:
            continue
        number = parse_int(tags.get("tracknumber")) or tags.get("_stem_track")
        if not number:
            continue
        disc = parse_int(tags.get("discnumber")) or group.disc_of.get(path) or tags.get("_stem_disc")
        known += 1
        if method in _NUMBER_BACKED_METHODS or (
                track.get("no") == number and (not disc or (track.get("cd") or 1) == disc)):
            agree += 1
    return known >= 3 and agree * 2 < known


def _assign_tracks_unique(
    group: AlbumGroup,
    tagged: list[tuple[Path, dict]],
    tracks: list[dict],
    base_confidence: float,
) -> dict[Path, tuple[dict | None, str]]:
    """Assign each local file to at most one catalog track, resolving collisions
    in favor of higher-confidence matches and falling back to position."""
    def disc_key(item):
        path, tags = item
        return (parse_int(tags.get("discnumber")) or group.disc_of.get(path)
                or tags.get("_stem_disc") or 1,
                path.name.lower())

    sorted_files = sorted(tagged, key=disc_key)
    sorted_tracks = sorted(tracks, key=track_order)
    pos_map = {}
    if len(sorted_files) == len(sorted_tracks):
        pos_map = {sorted_files[i][0]: sorted_tracks[i] for i in range(len(sorted_files))}

    # Pass 1: score every file independently, then grant tracks highest-confidence first.
    proposals = []
    for idx, (path, tags) in enumerate(tagged):
        track, method = match_file_to_track(tags, tracks, disc_hint=group.disc_of.get(path))
        prio = _method_confidence(method, base_confidence) if track is not None else -1.0
        proposals.append((prio, idx, path, tags, track, method))

    # In a folder numbered differently from the tracklist, a bare track number
    # is a guess: it may only be suggested, and loses to any title match.
    renumbered = _numbering_disagrees(group, proposals)
    if renumbered:
        proposals = [(UNCONFIRMED_CONFIDENCE, idx, path, tags, track, "tracknumber-renumbered")
                     if method == "tracknumber" else (prio, idx, path, tags, track, method)
                     for prio, idx, path, tags, track, method in proposals]

    ambiguous_first = {path for _prio, _idx, path, _tags, _track, method in proposals
                       if method == "tracknumber-ambiguous"}
    proposals.sort(key=lambda item: (-item[0], item[1]))
    assigned: dict[Path, tuple[dict | None, str]] = {}
    used_track_ids: set[int] = set()
    unassigned: list[tuple[Path, dict]] = []

    for _prio, _idx, path, tags, track, method in proposals:
        if track is not None and id(track) not in used_track_ids:
            used_track_ids.add(id(track))
            assigned[path] = (track, method)
        else:
            unassigned.append((path, tags))

    # Pass 2: retry conflicted/unmatched files against only the remaining tracks.
    remaining_tracks = [t for t in tracks if id(t) not in used_track_ids]
    still_unassigned: list[tuple[Path, dict]] = []
    for path, tags in unassigned:
        if remaining_tracks:
            track, method = match_file_to_track(tags, remaining_tracks, disc_hint=group.disc_of.get(path))
            if renumbered and method == "tracknumber":
                method = "tracknumber-renumbered"
            if track is not None:
                used_track_ids.add(id(track))
                remaining_tracks = [t for t in remaining_tracks if id(t) != id(track)]
                assigned[path] = (track, method)
                continue
        still_unassigned.append((path, tags))

    # A file that lost an ambiguous number and then took the only sibling left
    # is still a guess when that sibling's rival was a guess too.
    guessed_numbers = {trk.get("no") for trk, method in assigned.values()
                       if trk is not None and method == "tracknumber-ambiguous"}
    for path in ambiguous_first:
        trk, method = assigned.get(path, (None, ""))
        if trk is not None and method == "tracknumber" and trk.get("no") in guessed_numbers:
            assigned[path] = (trk, "tracknumber-ambiguous")

    # Pass 3: position fallback when track/file counts align and the slot is
    # free (file order follows the numbering, so not in a renumbered folder).
    for path, _tags in still_unassigned:
        pos_track = None if renumbered else pos_map.get(path)
        if pos_track is not None and id(pos_track) not in used_track_ids:
            used_track_ids.add(id(pos_track))
            assigned[path] = (pos_track, "position")
        else:
            assigned[path] = (None, "no-match")

    return assigned


def _pick_genre(old_tags: dict, track: dict) -> str:
    """Use catalog genre only when it is Chinese and the file does not already
    have a Chinese genre."""
    new_genre = (track.get("genre") or "").strip()
    old_genre = (old_tags.get("genre") or "").strip()
    if new_genre and has_cjk(new_genre) and not has_cjk(old_genre):
        return new_genre
    return ""


def build_rows(group: AlbumGroup, tagged: list[TaggedFile], candidate: Candidate,
               base_confidence: float, opts) -> list[Row]:
    """Match each file in `group` uniquely to a track in `candidate` and build
    comparison rows.

    Position fallback sorts files by (disc, filename) and tracks by (cd, no);
    the disc comes from tags' discnumber, else group.disc_of."""
    album = {"name": candidate.name, "artist_name": candidate.artist}
    tracks = candidate.tracks
    source = candidate.source
    multi_disc = is_multi_disc(tracks, group)

    assigned = _assign_tracks_unique(group, tagged, tracks, base_confidence)
    # Evidence that this is the right album comes from the files themselves:
    # once at least half are tied to a track by ID, title or duration, rows that
    # rest on the album alone (track number, position) can be trusted. Until
    # then they are no more certain than the album resolution itself.
    supported = sum(1 for track, method in assigned.values()
                    if track is not None and _supports_album(method))
    album_trusted = bool(tagged) and supported / len(tagged) >= 0.5

    rows = []
    for path, tags in tagged:
        track, method = assigned.get(path, (None, "no-match"))
        if not track:
            rows.append(build_row(path, tags, empty_new_tags(),
                                  apply=False, confidence=0.0,
                                  source=source, method=method))
            continue
        new = {
            "title": track.get("name", ""),
            "artist": track.get("artist_name", ""),
            "album": album["name"],
            "albumartist": album["artist_name"],
            "genre": _pick_genre(tags, track),
        }
        conf = _method_confidence(method, base_confidence)
        if not album_trusted and method not in _CORROBORATED_METHODS:
            conf = min(conf, base_confidence)
        row = build_row(path, tags, new,
                        apply=False, confidence=conf,
                        source=source, external_id=track.get("id", ""),
                        method=method, track=track, multi_disc=multi_disc)
        row.apply = auto_check(row, opts.threshold)
        rows.append(row)
    return rows


def _supports_album(method: str) -> bool:
    return method in _CORROBORATED_METHODS or method == "duration"


def album_support(rows: list[Row]) -> float:
    """Share of rows whose match is evidence that the album is the right one."""
    if not rows:
        return 0.0
    return sum(1 for r in rows if _supports_album(r.match_method)) / len(rows)


def match_single_in_catalog(
    path: Path,
    tags: dict,
    catalog_tracks: list[dict],
) -> tuple[dict | None, float, str]:
    """Match a single track against an artist's full track catalog using
    embedded IDs (ISRC/MBID), pinyin/Cantonese/Wade-Giles title similarity,
    duration, and album hint."""
    if not catalog_tracks:
        return None, 0.0, "no-match"

    id_track, id_method = _match_by_embedded_id(tags, catalog_tracks)
    if id_track is not None and (has_cjk(id_track.get("name", "")) or has_cjk(id_track.get("artist_name", ""))):
        return id_track, 1.0, id_method

    raw_title = (tags.get("title") or "").strip()
    stem_title = clean_stem_title(path.stem)
    title_queries = [q for q in (raw_title, stem_title) if q]
    raw_album = (tags.get("album") or "").strip()
    file_dur = tags.get("_duration")
    want_alt = any(_ALT_VERSION_RE.search(q) for q in title_queries)

    best_track = None
    best_total = 0.0
    best_method = "no-match"

    for trk in catalog_tracks:
        tname = trk.get("name") or ""
        if not tname or not (has_cjk(tname) or has_cjk(trk.get("artist_name", ""))):
            continue
        ts = max((_title_score(q, trk) for q in title_queries), default=0.0)
        alb_s = album_name_score(raw_album, trk.get("album_name", "")) if raw_album else 0.0
        diff = duration_diff(file_dur, trk.get("duration"))

        # Must have either strong title match, moderate title + duration/album corroboration,
        # or exact duration match when title is missing.
        dur_close = diff is not None and diff <= DURATION_MATCH_TOLERANCE
        if ts < 0.65:
            if not (not raw_title and diff is not None and diff <= 1.5 and file_dur and file_dur >= _MIN_FINGERPRINT_SECONDS):
                continue
        elif ts < 0.85 and not dur_close and alb_s < 0.75:
            continue

        total = ts
        if dur_close:
            total += 0.14
        elif diff is not None and diff <= 6.0:
            total += 0.05
        elif diff is not None and diff > DURATION_MISMATCH_DELTA:
            total -= 0.18

        if alb_s >= 0.75:
            total += 0.10
        if not want_alt and _ALT_VERSION_RE.search(tname):
            total -= 0.08
        if not want_alt and _ALT_VERSION_RE.search(trk.get("album_name", "")):
            total -= 0.04

        if total > best_total:
            best_total = total
            best_track = trk
            best_method = "artist-catalog+duration" if dur_close else "artist-catalog"

    if best_track is None or best_total < 0.75:
        return None, 0.0, "no-match"
    conf = round(min(0.96, max(0.75, best_total)), 2)
    return best_track, conf, best_method


def rows_status(rows: list[Row]) -> str:
    """Status for a result made of independent per-file matches: "matched"
    when at least one is backed by evidence, "needs_confirm" when there are
    only unconfirmed suggestions, else "unmatched"."""
    hits = [r for r in rows if r.external_id]
    if any(r.confidence > UNCONFIRMED_CONFIDENCE for r in hits):
        return "matched"
    return "needs_confirm" if hits else "unmatched"
