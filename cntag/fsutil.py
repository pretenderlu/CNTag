"""File-system helpers that tolerate the brief locks Windows antivirus and
indexer services put on files that were just written or renamed."""
from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Callable, TypeVar

T = TypeVar("T")

_RETRYABLE_WINERRORS = frozenset({5, 32, 33})  # ACCESS_DENIED, SHARING_VIOLATION, LOCK_VIOLATION
_LOCK_DELAYS = (0.02, 0.05, 0.1, 0.2, 0.35, 0.5)


def is_transient_lock(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    return getattr(exc, "winerror", None) in _RETRYABLE_WINERRORS


def retry_on_lock(action: Callable[[], T], delays: tuple[float, ...] = _LOCK_DELAYS) -> T:
    """Run `action`, retrying after each delay while it fails with a
    transient lock. Any other error, or the last failure, is raised."""
    for delay in delays:
        try:
            return action()
        except OSError as exc:
            if not is_transient_lock(exc):
                raise
            time.sleep(delay)
    return action()


def atomic_write_text(path: Path, text: str) -> None:
    """Replace `path` with `text` through a temporary file, so a crash leaves
    either the old content or the new. If a scanner keeps the target locked
    past the retries, it is overwritten in place as a last resort."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.stem}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        try:
            retry_on_lock(lambda: os.replace(temporary, path))
        except OSError as exc:
            if not is_transient_lock(exc):
                raise
            path.write_text(text, encoding="utf-8")
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def numbered_path(parent: Path, stem: str, suffix: str = "") -> Path:
    """The first of `stem (2)suffix`, `stem (3)suffix`… in `parent` that
    doesn't exist yet, for a name that is already taken."""
    i = 2
    while (candidate := parent / f"{stem} ({i}){suffix}").exists():
        i += 1
    return candidate
