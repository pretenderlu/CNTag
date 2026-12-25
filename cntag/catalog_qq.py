"""QQ Music catalog client (musicu.fcg JSON-RPC), normalized to shared shapes.

song:  {source, id, name, artist_name, album_id, album_name,
        album_artist_name, genre, duration, no, cd, aliases, storefront}
album: {source, id, name, artist_name, track_count, genre, storefront,
        artwork_url, release_date}
"""
from __future__ import annotations

import json
import threading

from . import catalog_store as store
from .http import Cooldown, Refused, fetch_cached, http_session
from .models import Candidate, Track
from .textutil import duration_seconds, parse_int, to_zh_cn

QQ_MUSICU_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"
QQ_HEADERS = {
    "Referer": "https://y.qq.com/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
}
QQ_COMM = {"ct": "19", "cv": "1859", "uin": "0"}

_QQ_CACHE_TTL = 14 * 24 * 3600
_QQ_EMPTY_TTL = 3 * 24 * 3600
_COOLDOWN_SECONDS = 20.0
_cooldown = Cooldown(_COOLDOWN_SECONDS)


def _artwork_url(album_mid: str, raw_pic: str = "") -> str:
    if raw_pic:
        url = raw_pic.replace("http://", "https://")
        return url.replace("T002R180x180", "T002R500x500").replace("T002R300x300", "T002R500x500")
    if album_mid:
        return f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{album_mid}.jpg"
    return ""


def _singer_names(singers: list[dict] | None, simplified: bool) -> str:
    names = []
    for s in singers or []:
        nm = (s.get("name") or s.get("title") or "").strip()
        if nm:
            names.append(to_zh_cn(nm, simplified))
    return "/".join(names)


def _musicu_answer(payload) -> dict | None:
    req = (payload or {}).get("req") or {}
    code = req.get("code", 0)
    if code in (2001, 4000, -1):
        raise Refused(code)
    if code != 0:
        raise ValueError(f"QQ Music answered code {code}")
    data = req.get("data")
    return data if isinstance(data, dict) else None


def _musicu_call(module: str, method: str, param: dict, *,
                 cancel: threading.Event | None = None) -> dict | None:
    """Invoke QQ Music musicu.fcg (cached, cancellable, backs off when refused)."""
    payload = {"comm": QQ_COMM, "req": {"module": module, "method": method, "param": param}}
    return fetch_cached(
        lambda: http_session().post(QQ_MUSICU_URL, json=payload, headers=QQ_HEADERS, timeout=8),
        _musicu_answer, cancel=cancel, cooldown=_cooldown,
        cache_ns="qq_api", cache_key=f"{module}.{method}:{json.dumps(param, ensure_ascii=False, sort_keys=True)}",
        ttl=_QQ_CACHE_TTL, empty_ttl=_QQ_EMPTY_TTL,
    )


def _normalize_song(si: dict, opts, *, album_override: dict | None = None) -> dict:
    alb = si.get("album") or {}
    alb_mid = str((album_override or {}).get("id") or alb.get("mid") or "")
    alb_name_raw = (album_override or {}).get("name") or alb.get("name") or alb.get("title") or ""
    artist_name = _singer_names(si.get("singer"), opts.simplified)
    alb_artist = (album_override or {}).get("artist_name") or artist_name
    no = parse_int(si.get("index_album"))
    raw_cd = parse_int(si.get("index_cd"))
    cd = (raw_cd + 1) if raw_cd is not None else 1
    subtitle = (si.get("subtitle") or "").strip()
    aliases = [subtitle] if subtitle else []
    return Track(
        source="qq",
        id=str(si.get("mid") or si.get("id") or ""),
        name=to_zh_cn(si.get("name") or si.get("title") or "", opts.simplified),
        artist_name=artist_name,
        album_id=alb_mid,
        album_name=to_zh_cn(alb_name_raw, opts.simplified),
        album_artist_name=to_zh_cn(alb_artist, opts.simplified),
        genre="",
        duration=duration_seconds(si.get("interval")),
        no=no if (no and no > 0) else None,
        cd=cd if cd > 0 else 1,
        aliases=aliases,
        storefront="cn",
    )


def qq_search_songs(query: str, opts, cancel: threading.Event | None = None,
                    limit: int | None = None) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return []
    data = _musicu_call(
        "music.search.SearchCgiService",
        "DoSearchForQQMusicDesktop",
        {
            "query": q,
            "search_type": 0,
            "num_per_page": limit or opts.limit,
            "page_num": 1,
        },
        cancel=cancel,
    )
    if not data:
        return []
    songs_raw = ((data.get("body") or {}).get("song") or {}).get("list") or []
    return [_normalize_song(s, opts) for s in songs_raw if isinstance(s, dict)]


