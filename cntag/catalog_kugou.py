"""Kugou Music catalog client (mobilecdn v3 API), normalized to shared shapes.

song:  {source, id, name, artist_name, album_id, album_name,
        album_artist_name, genre, duration, no, cd, aliases, storefront}
album: {source, id, name, artist_name, track_count, genre, storefront,
        artwork_url, release_date}
"""
from __future__ import annotations

import json
import threading

from . import __version__
from . import catalog_store as store
from .http import Cooldown, fetch_cached, http_session
from .models import Candidate, Track
from .textutil import duration_seconds, parse_int, to_zh_cn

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


def _kugou_answer(payload) -> dict | None:
    payload = payload or {}
    if payload.get("status") == 0 and payload.get("errcode"):
        raise ValueError(f"Kugou answered errcode {payload['errcode']}")
    data = payload.get("data")
    return data if isinstance(data, dict) else None


def _kugou_get(url: str, params: dict, *, cancel: threading.Event | None = None) -> dict | None:
    endpoint = url.rsplit("/v3/", 1)[-1]
    return fetch_cached(
        lambda: http_session().get(url, params=params, headers=_headers(), timeout=8),
        _kugou_answer, cancel=cancel, cooldown=_cooldown,
        cache_ns="kugou_api", cache_key=f"{endpoint}:{json.dumps(params, ensure_ascii=False, sort_keys=True)}",
        ttl=_KUGOU_CACHE_TTL, empty_ttl=_KUGOU_EMPTY_TTL,
    )


def _album(a: dict, aid: str, opts) -> dict:
    """An album as Kugou describes it in search results and album info."""
    return {
        "source": "kugou",
        "id": aid,
        "name": to_zh_cn(a.get("albumname") or "", opts.simplified),
        "artist_name": to_zh_cn(a.get("singername") or "", opts.simplified),
        "track_count": parse_int(a.get("songcount")) or 0,
        "genre": "",
        "storefront": "cn",
        "artwork_url": _artwork_url(a.get("imgurl") or ""),
        "release_date": (a.get("publishtime") or "")[:10],
    }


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
        out.append(_album(a, aid, opts))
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
        out.append(Track(
            source="kugou",
            id=str(s.get("audio_id") or s.get("hash") or ""),
            name=to_zh_cn(songname, opts.simplified),
            artist_name=to_zh_cn(singer, opts.simplified),
            album_id=str(s.get("album_id") or ""),
            album_name=to_zh_cn(s.get("album_name") or "", opts.simplified),
            album_artist_name=to_zh_cn(singer, opts.simplified),
            genre="",
            duration=duration_seconds(s.get("duration")),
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
            info = _album(raw_info, aid, opts)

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
            duration=duration_seconds(s.get("duration")),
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


# Resolving, candidates and artist catalogs work as for every Chinese store;
# see catalog_store. The search and detail functions are handed over on each
# call, so patching them by name in this module still takes effect.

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
    """Find the best Kugou album id for an album query.
    Returns `(album_id, score, expected_artist)` or None."""
    return store.resolve_album(kugou_search_albums, raw_album, raw_artist, target_count, opts,
                               cn_album=cn_album, cn_artist=cn_artist, cancel=cancel, max_score=0.95)


def kugou_search_candidates(album: str, artist: str, local_count: int, opts,
                            cancel: threading.Event | None = None, limit: int = 5) -> list[Candidate]:
    return store.search_candidates(kugou_search_albums, kugou_album_detail, "kugou", "kugou-search",
                                   album, artist, local_count, opts, cancel=cancel, limit=limit)


def kugou_artist_catalog_tracks(artist_queries: list[str], opts,
                                cancel: threading.Event | None = None) -> list[dict]:
    """Top tracks for an artist from Kugou (cached) for singles batch matching."""
    return store.artist_tracks(kugou_search_songs, artist_queries, opts, cancel=cancel)
