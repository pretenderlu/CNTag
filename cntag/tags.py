"""Read/write audio tags via mutagen (WAVE handled through ID3 frames)."""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

from mutagen import File as MutagenFile
from mutagen.easymp4 import EasyMP4Tags

from .textutil import parse_int

MUSIC_EXTS = {".mp3", ".flac", ".m4a", ".mp4", ".ogg", ".oga", ".opus", ".wav"}
# Library-junk dirs that must never be scanned (recycle bins, NAS metadata,
# downloader temp dirs). Anything dot-named is skipped on top of these.
SKIP_DIR_NAMES = {"$RECYCLE.BIN", "System Volume Information", "@eaDir",
                  "#recycle", ".deleted", ".Trash-1000", "lost+found"}
TAG_FIELDS = ["title", "artist", "album", "albumartist", "genre"]
NUMBER_FIELDS = ["tracknumber", "discnumber"]

# Easy-mutagen field → ID3 frame id, used for WAVE files (MutagenFile with
# easy=True has no easy keys for WAVE, so frames are handled directly).
_WAV_FRAMES = {
    "title": "TIT2",
    "artist": "TPE1",
    "album": "TALB",
    "albumartist": "TPE2",
    "genre": "TCON",
    "tracknumber": "TRCK",
    "discnumber": "TPOS",
}


# Embedded identifier keys (easy-mutagen name → our name).
_ID_KEYS = (
    ("isrc", "isrc"),
    ("musicbrainz_albumid", "mb_album_id"),
    ("musicbrainz_releasegroupid", "mb_release_group_id"),
    ("musicbrainz_trackid", "mb_track_id"),
    ("barcode", "barcode"),
)
# EasyMP4 doesn't know these freeform atoms out of the box; registering them
# lets one easy open read everything from an M4A file.
for _key, _name in (("isrc", "ISRC"),
                    ("musicbrainz_releasegroupid", "MusicBrainz Release Group Id"),
                    ("barcode", "BARCODE")):
    if _key not in EasyMP4Tags.Get:
        EasyMP4Tags.RegisterFreeformKey(_key, _name)

_read_cache: dict[str, tuple[int, int, dict | None]] = {}
_read_cache_lock = threading.Lock()
_READ_CACHE_LIMIT = 50000


def _is_wav(path: Path) -> bool:
    return path.suffix.lower() == ".wav"


def _first_text(val) -> str:
    if isinstance(val, (list, tuple)):
        val = val[0] if val else ""
    if isinstance(val, bytes):
        val = val.decode("utf-8", errors="ignore")
    return str(val or "").strip()


def _length(audio) -> float | None:
    length = getattr(getattr(audio, "info", None), "length", None)
    if isinstance(length, (int, float)) and length > 0:
        return round(float(length), 2)
    return None


def _read_wav_file(path: Path) -> dict | None:
    from mutagen.wave import WAVE

    try:
        audio = WAVE(str(path))
    except Exception:
        return None
    out: dict = {field_: "" for field_ in TAG_FIELDS + NUMBER_FIELDS}
    duration = _length(audio)
    if duration is not None:
        out["_duration"] = duration
    tags = audio.tags
    if tags is None:
        return out
    for field_, frame_id in _WAV_FRAMES.items():
        frame = tags.get(frame_id)
        text = getattr(frame, "text", None) if frame is not None else None
        if text:
            out[field_] = str(text[0])
    ids: dict[str, str] = {}
    tsrc = tags.get("TSRC")
    if tsrc is not None and getattr(tsrc, "text", None):
        ids["isrc"] = _first_text(tsrc.text).upper()
    for frame in tags.getall("TXXX"):
        desc = (getattr(frame, "desc", "") or "").strip().lower()
        val = _first_text(getattr(frame, "text", None))
        key = {"musicbrainz album id": "mb_album_id",
               "musicbrainz release group id": "mb_release_group_id",
               "barcode": "barcode"}.get(desc)
        if key and val:
            ids[key] = val
    for ufid in tags.getall("UFID"):
        if getattr(ufid, "owner", "") == "http://musicbrainz.org":
            val = _first_text(getattr(ufid, "data", b""))
            if val:
                ids["mb_track_id"] = val
    if ids:
        out["_ids"] = {k: v for k, v in ids.items() if v}
    return out


