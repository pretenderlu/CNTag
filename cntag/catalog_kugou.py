"""Kugou Music catalog client (mobilecdn v3 API), normalized to shared shapes.

song:  {source, id, name, artist_name, album_id, album_name,
        album_artist_name, genre, duration, no, cd, aliases, storefront}
album: {source, id, name, artist_name, track_count, genre, storefront,
        artwork_url, release_date}
"""
from __future__ import annotations

import json
import threading

import requests

from . import __version__
from . import cache as _cache
from .http import Cooldown, cancellable_sleep, http_session, note_failure
from .models import Candidate, Track
from .romanization import lookup_artist_alias
from .textutil import artists_match, has_cjk, name_match_score, parse_int, to_zh_cn

KUGOU_SEARCH_ALBUM_URL = "http://mobilecdn.kugou.com/api/v3/search/album"
KUGOU_SEARCH_SONG_URL = "http://mobilecdn.kugou.com/api/v3/search/song"
KUGOU_ALBUM_INFO_URL = "http://mobilecdn.kugou.com/api/v3/album/info"
KUGOU_ALBUM_SONG_URL = "http://mobilecdn.kugou.com/api/v3/album/song"

_KUGOU_CACHE_TTL = 14 * 24 * 3600
_KUGOU_EMPTY_TTL = 3 * 24 * 3600
_COOLDOWN_SECONDS = 20.0
_cooldown = Cooldown(_COOLDOWN_SECONDS)


def _headers() -> dict:
    return {"User-Agent": f"CNTag/{__version__}"}


def _reset_cooldown() -> None:
    _cooldown.reset()


def _artwork_url(imgurl: str) -> str:
    if not imgurl:
        return ""
    return imgurl.replace("{size}", "400").replace("http://", "https://")


def _split_filename(filename: str, fallback_artist: str = "") -> tuple[str, str]:
    """Kugou album track `filename` is typically 'Artist - Song Title'."""
    raw = (filename or "").strip()
    if " - " in raw:
        left, right = raw.split(" - ", 1)
        return left.strip() or fallback_artist, right.strip()
    return fallback_artist, raw


def _kugou_get(url: str, params: dict, *, cancel: threading.Event | None = None) -> dict | None:
    if cancel is not None and cancel.is_set():
        return None
    endpoint = url.rsplit("/v3/", 1)[-1]
    ck = f"{endpoint}:{json.dumps(params, ensure_ascii=False, sort_keys=True)}"
    hit, cached = _cache.lookup("kugou_api", ck, _KUGOU_CACHE_TTL, _KUGOU_EMPTY_TTL)
    if hit and isinstance(cached, dict):
        return cached or None

    if _cooldown.active():
        note_failure()
        return None

    for attempt in range(2):
        if cancel is not None and cancel.is_set():
            return None
        try:
            r = http_session().get(url, params=params, headers=_headers(), timeout=8)
            status = getattr(r, "status_code", 200)
            if status in (403, 429):
                _cooldown.trip()
                return None
            if status >= 500:
                if attempt == 0 and not cancellable_sleep(0.8, cancel):
                    continue
                break
            r.raise_for_status()
            payload = r.json() or {}
            if payload.get("status") == 0 and payload.get("errcode"):
                note_failure()
                return None
            data = payload.get("data")
            if isinstance(data, dict):
                _cache.set("kugou_api", ck, data)
                return data
            _cache.set("kugou_api", ck, {})
            return None
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 0 and not cancellable_sleep(0.6, cancel):
                continue
            break
        except Exception:
            break
    note_failure()  # the catalog couldn't be asked; nothing was learned about the album
    return None


def kugou_search_albums(query: str, opts, cancel: threading.Event | None = None,
                        limit: int | None = None) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return []
    data = _kugou_get(
        KUGOU_SEARCH_ALBUM_URL,
        {"format": "json", "keyword": q, "page": 1, "pagesize": limit or opts.limit},
        cancel=cancel,
    )
    if not data:
        return []
    out: list[dict] = []
    for a in data.get("info") or []:
        aid = str(a.get("albumid") or "")
        if not aid:
            continue
        out.append({
            "source": "kugou",
            "id": aid,
            "name": to_zh_cn(a.get("albumname") or "", opts.simplified),
            "artist_name": to_zh_cn(a.get("singername") or "", opts.simplified),
            "track_count": parse_int(a.get("songcount")) or 0,
            "genre": "",
            "storefront": "cn",
            "artwork_url": _artwork_url(a.get("imgurl") or ""),
            "release_date": (a.get("publishtime") or "")[:10],
        })
    return out