def qq_search_albums(query: str, opts, cancel: threading.Event | None = None,
                     limit: int | None = None) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return []
    data = _musicu_call(
        "music.search.SearchCgiService",
        "DoSearchForQQMusicDesktop",
        {
            "query": q,
            "search_type": 2,
            "num_per_page": limit or opts.limit,
            "page_num": 1,
        },
        cancel=cancel,
    )
    if not data:
        return []
    raw_list = ((data.get("body") or {}).get("album") or {}).get("list") or []
    out: list[dict] = []
    for a in raw_list:
        mid = str(a.get("albumMID") or a.get("albumMid") or "")
        if not mid:
            continue
        out.append({
            "source": "qq",
            "id": mid,
            "name": to_zh_cn(a.get("albumName") or "", opts.simplified),
            "artist_name": to_zh_cn(a.get("singerName") or "", opts.simplified),
            "track_count": parse_int(a.get("song_count")) or 0,
            "genre": "",
            "storefront": "cn",
            "artwork_url": _artwork_url(mid, a.get("albumPic") or ""),
            "release_date": (a.get("publicTime") or "")[:10],
        })
    return out


def qq_album_detail(album_mid: str, opts,
                    cancel: threading.Event | None = None,
                    album_hint: dict | None = None) -> tuple[dict, list[dict]]:
    mid = (album_mid or "").strip()
    if not mid:
        return {}, []
    data = _musicu_call(
        "music.musichallAlbum.AlbumSongList",
        "GetAlbumSongList",
        {"albumMid": mid, "begin": 0, "num": 100, "order": 2},
        cancel=cancel,
    )
    if not data:
        return {}, []
    song_list = data.get("songList") or []
    if not song_list:
        return {}, []

    first_si = (song_list[0] or {}).get("songInfo") or {}
    first_alb = first_si.get("album") or {}
    alb_name = (album_hint or {}).get("name") or to_zh_cn(
        first_alb.get("name") or first_alb.get("title") or "", opts.simplified
    )
    alb_artist = (album_hint or {}).get("artist_name") or _singer_names(first_si.get("singer"), opts.simplified)
    release_date = (album_hint or {}).get("release_date") or (first_alb.get("time_public") or "")[:10]
    artwork = (album_hint or {}).get("artwork_url") or _artwork_url(mid)

    album = {
        "source": "qq",
        "id": mid,
        "name": alb_name,
        "artist_name": alb_artist,
        "track_count": len(song_list),
        "genre": "",
        "storefront": "cn",
        "artwork_url": artwork,
        "release_date": release_date,
    }
    tracks: list[dict] = []
    for idx, item in enumerate(song_list, start=1):
        si = (item or {}).get("songInfo") or {}
        if not si:
            continue
        trk = _normalize_song(si, opts, album_override=album)
        if not trk.get("no"):
            trk["no"] = idx
        tracks.append(trk)
    if not tracks:
        return {}, []
    album["track_count"] = len(tracks)
    return album, tracks


# Resolving, candidates and artist catalogs work as for every Chinese store;
# see catalog_store. The search and detail functions are handed over on each
# call, so patching them by name in this module still takes effect.

def qq_resolve_album(
    raw_album: str,
    raw_artist: str,
    target_count: int,
    opts,
    *,
    cn_album: str = "",
    cn_artist: str = "",
    cancel: threading.Event | None = None,
) -> tuple[str, float, str] | None:
    """Find the best QQ Music album_mid for an album query.
    Returns `(album_id, score, expected_artist)` or None."""
    return store.resolve_album(qq_search_albums, raw_album, raw_artist, target_count, opts,
                               cn_album=cn_album, cn_artist=cn_artist, cancel=cancel, max_score=0.96)


def qq_search_candidates(album: str, artist: str, local_count: int, opts,
                         cancel: threading.Event | None = None, limit: int = 5) -> list[Candidate]:
    return store.search_candidates(qq_search_albums, qq_album_detail, "qq", "qq-search",
                                   album, artist, local_count, opts, cancel=cancel, limit=limit)


def qq_artist_catalog_tracks(artist_queries: list[str], opts,
                             cancel: threading.Event | None = None) -> list[dict]:
    """Top tracks for an artist from QQ Music (cached) for singles batch matching."""
    return store.artist_tracks(qq_search_songs, artist_queries, opts, cancel=cancel)