def _read_file(path: Path) -> dict | None:
    """One open of the file: tag fields, `_duration` and `_ids`. None if unreadable."""
    path = Path(path)
    if _is_wav(path):
        return _read_wav_file(path)
    try:
        audio = MutagenFile(str(path), easy=True)
    except Exception:
        return None
    if audio is None:
        return None
    out: dict = {}
    for field_ in TAG_FIELDS + NUMBER_FIELDS:
        v = audio.get(field_)
        out[field_] = (v[0] if isinstance(v, list) else str(v)) if v else ""
    duration = _length(audio)
    if duration is not None:
        out["_duration"] = duration
    ids: dict[str, str] = {}
    for src_key, dst_key in _ID_KEYS:
        try:
            val = _first_text(audio.get(src_key))
        except Exception:
            val = ""
        if val:
            ids[dst_key] = val.upper() if dst_key == "isrc" else val
    if ids:
        out["_ids"] = ids
    return out


def read_audio(path: Path) -> dict | None:
    """Everything a scan needs from a file in one open: all TAG_FIELDS +
    NUMBER_FIELDS as strings, plus `_duration` (seconds) and `_ids` (embedded
    ISRC / MusicBrainz IDs / barcode) when present. None if unreadable.

    Results are remembered while the file's size and modification time stay
    the same, so grouping, scanning and picking another candidate read each
    file once. Anything that must see the file as it is right now (the undo
    snapshot) uses read_tags, which always reads from disk."""
    path = Path(path)
    key = str(path)
    try:
        st = os.stat(path)
        stamp = (st.st_size, st.st_mtime_ns)
    except OSError:
        stamp = None
    if stamp is not None:
        with _read_cache_lock:
            hit = _read_cache.get(key)
        if hit is not None and hit[:2] == stamp:
            return _copy_info(hit[2])
    data = _read_file(path)
    if stamp is not None:
        with _read_cache_lock:
            if len(_read_cache) >= _READ_CACHE_LIMIT:
                _read_cache.clear()
            _read_cache[key] = (*stamp, data)
    return _copy_info(data)


def _copy_info(data: dict | None) -> dict | None:
    if data is None:
        return None
    out = dict(data)
    if "_ids" in out:
        out["_ids"] = dict(out["_ids"])
    return out


def forget_audio(path: Path) -> None:
    """Drop a file from the read cache (it was written or renamed)."""
    with _read_cache_lock:
        _read_cache.pop(str(path), None)


def clear_read_cache() -> None:
    with _read_cache_lock:
        _read_cache.clear()


def read_tags(path: Path) -> dict | None:
    """All TAG_FIELDS + NUMBER_FIELDS as strings, read from disk; None if unreadable."""
    data = _read_file(Path(path))
    if data is None:
        return None
    return {field_: data.get(field_, "") for field_ in TAG_FIELDS + NUMBER_FIELDS}


def read_duration(path: Path) -> float | None:
    """Audio length in seconds, or None if unreadable / missing."""
    return (_read_file(Path(path)) or {}).get("_duration")


def read_identifiers(path: Path) -> dict[str, str]:
    """Embedded catalog identifiers (ISRC, MusicBrainz IDs, barcode); only non-empty keys."""
    return dict((_read_file(Path(path)) or {}).get("_ids") or {})


_FILENAME_ILLEGAL_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_WINDOWS_RESERVED_RE = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$", re.IGNORECASE)


_RETRYABLE_WINERRORS = frozenset({5, 32, 33})  # ACCESS_DENIED, SHARING_VIOLATION, LOCK_VIOLATION


