"""Encyclopedia-based artist/album resolution.

Resolves transliterated / English-tagged artist+album names into their
canonical Chinese names by consulting external knowledge bases. Used as
Stage 0 of the matching pipeline so that downstream iTunes
searches can hit the canonical CJK entries directly.

Sources (in priority order):

1. **MusicBrainz** — has artist aliases tagged with locale=zh and full
   discography per artist. Covers HK / TW / CN releases well. Rate-
   limited to ~1 req/sec per their terms.
2. **Wikidata** — fallback when MB lacks a Chinese alias. Pulls
   labels.zh / P1448 (official name) and discography via P175.

This module returns *raw candidates* (artist with all aliases, albums
with all aliases) — the actual scoring/picking is left to tagger.py
which already has pinyin-aware matching.

Answers are cached in cache.py, keyed by the normalized query, so
scanning many albums by the same artist only hits each remote endpoint
once: what was found for 30 days, "nothing found" for 3 days, since the
artist or album may be added later. Failed requests are not cached.
"""
from __future__ import annotations

import re
import threading
import requests

from . import __version__
from . import cache as _cache
from .http import Cooldown, RateLimiter, cancellable_sleep, cancelled, http_session, note_failure
from .textutil import has_cjk

# ---------- shared helpers ---------- #


# How long "nothing found" is remembered; the other catalogs use the same.
_EMPTY_TTL = 3 * 24 * 3600


def _cached(ns: str, key: str) -> tuple[bool, object]:
    return _cache.lookup(ns, key, empty_ttl=_EMPTY_TTL)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


# ---------- MusicBrainz ---------- #

MB_BASE = "https://musicbrainz.org/ws/2"
MB_HEADERS = {
    "User-Agent": f"CNTag/{__version__} ( https://github.com/pretenderlu/CNTag )",
    "Accept": "application/json",
}
MB_MIN_INTERVAL = 1.05  # MusicBrainz allows ~1 req/sec; pad slightly
# One request per interval: the wait before each one is routine, not worth a status message.
_mb_limiter = RateLimiter("MusicBrainz", 1, MB_MIN_INTERVAL, notify_after=MB_MIN_INTERVAL * 2)


def lucene_safe(text: str) -> str:
    """Text that can go inside a quoted MusicBrainz (Lucene) search phrase."""
    return (text or "").replace('"', "").replace("\\", "")


def _mb_get(path: str, params: dict, cancel: threading.Event | None = None) -> dict | None:
    """GET an MB endpoint. Returns parsed JSON on 200, None on error/cancel.

    MusicBrainz answers 503 ("server busy") to a good share of perfectly
    polite requests, usually within a fraction of a second, so those are
    retried up to three times with a growing pause. SSL/connection errors
    get one retry: when the network is down, waiting longer only stalls the scan."""
    if not _mb_limiter.acquire(cancel):
        return None
    p = dict(params)
    p["fmt"] = "json"
    connection_errors = 0
    for attempt in range(4):
        if cancelled(cancel):
            return None
        try:
            r = http_session().get(f"{MB_BASE}/{path}", params=p, headers=MB_HEADERS, timeout=15)
            if r.status_code == 503:
                if cancellable_sleep(1.5 * (attempt + 1), cancel):
                    return None
                continue
            if r.status_code != 200:
                if r.status_code not in (400, 404):   # those are answers: no such entity
                    note_failure()
                return None
            return r.json()
        except (requests.exceptions.SSLError, requests.exceptions.ConnectionError):
            connection_errors += 1
            if connection_errors > 1:
                break
            if cancellable_sleep(1.0, cancel):
                return None
        except (requests.RequestException, ValueError):
            break
    note_failure()  # busy or unreachable: nothing was learned
    return None


