"""Discogs official REST API catalog client, normalized to shared shapes.

Especially strong for physical HK/TW/CN CD and vinyl editions (barcodes,
exact tracklists, and track durations). Works anonymously (respecting rate
limits) and optionally honors the CNTAG_DISCOGS_TOKEN env var for higher quota.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

import requests

from . import __version__
from . import cache as _cache
from .http import Cooldown, cancellable_sleep, http_session, note_failure
from .matching import duration_match_ratio
from .models import Candidate, Track
from .romanization import lookup_artist_alias
from .textutil import artists_match, has_cjk, name_match_score, to_zh_cn

DISCOGS_API_BASE = "https://api.discogs.com"
_DISCOGS_CACHE_TTL = 30 * 24 * 3600
_DISCOGS_EMPTY_TTL = 3 * 24 * 3600
_DISCOGS_MIN_INTERVAL = 1.05  # polite rate-limiting for anonymous quota (25 req/min)
_COOLDOWN_SECONDS = 30.0

_throttle_lock = threading.Lock()
_last_request = 0.0
_cooldown = Cooldown(_COOLDOWN_SECONDS)

_DISCOGS_DISAMBIG_RE = re.compile(r"\s*\(\d+\)\s*$")
_POS_DISC_TRACK_RE = re.compile(r"^(?:cd|disc|d)?\s*(\d+)\s*[-.]\s*(\d+)$", re.IGNORECASE)
_POS_TRACK_RE = re.compile(r"^[A-Z]?\s*(\d+)$", re.IGNORECASE)
_PREFERRED_COUNTRIES = {"Taiwan": 4, "Hong Kong": 4, "China": 4, "Singapore": 3, "Malaysia": 2, "Japan": 1}


def _headers() -> dict:
    headers = {
        "User-Agent": f"CNTag/{__version__} +https://github.com/pretenderlu/CNTag",
        "Accept": "application/json",
    }
    token = os.environ.get("CNTAG_DISCOGS_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Discogs token={token}"
    return headers


def _reset_state() -> None:
    global _last_request
    with _throttle_lock:
        _last_request = 0.0
    _cooldown.reset()


def _throttle(cancel: threading.Event | None = None) -> bool:
    """Wait for this request's turn. Returns True if canceled."""
    global _last_request
    with _throttle_lock:
        wait = _DISCOGS_MIN_INTERVAL - (time.time() - _last_request)
        if wait > 0 and cancellable_sleep(wait, cancel):
            return True
        if cancel is not None and cancel.is_set():
            return True
        _last_request = time.time()
    return False


def _discogs_get(path: str, params: dict | None = None, *,
                 cancel: threading.Event | None = None) -> dict | None:
    if cancel is not None and cancel.is_set():
        return None
    p = dict(params or {})
    ck = f"{path}:{json.dumps(p, ensure_ascii=False, sort_keys=True)}"
    hit, cached = _cache.lookup("discogs_api", ck, _DISCOGS_CACHE_TTL, _DISCOGS_EMPTY_TTL)
    if hit and isinstance(cached, dict):
        return cached or None

    if _cooldown.active():
        note_failure()
        return None
    if _throttle(cancel):
        return None
    if _cooldown.active():   # another lookup was refused while this one waited its turn
        note_failure()
        return None

    for attempt in range(2):
        if cancel is not None and cancel.is_set():
            return None
        try:
            r = http_session().get(f"{DISCOGS_API_BASE}/{path}", params=p, headers=_headers(), timeout=10)
            status = getattr(r, "status_code", 200)
            if status in (401, 403, 429):
                _cooldown.trip()
                return None
            if status == 404:
                _cache.set("discogs_api", ck, {})
                return None
            if status >= 500:
                if attempt == 0 and not cancellable_sleep(1.0, cancel):
                    continue
                break
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict):
                _cache.set("discogs_api", ck, data)
                return data
            break   # not an answer we can read: the lookup failed, nothing was learned
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 0 and not cancellable_sleep(0.8, cancel):
                continue
            break
        except Exception:
            break
    note_failure()  # the catalog couldn't be asked; nothing was learned about the album
    return None


def _clean_artist_name(name: str) -> str:
    return _DISCOGS_DISAMBIG_RE.sub("", (name or "").strip()).strip("* ")


def _format_discogs_artists(artists: list[dict] | None, simplified: bool) -> str:
    """Prefer Chinese `anv` (Artist Name Variation) when present on a Discogs release;
    deduplicate bilingual credits like [('Jay Chou', '周杰伦'), ('Jay Chou', 'Jay')]."""
    if not artists:
        return ""
    cjk_names: list[str] = []
    all_names: list[str] = []
    seen_cjk: set[str] = set()
    seen_all: set[str] = set()
    for a in artists:
        anv = _clean_artist_name(a.get("anv") or "")
        name = _clean_artist_name(a.get("name") or "")
        chosen = anv if has_cjk(anv) else (name if has_cjk(name) else (anv or name))
        if not chosen:
            continue
        if not has_cjk(chosen):
            alias = lookup_artist_alias(chosen, simplified=simplified)
            if alias:
                chosen = alias
        disp = to_zh_cn(chosen, simplified)
        if has_cjk(disp):
            if disp not in seen_cjk:
                seen_cjk.add(disp)
                cjk_names.append(disp)
        if disp.casefold() not in seen_all:
            seen_all.add(disp.casefold())
            all_names.append(disp)
    return "/".join(cjk_names or all_names)


