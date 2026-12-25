"""Shared requests.Session so catalog requests reuse TLS connections, plus
the pacing helpers every catalog client needs."""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

import requests
from requests.adapters import HTTPAdapter

_session: requests.Session | None = None
_session_lock = threading.Lock()
_requests_sent = 0
_failures = 0

# Tests never touch the network, so there is nothing to pace; tests/_isolate.py turns this off.
pacing_enabled = True
# Called as `pacing_listener(service, seconds)` when a request has to wait for
# its service's rate limit, so the UI can say why the scan is standing still.
pacing_listener: Callable[[str, float], None] | None = None


class _CountingSession(requests.Session):
    def request(self, *args, **kwargs):
        global _requests_sent
        _requests_sent += 1
        return super().request(*args, **kwargs)


def http_session() -> requests.Session:
    """urllib3 pools are thread-safe; one session for the whole app."""
    global _session
    with _session_lock:
        if _session is None:
            session = _CountingSession()
            adapter = HTTPAdapter(pool_connections=8, pool_maxsize=16)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            _session = session
        return _session


def requests_sent() -> int:
    """How many HTTP requests have gone out so far. Comparing two readings
    tells whether a lookup was answered from the cache."""
    return _requests_sent


def note_failure() -> None:
    """Record that a catalog couldn't be asked (refused, timed out, cooling
    down) — as opposed to having answered that it knows nothing."""
    global _failures
    _failures += 1


def failures_noted() -> int:
    """Count of note_failure() calls. A scan compares two readings to tell an
    album that isn't in the catalogs from one that couldn't be looked up."""
    return _failures


class Cooldown:
    """Circuit breaker: once a service refuses a request, leave it alone for
    `seconds` instead of piling more requests onto the refusal."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        self._until = 0.0
        self._lock = threading.Lock()

    def active(self) -> bool:
        with self._lock:
            return time.time() < self._until

    def trip(self) -> None:
        with self._lock:
            self._until = time.time() + self.seconds
        note_failure()

    def reset(self) -> None:
        with self._lock:
            self._until = 0.0


def cancelled(cancel: threading.Event | None) -> bool:
    """True when the caller passed a cancel event and it has been set."""
    return cancel is not None and cancel.is_set()


def cancellable_sleep(seconds: float, cancel: threading.Event | None = None) -> bool:
    """Sleep up to `seconds`, waking immediately if `cancel` is set.
    Returns True if canceled."""
    if cancel is not None:
        if cancel.is_set():
            return True
        if seconds > 0:
            return cancel.wait(seconds)
        return False
    if seconds > 0:
        time.sleep(seconds)
    return False


class RateLimiter:
    """At most `calls` requests in any window of `period` seconds.

    Staying under a service's published limit beats finding it by being
    refused: a refusal costs a cooldown during which lookups come back empty
    and albums are reported as unmatched."""

    def __init__(self, name: str, calls: int, period: float,
                 clock: Callable[[], float] = time.monotonic):
        self.name = name
        self.calls = calls
        self.period = period
        self._clock = clock
        self._sent: deque[float] = deque()
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._sent.clear()

    def acquire(self, cancel: threading.Event | None = None, wait: bool = True) -> bool:
        """Claim a request slot. Waits for one when the window is full, or
        with `wait=False` returns False straight away. False also means canceled."""
        if not pacing_enabled:
            return True
        while True:
            with self._lock:
                now = self._clock()
                while self._sent and now - self._sent[0] >= self.period:
                    self._sent.popleft()
                if len(self._sent) < self.calls:
                    self._sent.append(now)
                    return True
                delay = self._sent[0] + self.period - now
            if not wait:
                return False
            if delay >= 1.0 and pacing_listener is not None:
                pacing_listener(self.name, delay)
            if cancellable_sleep(delay, cancel):
                return False