def _pick_zh_name(aliases: list[dict], primary_name: str = "") -> str | None:
    """From an MB alias list, pick the best Chinese name. Higher-priority
    aliases (locale=zh* + primary + type=Artist name) win. Falls back to
    the primary name if it's already CJK."""
    if has_cjk(primary_name):
        return primary_name
    candidates: list[tuple[int, str]] = []
    for al in aliases or []:
        nm = al.get("name") or ""
        if not has_cjk(nm):
            continue
        prio = 0
        if (al.get("locale") or "").lower().startswith("zh"):
            prio += 4
        if al.get("primary"):
            prio += 2
        if (al.get("type") or "").lower() in ("artist name", "release name"):
            prio += 1
        candidates.append((prio, nm))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def _mb_find_artist(name: str, cancel: threading.Event | None = None) -> dict | None:
    """Return the most likely MB artist record for `name`. The record
    includes aliases; cn_name is computed and stored."""
    cache_key = _norm(name)
    hit, cached = _cached("mb_artist", cache_key)
    if hit:
        return cached or None  # {} sentinel = remembered miss

    # MB Lucene query — quote the phrase to keep multi-word artist names
    # together but rely on default-field tokenized matching (the explicit
    # `artist:"…"` form is too strict and returns 0 hits for some names).
    safe = lucene_safe(name)
    data = _mb_get("artist", {"query": f'"{safe}" OR {safe}', "limit": 8}, cancel=cancel)
    if not data:
        return None
    artists = data.get("artists") or []
    if not artists:
        _cache.set("mb_artist", cache_key, {})
        return None

    # Score: require a reasonable MB search score before CJK/country tie-breakers
    # can promote a candidate, preventing weak unrelated hits from winning.
    def cjk_alias_score(a):
        if has_cjk(a.get("name") or ""):
            return 1
        for al in a.get("aliases") or []:
            if has_cjk(al.get("name") or ""):
                return 1
        return 0

    def country_score(a):
        return 1 if (a.get("country") or "") in ("CN", "HK", "TW", "SG", "MO") else 0

    def score_bucket(a):
        s = int(a.get("score") or 0)
        if s >= 80:
            return 2
        if s >= 60:
            return 1
        return 0

    artists.sort(
        key=lambda a: (score_bucket(a), cjk_alias_score(a), country_score(a), int(a.get("score") or 0)),
        reverse=True,
    )

    best = artists[0]
    if int(best.get("score") or 0) < 50:
        _cache.set("mb_artist", cache_key, {})
        return None
    # The search-result aliases are sometimes incomplete — fetch full detail.
    detail = _mb_get(f"artist/{best['id']}", {"inc": "aliases"}, cancel=cancel)
    if detail:
        best["aliases"] = detail.get("aliases") or best.get("aliases") or []

    cn_name = _pick_zh_name(best.get("aliases") or [], best.get("name") or "")
    record = {
        "source": "mb",
        "id": best["id"],
        "name": best.get("name") or "",
        "cn_name": cn_name,
        "aliases": [a.get("name") for a in (best.get("aliases") or []) if a.get("name")],
        "country": best.get("country"),
        "score": best.get("score", 0),
    }
    # Without the full alias list the Chinese name may be missing: use the
    # record for now, but don't remember one built on a failed request.
    if detail is not None:
        _cache.set("mb_artist", cache_key, record)
    return record


def _mb_artist_albums(artist_id: str, cancel: threading.Event | None = None) -> list[dict]:
    """Fetch all release-groups (type=album) for an MB artist, with their
    aliases. Returned shape: list of
        {id, name, cn_name, aliases, year, primary_type}
    """
    cache_key = artist_id
    hit, cached = _cached("mb_albums", cache_key)
    if hit:
        return cached

    rgs: list[dict] = []
    offset = 0
    complete = True
    # Pull up to 400 release-groups for prolific artists
    while True:
        if cancelled(cancel):
            return []
        data = _mb_get(
            "release-group",
            {
                "artist": artist_id,
                "type": "album",
                "inc": "aliases",
                "limit": 100,
                "offset": offset,
            },
            cancel=cancel,
        )
        if data is None:
            # The request failed (503, timeout): use what we have for now, but
            # don't remember a partial or empty discography.
            complete = False
            break
        chunk = data.get("release-groups") or []
        rgs.extend(chunk)
        if len(chunk) < 100 or len(rgs) >= 400:
            break
        offset += 100

    if cancelled(cancel):
        return []

    out: list[dict] = []
    for rg in rgs:
        aliases = [a.get("name") for a in (rg.get("aliases") or []) if a.get("name")]
        cn = _pick_zh_name(rg.get("aliases") or [], rg.get("title") or "")
        out.append(
            {
                "id": rg.get("id"),
                "name": rg.get("title") or "",
                "cn_name": cn,
                "aliases": aliases,
                "year": (rg.get("first-release-date") or "")[:4] or None,
                "primary_type": rg.get("primary-type"),
            }
        )
    if complete:
        _cache.set("mb_albums", cache_key, out)
    return out


# ---------- Wikidata ---------- #

WD_API = "https://www.wikidata.org/w/api.php"
WD_SPARQL = "https://query.wikidata.org/sparql"
WD_HEADERS = MB_HEADERS   # Wikimedia asks for the same identifying User-Agent
_QID_RE = re.compile(r"^Q\d+$")
# Wikimedia asks for one request at a time; Wikidata is only the fallback.
WD_MIN_INTERVAL = 1.0
_wd_limiter = RateLimiter("Wikidata", 1, WD_MIN_INTERVAL, notify_after=WD_MIN_INTERVAL * 2)
_wd_cooldown = Cooldown(60)   # after a refusal (403 / 429 from the query service)


