"""QQ Music catalog client (musicu.fcg JSON-RPC), normalized to shared shapes.

song:  {source, id, name, artist_name, album_id, album_name,
        album_artist_name, genre, duration, no, cd, aliases, storefront}
album: {source, id, name, artist_name, track_count, genre, storefront,
        artwork_url, release_date}
"""
from __future__ import annotations

import json
import threading

import requests

from . import cache as _cache
from .http import Cooldown, cancellable_sleep, http_session, note_failure
from .models import Candidate, Track
from .romanization import lookup_artist_alias
from .textutil import artists_match, has_cjk, name_match_score, parse_int, to_zh_cn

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


def _reset_cooldown() -> None:
    _cooldown.reset()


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


def _musicu_call(module: str, method: str, param: dict, *,
                 cancel: threading.Event | None = None) -> dict | None:
    """Invoke QQ Music musicu.fcg with caching, cancellation, and circuit breaker."""
    if cancel is not None and cancel.is_set():
        return None
    ck = f"{module}.{method}:{json.dumps(param, ensure_ascii=False, sort_keys=True)}"
    hit, cached = _cache.lookup("qq_api", ck, _QQ_CACHE_TTL, _QQ_EMPTY_TTL)
    if hit and isinstance(cached, dict):
        return cached or None

    if _cooldown.active():
        note_failure()
        return None

    payload = {"comm": QQ_COMM, "req": {"module": module, "method": method, "param": param}}
    for attempt in range(2):
        if cancel is not None and cancel.is_set():
            return None
        try:
            r = http_session().post(QQ_MUSICU_URL, json=payload, headers=QQ_HEADERS, timeout=8)
            status = getattr(r, "status_code", 200)
            if status in (403, 429):
                _cooldown.trip()
                return None
            if status >= 500:
                if attempt == 0 and not cancellable_sleep(0.8, cancel):
                    continue
                break
            r.raise_for_status()
            req = (r.json() or {}).get("req") or {}
            if req.get("code", 0) != 0:
                if req.get("code") in (2001, 4000, -1):
                    _cooldown.trip()
                else:
                    note_failure()
                return None
            data = req.get("data")
            if isinstance(data, dict):
                _cache.set("qq_api", ck, data)
                return data
            _cache.set("qq_api", ck, {})
            return None
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 0 and not cancellable_sleep(0.6, cancel):
                continue
            break
        except Exception:
            break
    note_failure()  # the catalog couldn't be asked; nothing was learned about the album
    return None


def _normalize_song(si: dict, opts, *, album_override: dict | None = None) -> dict:
    alb = si.get("album") or {}
    alb_mid = str((album_override or {}).get("id") or alb.get("mid") or "")
    alb_name_raw = (album_override or {}).get("name") or alb.get("name") or alb.get("title") or ""
    artist_name = _singer_names(si.get("singer"), opts.simplified)
    alb_artist = (album_override or {}).get("artist_name") or artist_name
    raw_interval = si.get("interval")
    duration = float(raw_interval) if isinstance(raw_interval, (int, float)) and raw_interval > 0 else None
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
        duration=duration,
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


def _score_qq_album(rank: int, alb: dict, query_album: str, query_artist: str, target_count: int) -> float:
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
    """Find best QQ Music album_mid for an album query.
    Returns `(album_mid, score, expected_artist)` or None."""
    alb_q = (cn_album or raw_album or "").strip()
    art_q = (cn_artist or raw_artist or "").strip()
    if art_q and not has_cjk(art_q):
        art_q = lookup_artist_alias(art_q, opts.simplified) or art_q
    if not alb_q and not art_q:
        return None
    query = f"{art_q} {alb_q}".strip()
    albums = qq_search_albums(query, opts, cancel=cancel, limit=10)
    if not albums:
        return None
    cjk = [a for a in albums if has_cjk(a.get("name", "")) or has_cjk(a.get("artist_name", ""))]
    pool = cjk or albums
    eligible = [a for a in pool if not art_q or artists_match(art_q, a.get("artist_name", "")) is not False] or pool
    best = max(eligible, key=lambda a: _score_qq_album(albums.index(a), a, alb_q, art_q, target_count))
    score = _score_qq_album(albums.index(best), best, alb_q, art_q, target_count)
    if score < 0.50:
        return None
    return best["id"], round(min(0.96, score), 2), art_q or best.get("artist_name", "")


def qq_search_candidates(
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
    raw_albums = qq_search_albums(query, opts, cancel=cancel, limit=8)
    scored = sorted(
        (
            (_score_qq_album(i, a, album, cn_artist, local_count), i, a)
            for i, a in enumerate(raw_albums)
        ),
        key=lambda x: (-x[0], x[1]),
    )
    out: list[Candidate] = []
    for sc, _i, alb_hint in scored[:limit]:
        if cancel is not None and cancel.is_set():
            break
        alb, tracks = qq_album_detail(alb_hint["id"], opts, cancel=cancel, album_hint=alb_hint)
        if not alb or not tracks:
            continue
        out.append(Candidate(
            source="qq",
            album_id=alb["id"],
            name=alb["name"],
            artist=alb["artist_name"],
            track_count=len(tracks),
            tracks=sorted(tracks, key=lambda t: (t.get("cd") or 1, t.get("no") or 0)),
            via="qq-search",
            score=round(sc, 3),
            artwork_url=alb.get("artwork_url", ""),
            release_date=alb.get("release_date", ""),
            storefront="cn",
        ))
    return out


def qq_artist_catalog_tracks(
    artist_queries: list[str],
    opts,
    cancel: threading.Event | None = None,
) -> list[dict]:
    """Fetch top tracks for an artist from QQ Music (cached) for singles batch matching."""
    tracks: list[dict] = []
    seen: set[str] = set()
    for q in artist_queries:
        cleaned = (q or "").strip()
        if not cleaned or (cancel is not None and cancel.is_set()):
            continue
        for trk in qq_search_songs(cleaned, opts, cancel=cancel, limit=50):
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
