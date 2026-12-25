"""What the Chinese streaming stores (QQ Music, Kugou) have in common.

Both are searched with "artist album" text, answer with Chinese names and
come back in the shared album/track shapes, so resolving an album, listing
candidates and collecting an artist's tracks work the same way for both once
given the store's own search and detail functions. The store modules pass
those functions in at call time, so patching them by name still works.
"""
from __future__ import annotations

import threading
from typing import Callable

from .http import cancelled
from .models import Candidate
from .romanization import lookup_artist_alias
from .textutil import artists_match, has_cjk, name_match_score


def score_album(rank: int, alb: dict, query_album: str, query_artist: str, target_count: int) -> float:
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


def resolve_album(search_albums: Callable, raw_album: str, raw_artist: str, target_count: int, opts, *,
                  cn_album: str = "", cn_artist: str = "", cancel: threading.Event | None = None,
                  max_score: float) -> tuple[str, float, str] | None:
    """The best album for a folder: `(album_id, score, expected_artist)` or
    None. Chinese-named albums are preferred, and albums by another artist
    are left out when any others remain."""
    alb_q = (cn_album or raw_album or "").strip()
    art_q = (cn_artist or raw_artist or "").strip()
    if art_q and not has_cjk(art_q):
        art_q = lookup_artist_alias(art_q, opts.simplified) or art_q
    if not alb_q and not art_q:
        return None
    albums = search_albums(f"{art_q} {alb_q}".strip(), opts, cancel=cancel, limit=10)
    if not albums:
        return None
    scores = {id(a): score_album(rank, a, alb_q, art_q, target_count) for rank, a in enumerate(albums)}
    cjk = [a for a in albums if has_cjk(a.get("name", "")) or has_cjk(a.get("artist_name", ""))]
    pool = cjk or albums
    eligible = [a for a in pool if not art_q or artists_match(art_q, a.get("artist_name", "")) is not False] or pool
    best = max(eligible, key=lambda a: scores[id(a)])
    score = scores[id(best)]
    if score < 0.50:
        return None
    return best["id"], round(min(max_score, score), 2), art_q or best.get("artist_name", "")


def search_candidates(search_albums: Callable, album_detail: Callable, source: str, via: str,
                      album: str, artist: str, local_count: int, opts,
                      cancel: threading.Event | None = None, limit: int = 5) -> list[Candidate]:
    """Albums for a manual search, best first, with their tracklists."""
    album = (album or "").strip()
    artist = (artist or "").strip()
    if not album and not artist:
        return []
    cn_artist = lookup_artist_alias(artist, opts.simplified) or artist
    raw_albums = search_albums(f"{cn_artist} {album}".strip(), opts, cancel=cancel, limit=8)
    scored = sorted(
        ((score_album(i, a, album, cn_artist, local_count), i, a) for i, a in enumerate(raw_albums)),
        key=lambda x: (-x[0], x[1]),
    )
    out: list[Candidate] = []
    for sc, _i, alb_hint in scored[:limit]:
        if cancelled(cancel):
            break
        alb, tracks = album_detail(alb_hint["id"], opts, cancel=cancel, album_hint=alb_hint)
        if alb and tracks:
            out.append(Candidate.from_album(alb, tracks, via, round(sc, 3), source=source))
    return out


def artist_tracks(search_songs: Callable, artist_queries: list[str], opts,
                  cancel: threading.Event | None = None) -> list[dict]:
    """An artist's top tracks (cached), for matching a folder of singles."""
    tracks: list[dict] = []
    seen: set[str] = set()
    for q in artist_queries:
        cleaned = (q or "").strip()
        if not cleaned or cancelled(cancel):
            continue
        for trk in search_songs(cleaned, opts, cancel=cancel, limit=50):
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