def _parse_duration(value: str) -> float | None:
    text = (value or "").strip()
    if not text or ":" not in text:
        return None
    parts = text.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        total = nums[0] * 60 + nums[1]
    elif len(nums) == 3:
        total = nums[0] * 3600 + nums[1] * 60 + nums[2]
    else:
        return None
    return float(total) if total > 0 else None


def _parse_position(pos: str, fallback_cd: int, fallback_no: int) -> tuple[int, int]:
    text = (pos or "").strip()
    if not text:
        return fallback_cd, fallback_no
    m = _POS_DISC_TRACK_RE.match(text)
    if m:
        return int(m.group(1)), int(m.group(2))
    m2 = _POS_TRACK_RE.match(text)
    if m2:
        return fallback_cd, int(m2.group(1))
    return fallback_cd, fallback_no


def _normalize_release(rel: dict, opts, artwork_hint: str = "") -> tuple[dict, list[dict]]:
    rid = str(rel.get("id") or "")
    if not rid:
        return {}, []
    album_title = to_zh_cn((rel.get("title") or "").strip(), opts.simplified)
    album_artist = _format_discogs_artists(rel.get("artists"), opts.simplified)
    release_date = str(rel.get("released") or rel.get("year") or "")[:10]
    country = (rel.get("country") or "").strip()
    images = rel.get("images") or []
    artwork = ""
    if images:
        primary = next((im for im in images if im.get("type") == "primary"), images[0])
        artwork = primary.get("uri") or primary.get("uri150") or ""
    if not artwork:
        artwork = artwork_hint

    tracks: list[dict] = []
    cur_cd = 1
    cur_no = 0
    for item in rel.get("tracklist") or []:
        t_type = (item.get("type_") or "track").lower()
        if t_type == "heading":
            m = re.search(r"(\d+)", item.get("title") or "")
            if m and any(k in (item.get("title") or "").lower() for k in ("cd", "disc", "碟")):
                cur_cd = int(m.group(1))
                cur_no = 0
            continue
        if t_type != "track":
            continue
        title = to_zh_cn((item.get("title") or "").strip(), opts.simplified)
        if not title:
            continue
        cur_no += 1
        cd, no = _parse_position(item.get("position") or "", cur_cd, cur_no)
        t_artist = _format_discogs_artists(item.get("artists"), opts.simplified) or album_artist
        tracks.append(Track(
            source="discogs",
            id=f"discogs-{rid}-{cd}-{no}",
            name=title,
            artist_name=t_artist,
            album_id=rid,
            album_name=album_title,
            album_artist_name=album_artist,
            genre="",
            duration=_parse_duration(item.get("duration") or ""),
            no=no,
            cd=cd,
            aliases=[],
            storefront=country,
        ))

    if not tracks:
        return {}, []
    album = {
        "source": "discogs",
        "id": rid,
        "name": album_title,
        "artist_name": album_artist,
        "track_count": len(tracks),
        "genre": "",
        "storefront": country,
        "artwork_url": artwork,
        "release_date": release_date,
    }
    return album, tracks


def discogs_album_detail(release_id: str, opts,
                         cancel: threading.Event | None = None,
                         artwork_hint: str = "") -> tuple[dict, list[dict]]:
    rid = str(release_id or "").strip()
    if not rid:
        return {}, []
    data = _discogs_get(f"releases/{rid}", cancel=cancel)
    if not data:
        return {}, []
    return _normalize_release(data, opts, artwork_hint=artwork_hint)


def discogs_search_releases(query: str, opts, cancel: threading.Event | None = None,
                            limit: int = 8, barcode: str = "") -> list[dict]:
    params: dict = {"type": "release", "per_page": limit}
    if barcode:
        params["barcode"] = barcode
    elif (query or "").strip():
        params["q"] = query.strip()
    else:
        return []
    data = _discogs_get("database/search", params, cancel=cancel)
    if not data:
        return []
    return list(data.get("results") or [])


