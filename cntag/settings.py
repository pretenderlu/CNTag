"""Location, loading and saving of settings.json (no Tk dependency, so main.py can read it before the UI loads)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .fsutil import atomic_write_text


def settings_path() -> Path:
    override = os.environ.get("CNTAG_CONFIG_DIR")
    if override:
        return Path(override) / "settings.json"
    if sys.platform == "win32":
        root = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return root / "CNTag" / "settings.json"


def load_settings() -> dict:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(settings: dict) -> None:
    """Write settings.json; a failure to write is ignored (the settings
    in memory stay in effect for this run)."""
    try:
        atomic_write_text(settings_path(), json.dumps(settings, ensure_ascii=False, indent=2))
    except OSError:
        pass
