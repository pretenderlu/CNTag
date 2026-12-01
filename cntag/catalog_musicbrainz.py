"""MusicBrainz first-class catalog client.

Provides fast, cache-backed album & track metadata directly from MusicBrainz:
- Exact lookup by embedded ISRC / MusicBrainz Release ID / Release-Group ID / Barcode.
- Release-group → best Chinese Release selection (complete tracklist, durations,
  recording aliases, ISRCs, and Cover Art Archive artwork URL).
- Artist discography & recording catalog for album scanning, artist-singles batch
  matching, and manual candidate search.

Normalized shapes match catalog_itunes.py so matching/scanner/UI are source-agnostic:
  song:  {source, id, name, artist_name, album_id, album_name,
          album_artist_name, genre, duration, no, cd, aliases, isrcs, storefront}
  album: {source, id, name, artist_name, track_count, genre, storefront,
          artwork_url, release_date}
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

from . import cache as _cache
from . import encyclopedia as _encyc
from .matching import duration_match_ratio
from .models import Candidate, Track
from .romanization import lookup_artist_alias
from .textutil import artists_match, has_cjk, name_match_score, parse_int, to_zh_cn

_MB_CACHE_TTL = 30 * 24 * 3600
_MB_EMPTY_TTL = 3 * 24 * 3600
_PREFERRED_COUNTRIES = {"TW": 4, "HK": 4, "CN": 4, "SG": 3, "MO": 3, "XW": 2, "JP": 1}
_COVER_ART_URL = "https://coverartarchive.org/release/{}/front-500"
_RG_COVER_ART_URL = "https://coverartarchive.org/release-group/{}/front-500"
_LATIN_RE = re.compile(r"[A-Za-z]")


def _artwork_url(release_id: str) -> str:
    return _COVER_ART_URL.format(release_id) if release_id else ""


def _artist_credit_name(credits: list[dict] | None, simplified: bool, fallback_artist: str = "") -> str:
    """Format a MusicBrainz `artist-credit` list, preferring Chinese aliases
    for each credited artist when available."""
    if not credits:
        return to_zh_cn(fallback_artist, simplified) if fallback_artist else ""
    parts: list[str] = []
    for item in credits:
        if isinstance(item, str):
            parts.append(item)
            continue
        artist = item.get("artist") or {}
        raw_name = item.get("name") or artist.get("name") or ""
        zh = _encyc._pick_zh_name(artist.get("aliases") or [], raw_name)
        if not zh and raw_name and not has_cjk(raw_name):
            zh = lookup_artist_alias(raw_name, simplified=simplified)
        display = to_zh_cn(zh or raw_name, simplified)
        if display:
            parts.append(display)
        joinphrase = item.get("joinphrase") or ""
        if joinphrase and display:
            parts.append(joinphrase)
    text = "".join(parts).strip()
    if text:
        return text
    return to_zh_cn(fallback_artist, simplified) if fallback_artist else ""


def _collect_aliases(obj: dict) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for al in obj.get("aliases") or []:
        nm = (al.get("name") or "").strip()
        if nm and nm.casefold() not in seen:
            seen.add(nm.casefold())
            out.append(nm)
    return out


def _normalize_release(
    rel: dict,
    opts,
    *,
    cn_artist_hint: str = "",
    cn_album_hint: str = "",
) -> tuple[dict, list[dict]]:
    """Convert a MusicBrainz release payload (with media/tracks/recordings) into
    the shared `(album, tracks)` normalized format."""
    release_id = str(rel.get("id") or "")
    if not release_id:
        return {}, []

    raw_title = (rel.get("title") or "").strip()
    if not has_cjk(raw_title) and cn_album_hint and has_cjk(cn_album_hint):
        album_title = to_zh_cn(cn_album_hint, opts.simplified)
    else:
        album_title = to_zh_cn(raw_title, opts.simplified)

    album_artist = _artist_credit_name(
        rel.get("artist-credit"), opts.simplified, fallback_artist=cn_artist_hint
    )
    if not has_cjk(album_artist) and cn_artist_hint and has_cjk(cn_artist_hint):
        album_artist = to_zh_cn(cn_artist_hint, opts.simplified)

    country = (rel.get("country") or "").strip().upper()
    release_date = (rel.get("date") or "")[:10]

    tracks: list[dict] = []
    media = rel.get("media") or []
    for m_idx, medium in enumerate(media, start=1):
        cd = parse_int(medium.get("position")) or m_idx
        for t_idx, trk in enumerate(medium.get("tracks") or [], start=1):
            rec = trk.get("recording") or {}
            rec_id = str(rec.get("id") or trk.get("id") or "")
            raw_tname = (trk.get("title") or rec.get("title") or "").strip()
            rec_aliases = _collect_aliases(rec)
            # Prefer a Chinese recording alias if the release track title is non-CJK.
            zh_title = _encyc._pick_zh_name(rec.get("aliases") or [], raw_tname)
            tname = to_zh_cn(zh_title or raw_tname, opts.simplified)
            if raw_tname and raw_tname != tname and raw_tname not in rec_aliases:
                rec_aliases.append(raw_tname)
            rec_aliases = [a for a in rec_aliases if a != tname]

            t_artist = _artist_credit_name(
                trk.get("artist-credit") or rec.get("artist-credit"),
                opts.simplified,
                fallback_artist=album_artist,
            )
            if not has_cjk(t_artist) and album_artist and has_cjk(album_artist):
                # Only substitute when artist matches or is empty.
                if not t_artist or artists_match(t_artist, album_artist) is True:
                    t_artist = album_artist

            raw_len = trk.get("length") or rec.get("length")
            duration = round(raw_len / 1000.0, 2) if isinstance(raw_len, (int, float)) and raw_len > 0 else None
            no = parse_int(trk.get("position")) or parse_int(trk.get("number")) or t_idx
            isrcs = [str(x).upper() for x in (rec.get("isrcs") or []) if x]

            tracks.append(Track(
                source="musicbrainz",
                id=rec_id,
                name=tname,
                artist_name=t_artist or album_artist,
                album_id=release_id,
                album_name=album_title,
                album_artist_name=album_artist,
                genre="",
                duration=duration,
                no=no,
                cd=cd,
                aliases=rec_aliases,
                isrcs=isrcs,
                storefront=country,
            ))

    if not tracks:
        return {}, []

    album = {
        "source": "musicbrainz",
        "id": release_id,
        "name": album_title,
        "artist_name": album_artist,
        "track_count": len(tracks),
        "genre": "",
        "storefront": country,
        "artwork_url": _artwork_url(release_id),
        "release_date": release_date,
        "release_group_id": str((rel.get("release-group") or {}).get("id") or ""),
    }
    return album, tracks


def _score_release_candidate(
    album: dict,
    tracks: list[dict],
    raw_rel: dict,
    target_count: int,
    tagged: list[tuple[Path, dict]] | None = None,
) -> float:
    """Rank releases within a release-group: Chinese tracks & title first,
    then duration/track-count fit, official status, and Greater China region."""
    if not tracks:
        return -1.0
    cjk_tracks = sum(1 for t in tracks if has_cjk(t.get("name", "")))
    cjk_ratio = cjk_tracks / len(tracks)
    title_cjk = 1.0 if has_cjk(raw_rel.get("title") or "") else 0.0
    country_bonus = _PREFERRED_COUNTRIES.get((raw_rel.get("country") or "").upper(), 0) / 4.0
    official = 1.0 if (raw_rel.get("status") or "").lower() == "official" else 0.3

    if target_count > 0:
        diff = abs(len(tracks) - target_count)
        count_score = 1.0 if diff == 0 else (0.85 if diff <= 1 else (0.6 if diff <= 3 else 0.25))
    else:
        count_score = 0.6

    dur_ratio = duration_match_ratio(tagged, tracks) if tagged else None
    dur_bonus = (dur_ratio * 0.35) if dur_ratio is not None else 0.0

    return (
        cjk_ratio * 2.2
        + title_cjk * 0.5
        + count_score * 0.6
        + dur_bonus
        + official * 0.25
        + country_bonus * 0.25
    )


def _slim_aliases(aliases: list[dict] | None, cjk_only: bool) -> list[dict]:
    return [
        {k: al[k] for k in ("name", "locale", "primary", "type") if al.get(k)}
        for al in aliases or []
        if al.get("name") and (not cjk_only or has_cjk(al["name"]))
    ]


def _slim_credit(credits: list | None) -> list:
    out = []
    for item in credits or []:
        if isinstance(item, str):
            out.append(item)
            continue
        artist = item.get("artist") or {}
        out.append({
            "name": item.get("name") or "",
            "joinphrase": item.get("joinphrase") or "",
            # Only Chinese aliases are ever read from an artist.
            "artist": {"name": artist.get("name") or "",
                       "aliases": _slim_aliases(artist.get("aliases"), cjk_only=True)},
        })
    return out


def _slim_release(rel: dict) -> dict:
    """Keep only what normalization and scoring read. MusicBrainz repeats
    every credited artist's full alias list on every track, so one release
    group runs to hundreds of KB; slimmed it is a few percent of that.
    Credits identical to the enclosing one are dropped (they fall back to it)."""
    release_credit = _slim_credit(rel.get("artist-credit"))
    media = []
    for medium in rel.get("media") or []:
        tracks = []
        for trk in medium.get("tracks") or []:
            rec = trk.get("recording") or {}
            rec_credit = _slim_credit(rec.get("artist-credit"))
            trk_credit = _slim_credit(trk.get("artist-credit"))
            slim_rec = {
                "id": rec.get("id"), "title": rec.get("title"), "length": rec.get("length"),
                "isrcs": rec.get("isrcs") or [],
                "aliases": _slim_aliases(rec.get("aliases"), cjk_only=False),
            }
            if rec_credit and rec_credit != release_credit:
                slim_rec["artist-credit"] = rec_credit
            slim_trk = {
                "id": trk.get("id"), "title": trk.get("title"), "length": trk.get("length"),
                "position": trk.get("position"), "number": trk.get("number"),
                "recording": slim_rec,
            }
            if trk_credit and trk_credit not in (rec_credit, release_credit):
                slim_trk["artist-credit"] = trk_credit
            tracks.append(slim_trk)
        media.append({"position": medium.get("position"), "tracks": tracks})
    slim = {
        "id": rel.get("id"), "title": rel.get("title"), "status": rel.get("status"),
        "country": rel.get("country"), "date": rel.get("date"),
        "artist-credit": release_credit, "media": media,
    }
    if (rel.get("release-group") or {}).get("id"):
        slim["release-group"] = {"id": rel["release-group"]["id"]}
    return slim


def _slim_recording(rec: dict) -> dict:
    """A recording from a search or browse response, cut down to what is read."""
    return {
        "id": rec.get("id"), "title": rec.get("title"), "length": rec.get("length"),
        "score": rec.get("score"),
        "isrcs": rec.get("isrcs") or [],
        "aliases": _slim_aliases(rec.get("aliases"), cjk_only=False),
        "artist-credit": _slim_credit(rec.get("artist-credit")),
        "releases": [
            {"id": rel.get("id"), "title": rel.get("title"), "country": rel.get("country"),
             "status": rel.get("status"),
             "release-group": {"id": (rel.get("release-group") or {}).get("id")}}
            for rel in rec.get("releases") or []
        ],
    }


def _slim_release_group(rg: dict) -> dict:
    return {"id": rg.get("id"), "title": rg.get("title"), "score": rg.get("score"),
            "artist-credit": _slim_credit(rg.get("artist-credit"))}


def _add_sibling_titles(releases: list[dict]) -> None:
    """Give every recording the titles it carries on the group's other
    releases, as aliases. Transliterated and translated editions (often
    pseudo-releases) reuse the original's recordings, so a file tagged
    `Qíngtiān` or `Sunny Day` then matches 晴天 exactly instead of by guesswork."""
    titles: dict[str, list[str]] = {}
    for rel in releases:
        for medium in rel.get("media") or []:
            for trk in medium.get("tracks") or []:
                rec = trk.get("recording") or {}
                rec_id = rec.get("id")
                for title in (trk.get("title"), rec.get("title")):
                    title = (title or "").strip()
                    if rec_id and title and title not in titles.setdefault(rec_id, []):
                        titles[rec_id].append(title)
    for rel in releases:
        for medium in rel.get("media") or []:
            for trk in medium.get("tracks") or []:
                rec = trk.get("recording") or {}
                known = {(al.get("name") or "").casefold() for al in rec.get("aliases") or []}
                # Plain Chinese titles first: the first Chinese alias names the track
                # when its own title isn't Chinese.
                extra = sorted(titles.get(rec.get("id"), []),
                               key=lambda t: (not has_cjk(t), bool(_LATIN_RE.search(t)), len(t)))
                for title in extra:
                    if title.casefold() not in known:
                        known.add(title.casefold())
                        rec.setdefault("aliases", []).append({"name": title})


def _fetch_release_raw(release_id: str, cancel: threading.Event | None = None) -> dict | None:
    if not release_id:
        return None
    cached = _cache.get("mb_release", release_id, ttl=_MB_CACHE_TTL)
    if isinstance(cached, dict):
        return cached or None
    data = _encyc._mb_get(
        f"release/{release_id}",
        {"inc": "recordings+artist-credits+aliases+isrcs+release-groups"},
        cancel=cancel,
    )
    if not data:
        return None
    data = _slim_release(data)
    _cache.set("mb_release", release_id, data)
    return data


def _fetch_rg_releases_raw(rg_id: str, cancel: threading.Event | None = None) -> list[dict]:
    if not rg_id:
        return []
    hit, cached = _cache.lookup("mb_rg_releases", rg_id, _MB_CACHE_TTL, _MB_EMPTY_TTL)
    if hit and isinstance(cached, list):
        return cached
    data = _encyc._mb_get(
        "release",
        {
            "release-group": rg_id,
            "inc": "recordings+artist-credits+aliases+isrcs",
            "limit": 25,
        },
        cancel=cancel,
    )
    if not data:
        return []
    releases = [_slim_release(rel) for rel in data.get("releases") or []]
    _cache.set("mb_rg_releases", rg_id, releases)
    return releases


def mb_album_detail(
    release_id: str,
    opts,
    cancel: threading.Event | None = None,
) -> tuple[dict, list[dict]]:
    """Fetch a single MusicBrainz Release by its MBID."""
    raw = _fetch_release_raw(release_id, cancel=cancel)
    if not raw:
        return {}, []
    return _normalize_release(raw, opts)


def mb_release_group_best_release(
    rg_id: str,
    target_count: int,
    opts,
    *,
    tagged: list[tuple[Path, dict]] | None = None,
    cn_artist_hint: str = "",
    cn_album_hint: str = "",
    cancel: threading.Event | None = None,
) -> tuple[dict, list[dict]]:
    """Fetch all candidate releases for `rg_id` in one API call and return the
    highest-scoring Chinese release."""
    releases = _fetch_rg_releases_raw(rg_id, cancel=cancel)
    if not releases:
        return {}, []
    _add_sibling_titles(releases)
    best_pair: tuple[dict, list[dict]] = ({}, [])
    best_raw: dict | None = None
    best_score = -2.0
    for rel in releases:
        album, tracks = _normalize_release(
            rel, opts, cn_artist_hint=cn_artist_hint, cn_album_hint=cn_album_hint
        )
        if not album or not tracks:
            continue
        score = _score_release_candidate(album, tracks, rel, target_count, tagged=tagged)
        if score > best_score:
            best_score = score
            best_pair = (album, tracks)
            best_raw = rel
    if best_raw is not None and best_pair[0].get("id"):
        # Populate single-release cache so subsequent album_detail() hits locally in 0 ms.
        _cache.set("mb_release", best_pair[0]["id"], best_raw)
        # Cover art is filed under official releases; the group endpoint serves
        # it whichever edition (often an art-less pseudo-release) was picked.
        best_pair[0]["release_group_id"] = rg_id
        best_pair[0]["artwork_url"] = _RG_COVER_ART_URL.format(rg_id)
    return best_pair


def _mb_search_release_groups(query: str, limit: int = 8,
                              cancel: threading.Event | None = None) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return []
    ck = f"{q.casefold()}:{limit}"
    hit, cached = _cache.lookup("mb_rg_search", ck, _MB_CACHE_TTL, _MB_EMPTY_TTL)
    if hit and isinstance(cached, list):
        return cached
    data = _encyc._mb_get("release-group", {"query": q, "limit": limit}, cancel=cancel)
    if not data:
        return []
    rgs = [_slim_release_group(rg) for rg in data.get("release-groups") or []]
    _cache.set("mb_rg_search", ck, rgs)
    return rgs


def _mb_lookup_by_isrc(isrc: str, cancel: threading.Event | None = None) -> list[dict]:
    code = (isrc or "").strip().upper()
    if not code:
        return []
    hit, cached = _cache.lookup("mb_isrc", code, _MB_CACHE_TTL, _MB_EMPTY_TTL)
    if hit and isinstance(cached, list):
        return cached
    data = _encyc._mb_get(
        "recording",
        {"query": f"isrc:{code}", "limit": 5},
        cancel=cancel,
    )
    if not data:
        return []
    recs = [_slim_recording(rec) for rec in data.get("recordings") or []]
    _cache.set("mb_isrc", code, recs)
    return recs


def _mb_lookup_by_barcode(barcode: str, cancel: threading.Event | None = None) -> list[dict]:
    code = "".join(ch for ch in (barcode or "") if ch.isdigit())
    if len(code) < 8:
        return []
    hit, cached = _cache.lookup("mb_barcode", code, _MB_CACHE_TTL, _MB_EMPTY_TTL)
    if hit and isinstance(cached, list):
        return cached
    data = _encyc._mb_get("release", {"query": f"barcode:{code}", "limit": 5}, cancel=cancel)
    if not data:
        return []
    rels = [{"id": rel.get("id"), "release-group": {"id": (rel.get("release-group") or {}).get("id")}}
            for rel in data.get("releases") or []]
    _cache.set("mb_barcode", code, rels)
    return rels


def mb_resolve_by_identifiers(
    tagged: list[tuple[Path, dict]],
    opts,
    cancel: threading.Event | None = None,
) -> tuple[dict, list[dict], str] | None:
    """Fast-path exact resolution using embedded MusicBrainz IDs, Barcode, or ISRC.
    Returns `(album, tracks, via)` or None."""
    if cancel is not None and cancel.is_set():
        return None
    target_count = len(tagged)

    # 1. Embedded MusicBrainz Release-Group ID or Release ID
    rg_id = ""
    rel_id = ""
    barcode = ""
    isrcs: list[str] = []
    for _p, tags in tagged:
        ids = tags.get("_ids") or {}
        if not rg_id and ids.get("mb_release_group_id"):
            rg_id = ids["mb_release_group_id"]
        if not rel_id and ids.get("mb_album_id"):
            rel_id = ids["mb_album_id"]
        if not barcode and ids.get("barcode"):
            barcode = ids["barcode"]
        if ids.get("isrc") and ids["isrc"] not in isrcs:
            isrcs.append(ids["isrc"])

    if rg_id:
        album, tracks = mb_release_group_best_release(rg_id, target_count, opts, tagged=tagged, cancel=cancel)
        if album and tracks:
            return album, tracks, "mb-id"

    if rel_id:
        raw = _fetch_release_raw(rel_id, cancel=cancel)
        if raw:
            rel_rg = str((raw.get("release-group") or {}).get("id") or "")
            album, tracks = _normalize_release(raw, opts)
            # If the tagged release itself lacks Chinese tracks, check sibling Chinese releases in the same RG.
            if rel_rg and (not tracks or sum(1 for t in tracks if has_cjk(t.get("name", ""))) < len(tracks) / 2):
                best_alb, best_trks = mb_release_group_best_release(
                    rel_rg, target_count, opts, tagged=tagged, cancel=cancel
                )
                if best_alb and best_trks:
                    return best_alb, best_trks, "mb-id"
            if album and tracks:
                return album, tracks, "mb-id"

    # 2. Barcode lookup
    if barcode:
        rels = _mb_lookup_by_barcode(barcode, cancel=cancel)
        for rel in rels:
            rel_rg = str((rel.get("release-group") or {}).get("id") or "")
            if rel_rg:
                album, tracks = mb_release_group_best_release(rel_rg, target_count, opts, tagged=tagged, cancel=cancel)
                if album and tracks:
                    return album, tracks, "mb-barcode"
            rid = str(rel.get("id") or "")
            if rid:
                album, tracks = mb_album_detail(rid, opts, cancel=cancel)
                if album and tracks:
                    return album, tracks, "mb-barcode"

    # 3. ISRC lookup (sample up to 2 distinct ISRCs)
    rg_votes: dict[str, int] = {}
    for code in isrcs[:2]:
        if cancel is not None and cancel.is_set():
            return None
        for rec in _mb_lookup_by_isrc(code, cancel=cancel):
            for rel in rec.get("releases") or []:
                rg = str((rel.get("release-group") or {}).get("id") or "")
                if rg:
                    rg_votes[rg] = rg_votes.get(rg, 0) + 1
    if rg_votes:
        best_rg = max(rg_votes.items(), key=lambda kv: kv[1])[0]
        album, tracks = mb_release_group_best_release(best_rg, target_count, opts, tagged=tagged, cancel=cancel)
        if album and tracks:
            return album, tracks, "mb-isrc"

    return None


def mb_resolve_album(
    raw_album: str,
    raw_artist: str,
    target_count: int,
    opts,
    *,
    tagged: list[tuple[Path, dict]] | None = None,
    cn_album: str = "",
    cn_artist: str = "",
    ext_rg_id: str = "",
    cancel: threading.Event | None = None,
) -> tuple[dict, list[dict], float, str] | None:
    """Resolve an album directly in MusicBrainz and return `(album, tracks, score, expected_artist)`."""
    if cancel is not None and cancel.is_set():
        return None
    artist_q = (cn_artist or raw_artist or "").strip()
    album_q = (cn_album or raw_album or "").strip()
    expected_artist = artist_q or raw_artist

    # Shortcut: Stage 0 encyclopedia already identified the exact MB release-group ID!
    if ext_rg_id:
        album, tracks = mb_release_group_best_release(
            ext_rg_id, target_count, opts,
            tagged=tagged, cn_artist_hint=artist_q, cn_album_hint=album_q, cancel=cancel,
        )
        if album and tracks and _has_chinese_content(album, tracks):
            return album, tracks, 0.94, expected_artist

    # Path A: Find artist in MB → scan cached discography with multi-romanization matching.
    if artist_q and album_q:
        artist_rec = _encyc._mb_find_artist(artist_q, cancel=cancel)
        if (not artist_rec) and raw_artist and raw_artist != artist_q:
            artist_rec = _encyc._mb_find_artist(raw_artist, cancel=cancel)
        if artist_rec and artist_rec.get("id"):
            mb_cn_artist = to_zh_cn(artist_rec.get("cn_name") or artist_q, opts.simplified)
            expected_artist = mb_cn_artist or expected_artist
            best_rg = None
            best_score = 0.0
            for rg in _encyc._mb_artist_albums(artist_rec["id"], cancel=cancel):
                names = [rg.get("name") or ""] + list(rg.get("aliases") or [])
                if rg.get("cn_name"):
                    names.append(rg["cn_name"])
                for q in {x for x in (album_q, raw_album) if x}:
                    for nm in names:
                        if not nm:
                            continue
                        sc = name_match_score(q, nm)
                        if sc > best_score:
                            best_score = sc
                            best_rg = rg
            if best_rg and best_score >= 0.65 and best_rg.get("id"):
                album, tracks = mb_release_group_best_release(
                    best_rg["id"], target_count, opts,
                    tagged=tagged,
                    cn_artist_hint=mb_cn_artist,
                    cn_album_hint=best_rg.get("cn_name") or album_q,
                    cancel=cancel,
                )
                if album and tracks and _has_chinese_content(album, tracks):
                    return album, tracks, round(min(0.96, max(0.75, best_score)), 2), expected_artist

    # Path B: Direct release-group search.
    if not album_q:
        return None
    safe_alb = album_q.replace('"', "").replace("\\", "")
    if artist_q:
        safe_art = artist_q.replace('"', "").replace("\\", "")
        query = f'releasegroup:"{safe_alb}" AND artist:"{safe_art}"'
    else:
        query = f'releasegroup:"{safe_alb}"'
    rgs = _mb_search_release_groups(query, limit=6, cancel=cancel)
    if not rgs and artist_q:
        rgs = _mb_search_release_groups(f"{safe_art} {safe_alb}", limit=6, cancel=cancel)
    if not rgs:
        return None

    scored_rgs = []
    for idx, rg in enumerate(rgs):
        rg_title = rg.get("title") or ""
        rg_artist = _artist_credit_name(rg.get("artist-credit"), opts.simplified)
        if artist_q and artists_match(artist_q, rg_artist) is False:
            continue
        ns = max(
            name_match_score(q, rg_title)
            for q in {x for x in (album_q, raw_album) if x}
        )
        mb_sc = int(rg.get("score") or 0) / 100.0
        total = ns * 0.65 + mb_sc * 0.35 - idx * 0.03
        scored_rgs.append((total, rg))

    if not scored_rgs:
        return None
    scored_rgs.sort(key=lambda x: x[0], reverse=True)
    top_score, top_rg = scored_rgs[0]
    if top_score < 0.55 or not top_rg.get("id"):
        return None
    album, tracks = mb_release_group_best_release(
        top_rg["id"], target_count, opts,
        tagged=tagged, cn_artist_hint=expected_artist, cn_album_hint=album_q, cancel=cancel,
    )
    if album and tracks and _has_chinese_content(album, tracks):
        return album, tracks, round(min(0.95, max(0.65, top_score)), 2), expected_artist
    return None


def _has_chinese_content(album: dict, tracks: list[dict]) -> bool:
    if has_cjk(album.get("name", "")) or has_cjk(album.get("artist_name", "")):
        return True
    return any(has_cjk(t.get("name", "")) or has_cjk(t.get("artist_name", "")) for t in tracks)


def mb_search_candidates(
    album: str,
    artist: str,
    local_count: int,
    opts,
    cancel: threading.Event | None = None,
    limit: int = 5,
) -> list[Candidate]:
    """Search MusicBrainz for candidate albums with full tracklists."""
    album = (album or "").strip()
    artist = (artist or "").strip()
    if not album and not artist:
        return []
    if cancel is not None and cancel.is_set():
        return []

    cn_artist = lookup_artist_alias(artist, opts.simplified) or artist
    safe_alb = album.replace('"', "").replace("\\", "")
    safe_art = cn_artist.replace('"', "").replace("\\", "")

    rg_pool: list[tuple[float, str, str, str]] = []  # (score, rg_id, title_hint, artist_hint)
    seen_rg: set[str] = set()

    # Phase A: direct release-group search
    if safe_alb and safe_art:
        q = f'releasegroup:"{safe_alb}" AND artist:"{safe_art}"'
    elif safe_alb:
        q = f'releasegroup:"{safe_alb}"'
    else:
        q = f'artist:"{safe_art}"'
    rgs = _mb_search_release_groups(q, limit=8, cancel=cancel)
    if not rgs and safe_alb and safe_art:
        rgs = _mb_search_release_groups(f"{safe_art} {safe_alb}", limit=8, cancel=cancel)
    for idx, rg in enumerate(rgs):
        rg_id = str(rg.get("id") or "")
        if not rg_id or rg_id in seen_rg:
            continue
        seen_rg.add(rg_id)
        title = rg.get("title") or ""
        art = _artist_credit_name(rg.get("artist-credit"), opts.simplified)
        ns = name_match_score(album, title) if album else 0.5
        mb_sc = int(rg.get("score") or 0) / 100.0
        sc = ns * 0.55 + mb_sc * 0.35 + max(0.0, 1.0 - idx * 0.1) * 0.10
        rg_pool.append((sc, rg_id, title, art or cn_artist))

    # Phase B: artist discography (cached)
    if cn_artist and not (cancel is not None and cancel.is_set()):
        art_rec = _encyc._mb_find_artist(cn_artist, cancel=cancel)
        if art_rec and art_rec.get("id"):
            mb_art = to_zh_cn(art_rec.get("cn_name") or cn_artist, opts.simplified)
            for rg in _encyc._mb_artist_albums(art_rec["id"], cancel=cancel):
                rg_id = str(rg.get("id") or "")
                if not rg_id or rg_id in seen_rg:
                    continue
                names = [rg.get("name") or ""] + list(rg.get("aliases") or [])
                ns = max((name_match_score(album, nm) for nm in names if nm), default=0.0) if album else 0.45
                if album and ns < 0.45:
                    continue
                seen_rg.add(rg_id)
                rg_pool.append((ns + 0.05, rg_id, rg.get("cn_name") or rg.get("name") or "", mb_art))

    rg_pool.sort(key=lambda x: x[0], reverse=True)
    out: list[Candidate] = []
    for sc, rg_id, title_hint, artist_hint in rg_pool[:limit]:
        if cancel is not None and cancel.is_set():
            break
        alb_dict, tracks = mb_release_group_best_release(
            rg_id, local_count, opts,
            cn_artist_hint=artist_hint, cn_album_hint=title_hint, cancel=cancel,
        )
        if not alb_dict or not tracks:
            continue
        out.append(Candidate(
            source="musicbrainz",
            album_id=alb_dict["id"],
            name=alb_dict["name"],
            artist=alb_dict["artist_name"],
            track_count=len(tracks),
            tracks=sorted(tracks, key=lambda t: (t.get("cd") or 1, t.get("no") or 0)),
            via="mb-release",
            score=round(sc, 3),
            artwork_url=alb_dict.get("artwork_url", ""),
            release_date=alb_dict.get("release_date", ""),
            storefront=alb_dict.get("storefront", ""),
        ))
    return out


def mb_search_songs(
    query: str,
    opts,
    cancel: threading.Event | None = None,
) -> list[dict]:
    """Search MusicBrainz recordings for per-track matching."""
    q = (query or "").strip()
    if not q or (cancel is not None and cancel.is_set()):
        return []
    ck = f"{q.casefold()}:{opts.limit}"
    cached = _cache.get("mb_rec_search", ck, ttl=_MB_CACHE_TTL)
    if isinstance(cached, list):
        recs = cached
    else:
        data = _encyc._mb_get("recording", {"query": q, "limit": opts.limit}, cancel=cancel)
        if not data:
            return []
        recs = [_slim_recording(rec) for rec in data.get("recordings") or []]
        _cache.set("mb_rec_search", ck, recs)

    out: list[dict] = []
    for rec in recs:
        rec_id = str(rec.get("id") or "")
        raw_name = (rec.get("title") or "").strip()
        zh_name = _encyc._pick_zh_name(rec.get("aliases") or [], raw_name)
        name = to_zh_cn(zh_name or raw_name, opts.simplified)
        artist_name = _artist_credit_name(rec.get("artist-credit"), opts.simplified)
        releases = rec.get("releases") or []
        # Prefer a Chinese-titled official release for album metadata.
        best_rel = None
        if releases:
            releases_sorted = sorted(
                releases,
                key=lambda r: (
                    1 if has_cjk(r.get("title") or "") else 0,
                    _PREFERRED_COUNTRIES.get((r.get("country") or "").upper(), 0),
                    1 if (r.get("status") or "").lower() == "official" else 0,
                ),
                reverse=True,
            )
            best_rel = releases_sorted[0]
        album_id = str((best_rel or {}).get("id") or "")
        album_name = to_zh_cn((best_rel or {}).get("title") or "", opts.simplified)
        raw_len = rec.get("length")
        duration = round(raw_len / 1000.0, 2) if isinstance(raw_len, (int, float)) and raw_len > 0 else None
        out.append(Track(
            source="musicbrainz",
            id=rec_id,
            name=name,
            artist_name=artist_name,
            album_id=album_id,
            album_name=album_name,
            album_artist_name=artist_name,
            genre="",
            duration=duration,
            no=None,
            cd=1,
            aliases=_collect_aliases(rec),
            isrcs=[str(x).upper() for x in (rec.get("isrcs") or []) if x],
            storefront=(best_rel or {}).get("country") or "",
        ))
    return out


def mb_artist_catalog_tracks(
    artist_queries: list[str],
    opts,
    cancel: threading.Event | None = None,
) -> list[dict]:
    """Fetch a cached recording catalog (up to 300 recordings) for an artist
    from MusicBrainz, used by artist-singles batch matching."""
    artist_rec = None
    for q in artist_queries:
        if cancel is not None and cancel.is_set():
            return []
        cleaned = (q or "").strip()
        if not cleaned:
            continue
        artist_rec = _encyc._mb_find_artist(cleaned, cancel=cancel)
        if artist_rec and artist_rec.get("id"):
            break
    if not artist_rec or not artist_rec.get("id"):
        return []

    artist_id = artist_rec["id"]
    cn_artist = to_zh_cn(artist_rec.get("cn_name") or artist_rec.get("name") or "", opts.simplified)

    cached = _cache.get("mb_artist_recs", artist_id, ttl=_MB_CACHE_TTL)
    if isinstance(cached, list):
        raw_recs = cached
    else:
        raw_recs = []
        offset = 0
        complete = True
        while offset < 300:
            if cancel is not None and cancel.is_set():
                return []
            data = _encyc._mb_get(
                "recording",
                {
                    "artist": artist_id,
                    "inc": "releases+aliases+isrcs+artist-credits",
                    "limit": 100,
                    "offset": offset,
                },
                cancel=cancel,
            )
            if data is None:
                complete = False  # failed request: don't cache a partial catalog
                break
            chunk = data.get("recordings") or []
            raw_recs.extend(_slim_recording(rec) for rec in chunk)
            if len(chunk) < 100:
                break
            offset += 100
        if cancel is not None and cancel.is_set():
            return []
        if complete:
            _cache.set("mb_artist_recs", artist_id, raw_recs)

    tracks: list[dict] = []
    seen: set[str] = set()
    for rec in raw_recs:
        rec_id = str(rec.get("id") or "")
        if not rec_id or rec_id in seen:
            continue
        seen.add(rec_id)
        raw_name = (rec.get("title") or "").strip()
        zh_name = _encyc._pick_zh_name(rec.get("aliases") or [], raw_name)
        name = to_zh_cn(zh_name or raw_name, opts.simplified)
        releases = rec.get("releases") or []
        best_rel = None
        if releases:
            best_rel = max(
                releases,
                key=lambda r: (
                    1 if has_cjk(r.get("title") or "") else 0,
                    _PREFERRED_COUNTRIES.get((r.get("country") or "").upper(), 0),
                    1 if (r.get("status") or "").lower() == "official" else 0,
                ),
            )
        album_id = str((best_rel or {}).get("id") or "")
        album_name = to_zh_cn((best_rel or {}).get("title") or "", opts.simplified)
        raw_len = rec.get("length")
        duration = round(raw_len / 1000.0, 2) if isinstance(raw_len, (int, float)) and raw_len > 0 else None
        aliases = _collect_aliases(rec)
        if raw_name and raw_name != name and raw_name not in aliases:
            aliases.append(raw_name)
        tracks.append(Track(
            source="musicbrainz",
            id=rec_id,
            name=name,
            artist_name=cn_artist or _artist_credit_name(rec.get("artist-credit"), opts.simplified),
            album_id=album_id,
            album_name=album_name,
            album_artist_name=cn_artist,
            genre="",
            duration=duration,
            no=None,
            cd=1,
            aliases=aliases,
            isrcs=[str(x).upper() for x in (rec.get("isrcs") or []) if x],
            storefront=(best_rel or {}).get("country") or "",
        ))
    return tracks