def _wd_request(url: str, params: dict, timeout: float,
                cancel: threading.Event | None = None) -> dict | None:
    """GET a Wikidata endpoint, the API or the SPARQL query service: parsed
    JSON on 200, None otherwise. Paced like MusicBrainz; after a refusal
    Wikidata is left alone for a minute. A connection error gets one retry."""
    if _wd_cooldown.active():
        note_failure()
        return None
    if not _wd_limiter.acquire(cancel):
        return None
    for attempt in range(2):
        if cancelled(cancel):
            return None
        try:
            r = http_session().get(url, params=params, headers=WD_HEADERS, timeout=timeout)
            if r.status_code in (403, 429):
                _wd_cooldown.trip()
                return None
            if r.status_code != 200:
                note_failure()
                return None
            return r.json()
        except (requests.exceptions.SSLError, requests.exceptions.ConnectionError):
            if cancellable_sleep(1.0 + attempt, cancel):
                return None
        except (requests.RequestException, ValueError):
            break
    note_failure()
    return None


def _wd_get(params: dict, cancel: threading.Event | None = None) -> dict | None:
    return _wd_request(WD_API, {**params, "format": "json"}, 15, cancel)


def _wd_find_artist(name: str, cancel: threading.Event | None = None) -> dict | None:
    """Search Wikidata for an artist matching `name`, return the entry
    with Chinese label/aliases if any."""
    cache_key = _norm(name)
    hit, cached = _cached("wd_artist", cache_key)
    if hit:
        return cached or None

    search = _wd_get({
        "action": "wbsearchentities",
        "search": name,
        "language": "en",
        "type": "item",
        "limit": 5,
    }, cancel=cancel)
    if not search:
        return None
    hits = search.get("search") or []
    if not hits:
        _cache.set("wd_artist", cache_key, {})
        return None

    # Fetch each candidate's labels + claims to find one that's a person/band
    # AND has a Chinese label.
    qids = [h["id"] for h in hits]
    detail = _wd_get({
        "action": "wbgetentities",
        "ids": "|".join(qids),
        "props": "labels|aliases|claims|sitelinks",
        "languages": "zh|zh-hans|zh-hant|zh-cn|zh-tw|zh-hk|en",
        "sitefilter": "zhwiki|enwiki",
    }, cancel=cancel)
    if not detail:
        return None
    entities = detail.get("entities") or {}

    # Music-related instance-of QIDs: human, musician, band, music group, etc.
    MUSIC_QIDS = {"Q5", "Q215380", "Q2088357", "Q105756498", "Q177220"}

    def is_artist(ent):
        claims = ent.get("claims") or {}
        for c in claims.get("P31") or []:
            try:
                qid = c["mainsnak"]["datavalue"]["value"]["id"]
            except (KeyError, TypeError):
                continue
            if qid in MUSIC_QIDS:
                return True
            # P136 (genre) presence is a strong hint too
        return bool(claims.get("P136") or claims.get("P175") or claims.get("P1303"))

    candidates = [entities[qid] for qid in qids if qid in entities and is_artist(entities[qid])]
    if not candidates:
        _cache.set("wd_artist", cache_key, {})
        return None

    # Prefer candidates that have a Chinese label
    def zh_label(ent):
        labels = ent.get("labels") or {}
        for k in ("zh", "zh-hans", "zh-cn", "zh-hant", "zh-tw", "zh-hk"):
            if k in labels:
                return labels[k]["value"]
        return None

    candidates.sort(key=lambda e: 1 if zh_label(e) else 0, reverse=True)
    chosen = candidates[0]
    cn = zh_label(chosen)
    if not cn:
        # Try P1448 (official name)
        for c in (chosen.get("claims") or {}).get("P1448") or []:
            try:
                v = c["mainsnak"]["datavalue"]["value"]["text"]
            except (KeyError, TypeError):
                continue
            if has_cjk(v):
                cn = v
                break

    # Collect all aliases across CJK languages
    aliases = []
    al_map = chosen.get("aliases") or {}
    for k in ("zh", "zh-hans", "zh-cn", "zh-hant", "zh-tw", "zh-hk", "en"):
        for a in al_map.get(k, []):
            aliases.append(a["value"])

    en_label = (chosen.get("labels") or {}).get("en", {}).get("value", "")

    record = {
        "source": "wd",
        "id": chosen["id"],
        "name": en_label or name,
        "cn_name": cn,
        "aliases": aliases,
        "country": None,
        "score": 100,
    }
    _cache.set("wd_artist", cache_key, record)
    return record