def is_transient_lock(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    return getattr(exc, "winerror", None) in _RETRYABLE_WINERRORS


def rename_with_retry(src: Path, dst: Path) -> None:
    """Rename a file, retrying briefly on transient Windows antivirus/indexer locks."""
    delays = (0.02, 0.05, 0.1, 0.2, 0.35, 0.5)
    for attempt in range(len(delays) + 1):
        try:
            src.rename(dst)
            forget_audio(src)
            forget_audio(dst)
            return
        except OSError as exc:
            if attempt < len(delays) and is_transient_lock(exc):
                time.sleep(delays[attempt])
                continue
            raise


def same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def sanitize_filename(s: str) -> str:
    """Strip characters illegal on Windows/POSIX, trim, cap length, avoid Windows reserved names."""
    s = _FILENAME_ILLEGAL_RE.sub("", s or "")
    s = s.strip().rstrip(".").strip()
    s = s[:180].strip().rstrip(".").strip()
    if s and _WINDOWS_RESERVED_RE.match(s):
        s = f"{s}_"
    return s


def build_track_filename(track_no, title: str, ext: str, disc_no=None) -> str:
    """`05 - 晴天.mp3`, or `2-05 - 晴天.mp3` when `disc_no` is provided.
    If no track number, drop the prefix."""
    safe = sanitize_filename(title)
    if not safe:
        return ""
    n = parse_int(track_no)
    d = parse_int(disc_no)
    if n is not None:
        if d is not None:
            return f"{d}-{n:02d} - {safe}{ext}"
        return f"{n:02d} - {safe}{ext}"
    return f"{safe}{ext}"


def _write_wav(path: Path, new_tags: dict) -> None:
    from mutagen.id3 import TALB, TCON, TIT2, TPE1, TPE2, TPOS, TRCK
    from mutagen.wave import WAVE

    audio = WAVE(str(path))
    if audio.tags is None:
        audio.add_tags()
    frame_types = {
        "TIT2": TIT2, "TPE1": TPE1, "TALB": TALB, "TPE2": TPE2,
        "TCON": TCON, "TRCK": TRCK, "TPOS": TPOS,
    }
    for field_, value in new_tags.items():
        frame_id = _WAV_FRAMES.get(field_)
        if not frame_id:
            continue
        if value is None:
            audio.tags.delall(frame_id)
            continue
        if not value:
            continue
        audio.tags.setall(frame_id, [frame_types[frame_id](encoding=3, text=str(value))])
    audio.save()


def delete_fields(path: Path, fields) -> None:
    """Remove the given tag fields (used by undo for fields that were absent)."""
    write_tags(path, {f: None for f in fields}, rename=False)


def _save_tags(path: Path, new_tags: dict) -> tuple[str, str]:
    """Write tags to the file (a value of None deletes the field). Returns the
    file's `(tracknumber, discnumber)` as they were before the write."""
    forget_audio(path)
    if _is_wav(path):
        _write_wav(path, new_tags)
        wav_tags = _read_wav_file(path) or {} if path.exists() else {}
        track_no_existing = wav_tags.get("tracknumber", "")
        disc_no_existing = wav_tags.get("discnumber", "")
    else:
        audio = MutagenFile(str(path), easy=True)
        if audio is None:
            raise RuntimeError(f"unsupported format: {path.suffix}")
        if audio.tags is None:
            audio.add_tags()

        track_no_existing = ""
        v = audio.get("tracknumber")
        if v:
            track_no_existing = v[0] if isinstance(v, list) else str(v)
        disc_no_existing = ""
        dv = audio.get("discnumber")
        if dv:
            disc_no_existing = dv[0] if isinstance(dv, list) else str(dv)

        for field_, value in new_tags.items():
            if value is None:
                try:
                    del audio[field_]
                except (KeyError, ValueError):
                    pass
                continue
            if not value:
                continue
            try:
                audio[field_] = value
            except (KeyError, ValueError):
                pass
        audio.save()
    return track_no_existing, disc_no_existing


def write_tags(path: Path, new_tags: dict, rename: bool = False,
               include_disc: bool = False) -> Path:
    """Write tags to the file. A value of None deletes the field. When
    `rename=True`, also rename the file as `rename_for_tags` does.
    Returns the final path."""
    path = Path(path)
    existing = _save_tags(path, new_tags)
    if not rename:
        return path
    return rename_for_tags(path, new_tags, include_disc=include_disc, existing=existing)


def rename_for_tags(path: Path, new_tags: dict, include_disc: bool = False,
                    existing: tuple[str, str] | None = None) -> Path:
    """Rename the file to `<NN> - <new_title>.<ext>` (or
    `<D>-<NN> - <new_title>.<ext>` when `include_disc=True`). `existing` is the
    file's `(tracknumber, discnumber)` for numbers `new_tags` doesn't set; it
    is read from the file when omitted. Returns the final path, which is
    `path` itself when there is no new title or the name is already right."""
    path = Path(path)
    new_title = (new_tags.get("title") or "").strip()
    if not new_title:
        return path
    if existing is None:
        current = read_tags(path) or {}
        existing = (current.get("tracknumber", ""), current.get("discnumber", ""))
    track_no_existing, disc_no_existing = existing
    track_no = new_tags.get("tracknumber") or track_no_existing
    disc_no = (new_tags.get("discnumber") or disc_no_existing) if include_disc else None
    new_name = build_track_filename(track_no, new_title, path.suffix, disc_no=disc_no)
    if not new_name:
        return path
    target = path.parent / new_name
    if str(target) == str(path):
        return path
    if target.exists() and not same_file(target, path):
        # Collision with a different file — append a counter
        stem = target.stem
        i = 2
        while True:
            target = path.parent / f"{stem} ({i}){path.suffix}"
            if not target.exists():
                break
            i += 1
    rename_with_retry(path, target)
    return target