def _rank_search_results(results: list[dict], album_q: str, artist_q: str) -> list[tuple[float, dict]]:
    scored = []
    for idx, r in enumerate(results):
        full_title = r.get("title") or ""
        parts = full_title.split(" - ", 1)
        r_artist = parts[0] if len(parts) == 2 else ""
        r_album = parts[1] if len(parts) == 2 else full_title
        cjk_bonus = 0.25 if has_cjk(full_title) else 0.0
        ns = name_match_score(album_q, r_album) if album_q else 0.5
        am = artists_match(artist_q, r_artist) if artist_q else None
        if am is False:
            continue
        art_bonus = 0.25 if am is True else 0.1
        country_bonus = _PREFERRED_COUNTRIES.get(r.get("country") or "", 0) * 0.04
        rank_bonus = max(0.0, 1.0 - idx * 0.08) * 0.12
        score = ns * 0.45 + cjk_bonus + art_bonus + country_bonus + rank_bonus
        scored.append((score, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored


def discogs_resolve_by_barcode(
    tagged: list[tuple[Path, dict]],
    opts,
    cancel: threading.Event | None = None,
) -> tuple[dict, list[dict], str] | None:
    """Resolve an album directly in Discogs using an embedded barcode."""
    barcode = ""
    for _p, tags in tagged:
        bc = ((tags.get("_ids") or {}).get("barcode") or "").strip()
        if bc:
            barcode = bc
            break
    if not barcode:
        return None
    results = discogs_search_releases("", opts, cancel=cancel, limit=5, barcode=barcode)
    if not results:
        return None
    best_pair = None
    best_score = -1.0
    for r in results[:3]:
        if cancel is not None and cancel.is_set():
            break
        rid = str(r.get("id") or "")
        if not rid:
            continue
        alb, trks = discogs_album_detail(rid, opts, cancel=cancel, artwork_hint=r.get("cover_image") or "")
        if not alb or not trks:
            continue
        cjk_ratio = sum(1 for t in trks if has_cjk(t.get("name", ""))) / len(trks)
        dur_ratio = duration_match_ratio(tagged, trks) or 0.0
        sc = cjk_ratio * 2.0 + dur_ratio * 0.5
        if sc > best_score:
            best_score = sc
            best_pair = (alb, trks)
    if best_pair:
        return best_pair[0], best_pair[1], "discogs-barcode"
    return None


def discogs_resolve_album(
    raw_album: str,
    raw_artist: str,
    target_count: int,
    opts,
    *,
    tagged: list[tuple[Path, dict]] | None = None,
    cn_album: str = "",
    cn_artist: str = "",
    cancel: threading.Event | None = None,
) -> tuple[dict, list[dict], float, str] | None:
    alb_q = (cn_album or raw_album or "").strip()
    art_q = (cn_artist or raw_artist or "").strip()
    if art_q and not has_cjk(art_q):
        art_q = lookup_artist_alias(art_q, opts.simplified) or art_q
    if not alb_q and not art_q:
        return None
    query = f"{art_q} {alb_q}".strip()
    results = discogs_search_releases(query, opts, cancel=cancel, limit=8)
    if not results:
        return None
    ranked = _rank_search_results(results, alb_q, art_q)
    if not ranked:
        return None

    best_out = None
    best_total = -1.0
    for base_sc, r in ranked[:3]:
        if cancel is not None and cancel.is_set():
            break
        rid = str(r.get("id") or "")
        if not rid:
            continue
        alb, trks = discogs_album_detail(rid, opts, cancel=cancel, artwork_hint=r.get("cover_image") or "")
        if not alb or not trks:
            continue
        cjk_ratio = sum(1 for t in trks if has_cjk(t.get("name", ""))) / len(trks)
        if cjk_ratio == 0 and not has_cjk(alb.get("name", "")):
            continue
        diff = abs(len(trks) - target_count) if target_count > 0 else 0
        tc_score = 1.0 if diff == 0 else (0.85 if diff <= 1 else (0.65 if diff <= 3 else 0.35))
        dur_ratio = duration_match_ratio(tagged, trks) if tagged else None
        total = base_sc * 0.45 + cjk_ratio * 0.30 + tc_score * 0.15 + (dur_ratio or 0.0) * 0.15
        if total > best_total:
            best_total = total
            best_out = (alb, trks, round(min(0.95, max(0.55, total)), 2), art_q or alb.get("artist_name", ""))
    return best_out


def discogs_search_candidates(
    album: str,
    artist: str,
    local_count: int,
    opts,
    cancel: threading.Event | None = None,
    limit: int = 4,
) -> list[Candidate]:
    album = (album or "").strip()
    artist = (artist or "").strip()
    if not album and not artist:
        return []
    cn_artist = lookup_artist_alias(artist, opts.simplified) or artist
    results = discogs_search_releases(f"{cn_artist} {album}".strip(), opts, cancel=cancel, limit=8)
    ranked = _rank_search_results(results, album, cn_artist)
    out: list[Candidate] = []
    for sc, r in ranked[:limit]:
        if cancel is not None and cancel.is_set():
            break
        rid = str(r.get("id") or "")
        if not rid:
            continue
        alb, trks = discogs_album_detail(rid, opts, cancel=cancel, artwork_hint=r.get("cover_image") or "")
        if not alb or not trks:
            continue
        out.append(Candidate(
            source="discogs",
            album_id=alb["id"],
            name=alb["name"],
            artist=alb["artist_name"],
            track_count=len(trks),
            tracks=sorted(trks, key=lambda t: (t.get("cd") or 1, t.get("no") or 0)),
            via="discogs-release",
            score=round(sc, 3),
            artwork_url=alb.get("artwork_url", ""),
            release_date=alb.get("release_date", ""),
            storefront=alb.get("storefront", ""),
        ))
    return out