def _wd_artist_albums(qid: str, cancel: threading.Event | None = None) -> list[dict]:
    """SPARQL: get all studio albums where the artist is performer (P175)."""
    if not _QID_RE.match(qid or ""):
        return []
    hit, cached = _cached("wd_albums", qid)
    if hit:
        return cached
    if cancelled(cancel):
        return []

    query = f"""
    SELECT ?album ?albumLabel ?albumLabelZh ?p1448 ?date WHERE {{
      ?album wdt:P175 wd:{qid}.
      ?album wdt:P31/wdt:P279* wd:Q482994.
      OPTIONAL {{
        ?album rdfs:label ?albumLabelZh.
        FILTER(LANG(?albumLabelZh) IN ("zh", "zh-hans", "zh-cn", "zh-hant", "zh-tw", "zh-hk"))
      }}
      OPTIONAL {{ ?album wdt:P1448 ?p1448. }}
      OPTIONAL {{ ?album wdt:P577 ?date. }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
    }}
    LIMIT 200
    """
    data = _wd_request(WD_SPARQL, {"query": query, "format": "json"}, 20, cancel)
    if data is None:
        return []

    out: list[dict] = []
    bindings = (data.get("results") or {}).get("bindings") or []
    by_id: dict[str, dict] = {}
    for b in bindings:
        album_uri = (b.get("album") or {}).get("value") or ""
        album_id = album_uri.rsplit("/", 1)[-1]
        if not album_id:
            continue
        en = (b.get("albumLabel") or {}).get("value") or ""
        zh = (b.get("albumLabelZh") or {}).get("value") or ""
        official = (b.get("p1448") or {}).get("value") or ""
        date = (b.get("date") or {}).get("value") or ""
        cn = zh if has_cjk(zh) else (official if has_cjk(official) else None)
        aliases = [x for x in (zh, official) if x and x != en]
        existing = by_id.get(album_id)
        if existing is None:
            item = {
                "id": album_id,
                "name": en or zh or official,
                "cn_name": cn,
                "aliases": aliases,
                "year": (date or "")[:4] or None,
                "primary_type": "Album",
            }
            by_id[album_id] = item
            out.append(item)
        else:
            if not existing["cn_name"] and cn:
                existing["cn_name"] = cn
            for al in aliases:
                if al not in existing["aliases"]:
                    existing["aliases"].append(al)
    _cache.set("wd_albums", qid, out)
    return out


# ---------- public API ---------- #

def find_artist(name: str, cancel: threading.Event | None = None) -> dict | None:
    """Best-effort single-record resolution. MB primary, WD fallback when
    MB lacks a Chinese name. Use find_artist_candidates() instead when you
    want to try matching against discographies from both sources."""
    name = (name or "").strip()
    if not name or cancelled(cancel):
        return None
    mb = _mb_find_artist(name, cancel=cancel)
    if mb and mb.get("cn_name"):
        return mb
    wd = _wd_find_artist(name, cancel=cancel)
    if wd and wd.get("cn_name"):
        return wd
    return mb or wd


def find_artist_candidates(name: str, cancel: threading.Event | None = None) -> list[dict]:
    """Return all source-records (MB and/or WD) that resolved the artist
    to a Chinese name. Caller can then try matching the album against
    each source's discography and pick the best across both. Order:
    MB first (more reliable for Asian pop), WD second (broader English
    aliases)."""
    name = (name or "").strip()
    if not name or cancelled(cancel):
        return []
    out = []
    mb = _mb_find_artist(name, cancel=cancel)
    if mb and mb.get("cn_name"):
        out.append(mb)
    if cancelled(cancel):
        return out
    wd = _wd_find_artist(name, cancel=cancel)
    if wd and wd.get("cn_name"):
        out.append(wd)
    return out


def artist_albums(artist: dict, cancel: threading.Event | None = None) -> list[dict]:
    """List all known albums for an artist record returned by find_artist().
    Each album is::

        {"id": str, "name": str, "cn_name": str | None,
         "aliases": [str, ...], "year": str | None, "primary_type": str | None}
    """
    if not artist or not artist.get("id"):
        return []
    if artist["source"] == "mb":
        return _mb_artist_albums(artist["id"], cancel=cancel)
    if artist["source"] == "wd":
        return _wd_artist_albums(artist["id"], cancel=cancel)
    return []
