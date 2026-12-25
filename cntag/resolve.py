"""Two-stage album resolution and candidate search.

Stage 1 turns the folder's artist and album into Chinese names (offline
alias table, MusicBrainz/Wikidata, or an iTunes lookup when iTunes comes
first); stage 2 looks the album up in each enabled source in priority order
(see SOURCES). iTunes artist-catalog candidates are offered as rescues.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import threading
from pathlib import Path
from typing import Callable

from . import encyclopedia as _encyc
from .catalog_discogs import (
    discogs_album_detail,
    discogs_resolve_album,
    discogs_resolve_by_barcode,
    discogs_search_candidates,
)
from .catalog_itunes import (
    itunes_album_detail,
    itunes_artist_catalog_candidates,
    itunes_artist_catalog_tracks,
    itunes_search_candidates,
    itunes_search_songs,
    itunes_translate_album,
)
from .catalog_kugou import (
    kugou_album_detail,
    kugou_artist_catalog_tracks,
    kugou_resolve_album,
    kugou_search_candidates,
    kugou_search_songs,
)
from .catalog_musicbrainz import (
    mb_album_detail,
    mb_artist_catalog_tracks,
    mb_resolve_album,
    mb_resolve_by_identifiers,
    mb_search_candidates,
    mb_search_songs,
)
from .catalog_qq import (
    qq_album_detail,
    qq_artist_catalog_tracks,
    qq_resolve_album,
    qq_search_candidates,
    qq_search_songs,
)
from .http import cancelled
from .i18n import tr
from .models import Candidate, Resolution
from .romanization import lookup_artist_alias
from .textutil import album_name_score, has_cjk, most_common_name, to_zh_cn

_FOLDER_NOISE_RE = re.compile(
    r"(?:\s*[\[(](?:19|20)\d{2}[\])]|\s*[\[(](?:flac|mp3|wav|alac|aac|320k|lossless|hi-res|24bit|cd\d*)[\])])+",
    re.IGNORECASE,
)
_FOLDER_SEP_RE = re.compile(r"\s+[-–—]\s+")

LogFn = Callable[[str], None] | None


def _noop(_message: str) -> None:
    pass


def _emit(log: LogFn, message: str) -> None:
    (log or _noop)(message)


# ---------- catalog sources ---------- #

@dataclass
class AlbumQuery:
    """What is known about a folder when its album is looked up in a source."""
    raw_album: str
    raw_artist: str
    cn_album: str
    cn_artist: str
    target: int                            # number of local files
    tagged: list[tuple[Path, dict]]
    ext_rg_id: str = ""                    # MusicBrainz release group found by the encyclopedia stage
    itunes_match: dict | None = None       # stage 1 already found the album on iTunes...
    itunes_tried: bool = False             # ...or already ran this very query there


@dataclass(frozen=True)
class CatalogSource:
    """What one catalog can do; a capability it lacks is None. Adding a
    catalog means one entry in SOURCES (plus its key in models.KNOWN_SOURCES
    and a preset in ui/options.py) — nothing else dispatches on source names.

    resolve(query, opts, cancel)          → (Resolution, (artist, album, track count)) | None
    detail(album_id, opts, cancel)        → (album, tracks)
    songs(text, opts, cancel)             → [track]
    candidates(album, artist, local_count, opts, cancel) → [Candidate]
    artist_tracks(artist_queries, opts, cancel)          → [track]
    by_identifiers(tagged, opts, cancel)  → (album, tracks, via) | None
    artist_candidates(tagged, folder, raw_album, raw_artist, opts, cancel) → [Candidate]
    """
    resolve: Callable | None = None
    detail: Callable | None = None
    songs: Callable | None = None
    candidates: Callable | None = None
    artist_tracks: Callable | None = None
    by_identifiers: Callable | None = None
    artist_candidates: Callable | None = None


def _found_id(source: str, q: AlbumQuery, hit):
    """A resolver that found an album ID: `(album_id, score, expected_artist)`."""
    if not hit:
        return None
    album_id, score, expected_artist = hit
    return (Resolution(source, album_id, score, expected_artist),
            (expected_artist, q.cn_album or q.raw_album, q.target))


def _found_album(source: str, hit):
    """A resolver that fetched the album: `(album, tracks, score, expected_artist)`."""
    if not hit:
        return None
    album, tracks, score, expected_artist = hit
    return (Resolution(source, album["id"], score, expected_artist, album, tracks),
            (album["artist_name"], album["name"], album["track_count"]))


def _resolve_qq(q: AlbumQuery, opts, cancel):
    return _found_id("qq", q, qq_resolve_album(q.raw_album, q.raw_artist, q.target, opts,
                                               cn_album=q.cn_album, cn_artist=q.cn_artist, cancel=cancel))


def _resolve_kugou(q: AlbumQuery, opts, cancel):
    return _found_id("kugou", q, kugou_resolve_album(q.raw_album, q.raw_artist, q.target, opts,
                                                     cn_album=q.cn_album, cn_artist=q.cn_artist, cancel=cancel))


def _resolve_discogs(q: AlbumQuery, opts, cancel):
    return _found_album("discogs", discogs_resolve_album(
        q.raw_album, q.raw_artist, q.target, opts, tagged=q.tagged,
        cn_album=q.cn_album, cn_artist=q.cn_artist, cancel=cancel))


def _resolve_musicbrainz(q: AlbumQuery, opts, cancel):
    return _found_album("musicbrainz", mb_resolve_album(
        q.raw_album, q.raw_artist, q.target, opts, tagged=q.tagged,
        cn_album=q.cn_album, cn_artist=q.cn_artist, ext_rg_id=q.ext_rg_id, cancel=cancel))


def _resolve_itunes(q: AlbumQuery, opts, cancel):
    match = q.itunes_match
    if match is None:
        if q.itunes_tried:
            return None  # stage 1 already ran this exact query
        match = itunes_translate_album(q.cn_album, q.cn_artist, q.target, opts, cancel=cancel)
        if not match:
            return None
        described = (match["artist_name"], match["album_name"], match["track_count"])
    else:
        described = (q.cn_artist, q.cn_album, match["track_count"])
    return Resolution("itunes", match["album_id"], match["score"], q.cn_artist), described


# The lambdas look the client functions up when called, so each entry point
# stays individually replaceable (tests patch them by name in this module).
SOURCES: dict[str, CatalogSource] = {
    "musicbrainz": CatalogSource(
        resolve=_resolve_musicbrainz,
        detail=lambda album_id, opts, cancel: mb_album_detail(album_id, opts, cancel=cancel),
        songs=lambda text, opts, cancel: mb_search_songs(text, opts, cancel=cancel),
        candidates=lambda album, artist, count, opts, cancel: mb_search_candidates(
            album, artist, count, opts, cancel=cancel),
        artist_tracks=lambda queries, opts, cancel: mb_artist_catalog_tracks(queries, opts, cancel=cancel),
        by_identifiers=lambda tagged, opts, cancel: mb_resolve_by_identifiers(tagged, opts, cancel=cancel),
    ),
    "itunes": CatalogSource(
        resolve=_resolve_itunes,
        detail=lambda album_id, opts, cancel: itunes_album_detail(album_id, opts, cancel=cancel),
        songs=lambda text, opts, cancel: itunes_search_songs(text, opts, cancel=cancel),
        candidates=lambda album, artist, count, opts, cancel: itunes_search_candidates(
            album, artist, count, opts, cancel=cancel),
        artist_tracks=lambda queries, opts, cancel: itunes_artist_catalog_tracks(queries, opts, cancel=cancel),
        artist_candidates=lambda tagged, folder, raw_album, raw_artist, opts, cancel: itunes_artist_catalog_candidates(
            tagged, folder, raw_album, raw_artist, opts, cancel=cancel),
    ),
    "qq": CatalogSource(
        resolve=_resolve_qq,
        detail=lambda album_id, opts, cancel: qq_album_detail(album_id, opts, cancel=cancel),
        songs=lambda text, opts, cancel: qq_search_songs(text, opts, cancel=cancel),
        candidates=lambda album, artist, count, opts, cancel: qq_search_candidates(
            album, artist, count, opts, cancel=cancel),
        artist_tracks=lambda queries, opts, cancel: qq_artist_catalog_tracks(queries, opts, cancel=cancel),
    ),
    "kugou": CatalogSource(
        resolve=_resolve_kugou,
        detail=lambda album_id, opts, cancel: kugou_album_detail(album_id, opts, cancel=cancel),
        songs=lambda text, opts, cancel: kugou_search_songs(text, opts, cancel=cancel),
        candidates=lambda album, artist, count, opts, cancel: kugou_search_candidates(
            album, artist, count, opts, cancel=cancel),
        artist_tracks=lambda queries, opts, cancel: kugou_artist_catalog_tracks(queries, opts, cancel=cancel),
    ),
    "discogs": CatalogSource(
        resolve=_resolve_discogs,
        detail=lambda album_id, opts, cancel: discogs_album_detail(album_id, opts, cancel=cancel),
        candidates=lambda album, artist, count, opts, cancel: discogs_search_candidates(
            album, artist, count, opts, cancel=cancel),
        by_identifiers=lambda tagged, opts, cancel: discogs_resolve_by_barcode(tagged, opts, cancel=cancel),
    ),
}


def _capability(source: str, name: str) -> Callable | None:
    entry = SOURCES.get(source)
    return getattr(entry, name) if entry is not None else None


def search_songs(source: str, query: str, opts,
                 cancel: threading.Event | None = None) -> list[dict]:
    search = _capability(source, "songs")
    return search(query, opts, cancel) if search else []


def album_detail(source: str, album_id: str, opts,
                 cancel: threading.Event | None = None) -> tuple[dict, list[dict]]:
    detail = _capability(source, "detail")
    return detail(album_id, opts, cancel) if detail else ({}, [])


def offers(opts, capability: str) -> bool:
    """Whether any enabled source can do `capability` (a CatalogSource field)."""
    return any(_capability(source, capability) for source in opts.sources)


def artist_catalog_candidates(tagged: list[tuple[Path, dict]], folder: Path, raw_album: str, raw_artist: str,
                              opts, cancel: threading.Event | None = None) -> list[Candidate]:
    """Albums from the artist's catalog in the enabled sources that keep one,
    ranked by how well they fit the folder."""
    out: list[Candidate] = []
    for source in opts.sources:
        if cancelled(cancel):
            break
        fetch = _capability(source, "artist_candidates")
        if fetch:
            out.extend(fetch(tagged, folder, raw_album, raw_artist, opts, cancel))
    return out


def identify_album(tagged: list[tuple[Path, dict]], opts,
                   cancel: threading.Event | None = None) -> tuple[str, dict, list[dict], str] | None:
    """Exact lookup by embedded identifiers (ISRC, MusicBrainz ID, barcode) in
    the enabled sources that support it. Returns `(source, album, tracks, via)`."""
    for source in opts.sources:
        if cancelled(cancel):
            return None
        lookup = _capability(source, "by_identifiers")
        hit = lookup(tagged, opts, cancel) if lookup else None
        if hit:
            album, tracks, via = hit
            return source, album, tracks, via
    return None


# ---------- encyclopedia stage ---------- #

def _encyclopedia_resolve(raw_album: str, raw_artist: str,
                          opts, cancel: threading.Event | None = None) -> dict | None:
    """Stage 0: resolve raw artist/album to canonical Chinese names via
    external knowledge bases (MusicBrainz, with Wikidata as fallback)."""
    if not opts.use_encyclopedia or not raw_artist:
        return None
    if has_cjk(raw_album) and has_cjk(raw_artist):
        return None
    if cancelled(cancel):
        return None

    candidates = _encyc.find_artist_candidates(raw_artist, cancel=cancel)
    if not candidates:
        return None
    primary = candidates[0]
    cn_artist = to_zh_cn(primary["cn_name"], opts.simplified)

    # If the user already has a CJK album tag, trust it and just attach the
    # resolved artist name.
    if has_cjk(raw_album):
        return {
            "cn_album": raw_album,
            "cn_artist": cn_artist,
            "source": primary["source"],
            "via": f"{primary['source']}-artist-only",
            "score": 0.85,
            "ext_artist_id": primary["id"],
        }

    # Score albums against raw_album across every available source's
    # discography and pick the global best. An album with a Chinese name only
    # wins a tie: when the best match has none (a live album known only by its
    # English title), another album's Chinese name is not its translation, so
    # just the artist is translated.
    best = None  # (score, has a Chinese name, artist_rec, album_rec, cn_name)
    for artist in candidates:
        if cancelled(cancel):
            return None
        for alb in _encyc.artist_albums(artist, cancel=cancel):
            cand_names = [alb.get("name") or ""] + (alb.get("aliases") or [])
            cand_names = [n for n in cand_names if n]
            if not cand_names:
                continue
            score = round(max(album_name_score(raw_album, nm) for nm in cand_names), 2)
            cn = alb.get("cn_name") or next((n for n in cand_names if has_cjk(n)), "")
            if best is None or (score, bool(cn)) > best[:2]:
                best = (score, bool(cn), artist, alb, cn)

    if not best or best[0] < 0.55:
        return None

    score, _, artist, alb, cn = best
    matched_artist = to_zh_cn(artist.get("cn_name") or primary["cn_name"], opts.simplified)
    return {
        "cn_album": to_zh_cn(cn, opts.simplified) if cn else raw_album,
        "cn_artist": matched_artist,
        "source": artist["source"],
        "via": f"{artist['source']}-discography",
        "score": score,
        "ext_artist_id": artist["id"],
        "ext_album_id": alb.get("id"),
    }


def _most_common_value(values: list[str], ignore_generic: bool = False) -> str:
    return most_common_name(values, ignore_generic)[0]


def _parse_folder_album_artist(folder: Path | None) -> tuple[str, str]:
    """Best-effort `(album, artist)` hint extracted from an album folder name."""
    if folder is None:
        return "", ""
    name = _FOLDER_NOISE_RE.sub("", folder.name or "").strip(" -_.")
    if not name:
        return "", ""
    parts = [p.strip() for p in _FOLDER_SEP_RE.split(name, maxsplit=1) if p.strip()]
    if len(parts) == 2:
        # Format: "Artist - Album"
        return parts[1], parts[0]
    return name, ""


def _raw_album_artist_from_tagged(
    tagged: list[tuple[Path, dict]],
    folder: Path | None = None,
    artist_hint: str = "",
) -> tuple[str, str]:
    """Pick representative `(album, artist)` across all tracks in the folder.
    Uses majority vote (`albumartist` preferred over track `artist` to avoid
    feat. noise on track 1), falling back to folder name and optional parent
    artist hint when tags are absent."""
    albums = [t.get("album") or "" for _, t in tagged]
    album_artists = [t.get("albumartist") or "" for _, t in tagged]
    track_artists = [t.get("artist") or "" for _, t in tagged]

    raw_album = _most_common_value(albums)
    raw_artist = (
        _most_common_value(album_artists, ignore_generic=True)
        or _most_common_value(track_artists, ignore_generic=True)
        or _most_common_value(album_artists)
        or _most_common_value(track_artists)
    )
    if (not raw_album or not raw_artist) and folder is not None:
        folder_album, folder_artist = _parse_folder_album_artist(folder)
        if not raw_album and folder_album:
            raw_album = folder_album
        if not raw_artist and folder_artist:
            raw_artist = folder_artist
    if not raw_artist and artist_hint:
        raw_artist = artist_hint.strip()
    return raw_album, raw_artist


def resolve_artist_chinese(
    raw_artist: str,
    opts,
    cancel: threading.Event | None = None,
) -> str:
    """Resolve an artist name to its canonical Chinese name via offline table
    and optional encyclopedia lookup. Falls back to `raw_artist`."""
    raw = (raw_artist or "").strip()
    if not raw:
        return ""
    if has_cjk(raw):
        return to_zh_cn(raw, opts.simplified)
    offline = lookup_artist_alias(raw, opts.simplified)
    if offline:
        return offline
    if opts.use_encyclopedia and not cancelled(cancel):
        rec = _encyc.find_artist(raw, cancel=cancel)
        if rec and rec.get("cn_name"):
            return to_zh_cn(rec["cn_name"], opts.simplified)
    return raw


def artist_catalog_tracks(
    artist_queries: list[str],
    opts,
    cancel: threading.Event | None = None,
) -> list[dict]:
    """Fetch a deduplicated list of normalized tracks for an artist across the
    enabled catalog sources in priority order."""
    tracks: list[dict] = []
    seen_ids: set[str] = set()

    def _extend(items: list[dict]) -> None:
        for trk in items:
            tid = f"{trk.get('source', '')}:{trk.get('id', '')}"
            if trk.get("id") and tid in seen_ids:
                continue
            if trk.get("id"):
                seen_ids.add(tid)
            tracks.append(trk)

    for source in opts.sources:
        if cancelled(cancel):
            break
        fetch = _capability(source, "artist_tracks")
        if fetch is None:
            continue
        _extend(fetch(artist_queries, opts, cancel))
        if len(tracks) >= 20:
            break
    return tracks


def resolve_album_two_stage(
    tagged: list[tuple[Path, dict]],
    opts,
    log: LogFn = None,
    folder: Path | None = None,
    cancel: threading.Event | None = None,
    artist_hint: str = "",
):
    """Two-stage resolution: translate names to Chinese, then look up the
    album in each enabled source by priority order. Returns a Resolution
    or None; its expected_artist is the translated artist the resolution
    was made against (used by the caller to sanity-check the album)."""
    raw_album, raw_artist = _raw_album_artist_from_tagged(tagged, folder=folder, artist_hint=artist_hint)
    if not raw_album and not raw_artist:
        return None
    if cancelled(cancel):
        return None

    target = len(tagged)
    cn_album, cn_artist = raw_album, raw_artist
    itunes_match: dict | None = None
    itunes_tried_same = False
    ext_rg_id = ""

    # Fast offline artist alias lookup (0 ms; avoids unnecessary MB/WD calls
    # when album is already CJK, and gives catalog queries a canonical Chinese artist).
    offline_artist = (
        lookup_artist_alias(raw_artist, opts.simplified)
        if raw_artist and not has_cjk(raw_artist)
        else None
    )
    if offline_artist:
        cn_artist = offline_artist

    # Stage 0: encyclopedia (MusicBrainz/Wikidata) entity resolution
    encyc_match = None
    if offline_artist and has_cjk(raw_album):
        cn_album = to_zh_cn(raw_album, opts.simplified)
        _emit(log, tr("已翻译：{0} / {1} → {2} / {3}",
                      raw_artist, raw_album, cn_artist, cn_album))
    else:
        encyc_match = _encyclopedia_resolve(raw_album, raw_artist, opts, cancel=cancel)
    if cancelled(cancel):
        return None
    if encyc_match:
        cn_album = encyc_match["cn_album"]
        cn_artist = encyc_match["cn_artist"]
        if encyc_match.get("source") == "mb" and encyc_match.get("ext_album_id"):
            ext_rg_id = str(encyc_match["ext_album_id"])
        _emit(log, tr("已翻译：{0} / {1} → {2} / {3}",
                      raw_artist, raw_album, cn_artist, cn_album))
    elif has_cjk(cn_album) and has_cjk(cn_artist):
        pass  # already Chinese; no translation needed
    elif opts.sources and opts.sources[0] == "itunes":
        # Stage 1: iTunes-translate fallback (only pre-run when iTunes is primary)
        itunes_match = itunes_translate_album(cn_album, cn_artist, target, opts, cancel=cancel)
        itunes_tried_same = True
        if cancelled(cancel):
            return None
        if itunes_match:
            cn_album = itunes_match["album_name"]
            cn_artist = itunes_match["artist_name"]
            _emit(log, tr("已翻译：{0} / {1} → {2} / {3}",
                          raw_artist, raw_album, cn_artist, cn_album))
        else:
            _emit(log, tr("无法翻译：{0} / {1}", raw_artist, raw_album))

    # Stage 2: look up album in each enabled source in priority order
    query = AlbumQuery(raw_album, raw_artist, cn_album, cn_artist, target, tagged,
                       ext_rg_id=ext_rg_id, itunes_match=itunes_match, itunes_tried=itunes_tried_same)
    for source in opts.sources:
        if cancelled(cancel):
            return None
        resolve = _capability(source, "resolve")
        hit = resolve(query, opts, cancel) if resolve else None
        if hit:
            resolution, (artist, album, count) = hit
            _emit(log, tr("已解析专辑：{0} - {1}（{2} 首曲目）", artist, album, count))
            return resolution
    return None


# ---------- manual candidate search ---------- #

def search_candidates(album: str, artist: str, local_count: int, opts,
                      cancel: threading.Event | None = None) -> list[Candidate]:
    """Album candidates across the enabled catalog sources for a
    user-supplied album/artist query, with tracklists filled in."""
    album = (album or "").strip()
    artist = (artist or "").strip()
    if not album and not artist:
        return []
    if cancelled(cancel):
        return []

    all_candidates: list[Candidate] = []
    sources = tuple(opts.sources)

    for source in sources:
        if cancelled(cancel):
            break
        search = _capability(source, "candidates")
        if search:
            all_candidates.extend(search(album, artist, local_count, opts, cancel))

    # Keep priority order for ties, limit total displayed candidates.
    return all_candidates[:8]