def kugou_search_songs(query: str, opts, cancel: threading.Event | None = None,
                       limit: int | None = None) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return []
    data = _kugou_get(
        KUGOU_SEARCH_SONG_URL,
        {"format": "json", "keyword": q, "page": 1, "pagesize": limit or opts.limit},
        cancel=cancel,
    )
    if not data:
        return []
    out: list[dict] = []
    for s in data.get("info") or []:
        songname = (s.get("songname") or "").strip()
        singer = (s.get("singername") or "").strip()
        if not songname and s.get("filename"):
            singer, songname = _split_filename(s["filename"], singer)
        raw_dur = s.get("duration")
        duration = float(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None
        out.append(Track(
            source="kugou",
            id=str(s.get("audio_id") or s.get("hash") or ""),
            name=to_zh_cn(songname, opts.simplified),
            artist_name=to_zh_cn(singer, opts.simplified),
            album_id=str(s.get("album_id") or ""),
            album_name=to_zh_cn(s.get("album_name") or "", opts.simplified),
            album_artist_name=to_zh_cn(singer, opts.simplified),
            genre="",
            duration=duration,
            no=None,
            cd=1,
            aliases=[],
            storefront="cn",
        ))
    return out


def kugou_album_detail(album_id: str, opts,
                       cancel: threading.Event | None = None,
                       album_hint: dict | None = None) -> tuple[dict, list[dict]]:
    aid = str(album_id or "").strip()
    if not aid:
        return {}, []
    info = album_hint
    if not info or not info.get("name"):
        raw_info = _kugou_get(KUGOU_ALBUM_INFO_URL, {"albumid": aid}, cancel=cancel) or {}
        if raw_info:
            info = {
                "source": "kugou",
                "id": aid,
                "name": to_zh_cn(raw_info.get("albumname") or "", opts.simplified),
                "artist_name": to_zh_cn(raw_info.get("singername") or "", opts.simplified),
                "track_count": parse_int(raw_info.get("songcount")) or 0,
                "genre": "",
                "storefront": "cn",
                "artwork_url": _artwork_url(raw_info.get("imgurl") or ""),
                "release_date": (raw_info.get("publishtime") or "")[:10],
            }

    song_data = _kugou_get(
        KUGOU_ALBUM_SONG_URL,
        {"albumid": aid, "page": 1, "pagesize": 100},
        cancel=cancel,
    )
    if not song_data:
        return {}, []
    items = song_data.get("info") or []
    if not items:
        return {}, []

    alb_artist = (info or {}).get("artist_name") or ""
    alb_name = (info or {}).get("name") or ""
    tracks: list[dict] = []
    for idx, s in enumerate(items, start=1):
        artist_part, title_part = _split_filename(s.get("filename") or "", alb_artist)
        artist_cn = to_zh_cn(artist_part or alb_artist, opts.simplified)
        if not alb_artist and artist_cn:
            alb_artist = artist_cn
        raw_dur = s.get("duration")
        duration = float(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None
        remark = (s.get("remark") or "").strip()
        tracks.append(Track(
            source="kugou",
            id=str(s.get("audio_id") or s.get("hash") or f"{aid}-{idx}"),
            name=to_zh_cn(title_part, opts.simplified),
            artist_name=artist_cn,
            album_id=aid,
            album_name=alb_name,
            album_artist_name=alb_artist,
            genre="",
            duration=duration,
            no=idx,
            cd=1,
            aliases=[remark] if remark else [],
            storefront="cn",
        ))

    album = {
        "source": "kugou",
        "id": aid,
        "name": alb_name,
        "artist_name": alb_artist,
        "track_count": len(tracks),
        "genre": "",
        "storefront": "cn",
        "artwork_url": (info or {}).get("artwork_url", ""),
        "release_date": (info or {}).get("release_date", ""),
    }
    return album, tracks


def _score_kugou_album(rank: int, alb: dict, query_album: str, query_artist: str, target_count: int) -> float:
    ns = name_match_score(query_album, alb.get("name", "")) if query_album else 0.5
    am = artists_match(query_artist, alb.get("artist_name", "")) if query_artist else None
    artist_score = {True: 1.0, None: 0.5}.get(am, 0.0)
    tc = alb.get("track_count") or 0
    if target_count > 0 and tc > 0:
        diff = abs(tc - target_count)
        tc_score = 1.0 if diff == 0 else (0.9 if diff <= 1 else (0.75 if diff <= 3 else 0.45))
    else:
        tc_score = 0.6
    rank_score = max(0.0, 1.0 - rank * 0.08)
    return ns * 0.42 + artist_score * 0.28 + tc_score * 0.18 + rank_score * 0.12


def kugou_resolve_album(
    raw_album: str,
    raw_artist: str,
    target_count: int,
    opts,
    *,
    cn_album: str = "",
    cn_artist: str = "",
    cancel: threading.Event | None = None,
) -> tuple[str, float, str] | None:
    alb_q = (cn_album or raw_album or "").strip()
    art_q = (cn_artist or raw_artist or "").strip()
    if art_q and not has_cjk(art_q):
        art_q = lookup_artist_alias(art_q, opts.simplified) or art_q
    if not alb_q and not art_q:
        return None
    query = f"{art_q} {alb_q}".strip()
    albums = kugou_search_albums(query, opts, cancel=cancel, limit=10)
    if not albums:
        return None
    cjk = [a for a in albums if has_cjk(a.get("name", "")) or has_cjk(a.get("artist_name", ""))]
    pool = cjk or albums
    eligible = [a for a in pool if not art_q or artists_match(art_q, a.get("artist_name", "")) is not False] or pool
    best = max(eligible, key=lambda a: _score_kugou_album(albums.index(a), a, alb_q, art_q, target_count))
    score = _score_kugou_album(albums.index(best), best, alb_q, art_q, target_count)
    if score < 0.50:
        return None
    return best["id"], round(min(0.95, score), 2), art_q or best.get("artist_name", "")


def kugou_search_candidates(
    album: str,
    artist: str,
    local_count: int,
    opts,
    cancel: threading.Event | None = None,
    limit: int = 5,
) -> list[Candidate]:
    album = (album or "").strip()
    artist = (artist or "").strip()
    if not album and not artist:
        return []
    cn_artist = lookup_artist_alias(artist, opts.simplified) or artist
    query = f"{cn_artist} {album}".strip()
    raw_albums = kugou_search_albums(query, opts, cancel=cancel, limit=8)
    scored = sorted(
        (
            (_score_kugou_album(i, a, album, cn_artist, local_count), i, a)
            for i, a in enumerate(raw_albums)
        ),
        key=lambda x: (-x[0], x[1]),
    )
    out: list[Candidate] = []
    for sc, _i, alb_hint in scored[:limit]:
        if cancel is not None and cancel.is_set():
            break
        alb, tracks = kugou_album_detail(alb_hint["id"], opts, cancel=cancel, album_hint=alb_hint)
        if not alb or not tracks:
            continue
        out.append(Candidate(
            source="kugou",
            album_id=alb["id"],
            name=alb["name"],
            artist=alb["artist_name"],
            track_count=len(tracks),
            tracks=sorted(tracks, key=lambda t: (t.get("cd") or 1, t.get("no") or 0)),
            via="kugou-search",
            score=round(sc, 3),
            artwork_url=alb.get("artwork_url", ""),
            release_date=alb.get("release_date", ""),
            storefront="cn",
        ))
    return out


def kugou_artist_catalog_tracks(
    artist_queries: list[str],
    opts,
    cancel: threading.Event | None = None,
) -> list[dict]:
    """Fetch top tracks for an artist from Kugou (cached) for singles batch matching."""
    tracks: list[dict] = []
    seen: set[str] = set()
    for q in artist_queries:
        cleaned = (q or "").strip()
        if not cleaned or (cancel is not None and cancel.is_set()):
            continue
        for trk in kugou_search_songs(cleaned, opts, cancel=cancel, limit=50):
            if artists_match(cleaned, trk.get("artist_name", "")) is False:
                continue
            tid = trk.get("id") or ""
            if tid and tid in seen:
                continue
            if tid:
                seen.add(tid)
            tracks.append(trk)
        if len(tracks) >= 20:
            break
    return tracks
