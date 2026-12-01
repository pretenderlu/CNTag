"""SQLite-backed key-value cache for catalog & encyclopedia API lookups.

Used by encyclopedia.py and catalog_itunes.py to avoid hitting MusicBrainz,
Wikidata, and iTunes repeatedly for the same artist/album across scans.
Values are JSON-serialized; expired entries are treated as misses.

Path resolution order:
  1. CNTAG_CACHE env var (full path to .db file)
  2. <settings dir>/cache.db (default)
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .settings import settings_path

CACHE_TTL_SECONDS = 30 * 24 * 3600
_PURGE_INTERVAL = 24 * 3600
_META_NS = "_meta"

_LOCK = threading.Lock()
_CONN: sqlite3.Connection | None = None
_CONN_PATH: Path | None = None


def _db_path() -> Path:
    env = os.environ.get("CNTAG_CACHE")
    if env:
        return Path(env)
    return settings_path().parent / "cache.db"


def _conn() -> sqlite3.Connection:
    global _CONN, _CONN_PATH
    p = _db_path()
    if _CONN is not None and _CONN_PATH == p:
        return _CONN
    if _CONN is not None:
        try:
            _CONN.close()
        except sqlite3.Error:
            pass
        _CONN = None
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
    c.execute("PRAGMA journal_mode=WAL;")
    # With WAL, NORMAL still survives an application crash; it only skips the
    # fsync after every single cached response.
    c.execute("PRAGMA synchronous=NORMAL;")
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS cache (
            ns TEXT NOT NULL,
            k  TEXT NOT NULL,
            v  TEXT NOT NULL,
            ts INTEGER NOT NULL,
            PRIMARY KEY (ns, k)
        );
        """
    )
    _CONN = c
    _CONN_PATH = p
    return c


def get(ns: str, key: str, ttl: int = CACHE_TTL_SECONDS) -> Any:
    """Return cached value for (ns, key), or None if missing/expired."""
    with _LOCK:
        cur = _conn().execute(
            "SELECT v, ts FROM cache WHERE ns = ? AND k = ?", (ns, key)
        )
        row = cur.fetchone()
    if not row:
        return None
    v, ts = row
    if time.time() - ts > ttl:
        return None
    try:
        return json.loads(v)
    except json.JSONDecodeError:
        return None


def lookup(ns: str, key: str, ttl: int = CACHE_TTL_SECONDS,
           empty_ttl: int | None = None) -> tuple[bool, Any]:
    """`(True, value)` for a usable entry, else `(False, None)`.

    A catalog that found nothing is cached too, as an empty value, so the
    same dead-end query isn't sent again and again — but only for
    `empty_ttl`, since the album may be added to the catalog later."""
    with _LOCK:
        row = _conn().execute(
            "SELECT v, ts FROM cache WHERE ns = ? AND k = ?", (ns, key)
        ).fetchone()
    if not row:
        return False, None
    try:
        value = json.loads(row[0])
    except json.JSONDecodeError:
        return False, None
    limit = empty_ttl if (empty_ttl is not None and not value) else ttl
    if time.time() - row[1] > limit:
        return False, None
    return True, value


def set(ns: str, key: str, value: Any) -> None:
    payload = json.dumps(value, ensure_ascii=False)
    with _LOCK:
        _conn().execute(
            "INSERT OR REPLACE INTO cache (ns, k, v, ts) VALUES (?, ?, ?, ?)",
            (ns, key, payload, int(time.time())),
        )


def clear(ns: str | None = None) -> int:
    """Remove all entries (or only those in `ns`). Returns rows deleted."""
    with _LOCK:
        conn = _conn()
        if ns is None:
            cur = conn.execute("DELETE FROM cache WHERE ns != ?", (_META_NS,))
        else:
            cur = conn.execute("DELETE FROM cache WHERE ns = ?", (ns,))
        removed = cur.rowcount or 0
        if ns is None and removed:
            # Deleting rows alone leaves the file at its old size.
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return removed


def purge_expired(max_age: int = CACHE_TTL_SECONDS) -> int:
    """Delete entries older than the longest TTL any caller uses; nothing
    reads them anymore, but without this the file only ever grows. Returns
    the number of rows removed."""
    cutoff = int(time.time()) - max_age
    with _LOCK:
        conn = _conn()
        total = conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
        removed = conn.execute(
            "DELETE FROM cache WHERE ts < ? AND ns != ?", (cutoff, _META_NS)).rowcount or 0
        if removed:
            # Hand the space back when a large part of the file was freed.
            if removed * 4 >= total:
                conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return removed


def purge_if_due(interval: int = _PURGE_INTERVAL) -> int:
    """Run purge_expired at most once per `interval` (remembered in the cache itself)."""
    last = get(_META_NS, "last_purge", ttl=interval)
    if last is not None:
        return 0
    removed = purge_expired()
    set(_META_NS, "last_purge", int(time.time()))
    return removed


def stats() -> dict:
    """Cache size + breakdown by namespace."""
    with _LOCK:
        rows = _conn().execute(
            "SELECT ns, COUNT(*) FROM cache WHERE ns != ? GROUP BY ns", (_META_NS,)
        ).fetchall()
    path = _db_path()
    size = path.stat().st_size if path.is_file() else 0
    by_ns = dict(rows)
    return {
        "path": str(path),
        "by_ns": by_ns,
        "total": sum(by_ns.values()),
        "bytes": size,
    }
