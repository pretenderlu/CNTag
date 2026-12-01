"""Library walking and album grouping."""
from __future__ import annotations

import re
import threading
from collections import Counter
from pathlib import Path
from typing import Callable, Iterator

from .i18n import tr
from .models import AlbumGroup
from .tags import MUSIC_EXTS, SKIP_DIR_NAMES, read_audio

_DISC_DIR_RES = (
    re.compile(r"^(?:cd|disc|disk|碟)\s*[-_.]?\s*(\d+)$", re.IGNORECASE),
    re.compile(r"^第?\s*(\d+)\s*碟$"),
)

_GENERIC_PARENT_NAMES = frozenset({
    "music", "songs", "audio", "albums", "singles", "downloads", "download",
    "desktop", "documents", "media", "library", "flac", "mp3", "wav", "lossless",
    "hi-res", "hires", "chinese", "mandopop", "cantopop", "cpop", "pop",
    "音乐", "歌曲", "专辑", "单曲", "华语", "华语音乐", "中文", "中文音乐", "无损", "下载",
})
_GENERIC_ARTISTS = frozenset({"various artists", "various", "va", "v.a.", "群星", "合辑", "合輯"})


def disc_number_from_name(name: str) -> int | None:
    """Disc number from a folder name like 'CD2', 'Disc 1', '第2碟', or None."""
    for pattern in _DISC_DIR_RES:
        m = pattern.match(name.strip())
        if m:
            return int(m.group(1))
    return None


def iter_music_files(root: Path, cancel: threading.Event | None = None) -> Iterator[Path]:
    """Walk `root` collecting audio files, skipping hidden/system dirs.

    Manual walk instead of rglob so skipped dirs (.deleted recycle bins,
    root-owned NAS metadata...) are never *descended into* — rglob would
    still enter them and raise PermissionError mid-scan."""
    stack = [root]
    while stack:
        if cancel is not None and cancel.is_set():
            return
        d = stack.pop()
        try:
            entries = list(d.iterdir())
        except (PermissionError, OSError):
            continue
        for e in entries:
            if e.name in SKIP_DIR_NAMES or e.name.startswith("."):
                continue
            if e.is_dir():
                stack.append(e)
            elif e.is_file() and e.suffix.lower() in MUSIC_EXTS:
                yield e


def group_albums(root: Path, cancel: threading.Event | None = None,
                 progress: Callable[[int], None] | None = None) -> list[AlbumGroup]:
    """One AlbumGroup per folder, except disc-named subfolders (CD1, Disc 2,
    第2碟…) which merge into a single group under their parent.

    The parent's own loose audio files join the merged group as disc 1 —
    unless a disc folder numbered 1 exists, in which case the loose files
    stay a separate group under the parent.

    `progress(found)` reports the number of audio files found so far;
    setting `cancel` stops the walk (the groups returned are then partial)."""
    root = Path(root)
    by_folder: dict[Path, list[Path]] = {}
    found = 0
    for f in iter_music_files(root, cancel):
        by_folder.setdefault(f.parent, []).append(f)
        found += 1
        if progress and found % 200 == 0:
            progress(found)
    if progress:
        progress(found)

    merged: dict[Path, AlbumGroup] = {}
    standalone: dict[Path, list[Path]] = {}

    for folder, files in sorted(by_folder.items()):
        disc = disc_number_from_name(folder.name)
        if disc is not None and folder.parent != folder:
            group = merged.setdefault(folder.parent, AlbumGroup(folder=folder.parent, files=[]))
            group.files.extend(files)
            for f in files:
                group.disc_of[f] = disc
        else:
            standalone[folder] = files

    for group in merged.values():
        loose = standalone.pop(group.folder, [])
        if loose and not any(d == 1 for d in group.disc_of.values()):
            group.files.extend(loose)
            for f in loose:
                group.disc_of[f] = 1
        elif loose:
            standalone[group.folder] = loose
        group.files.sort()

    groups = list(merged.values())
    groups.extend(AlbumGroup(folder=folder, files=sorted(files))
                  for folder, files in standalone.items())
    groups.sort(key=lambda g: str(g.folder))
    return groups


def _parent_artist_hint(folder: Path, root: Path | None) -> str:
    """Infer an optional artist hint from `folder.parent` when using an
    `Artist/Album/` directory layout, ignoring generic root folder names."""
    parent = folder.parent
    if not parent or parent == folder:
        return ""
    if root is not None:
        try:
            if folder.resolve() == Path(root).resolve():
                return ""
        except OSError:
            pass
    name = (parent.name or "").strip()
    if not name or name.casefold() in _GENERIC_PARENT_NAMES or disc_number_from_name(name) is not None:
        return ""
    # Skip drive roots like "E:\" or "/"
    if len(name) <= 1 or name.endswith((":", "\\", "/")):
        return ""
    return name


def _dominant_artist(tagged: list[tuple[Path, dict]]) -> tuple[str, float]:
    """Return `(artist_name, share)` for the most frequent non-generic artist."""
    counts: Counter[str] = Counter()
    first_seen: dict[str, str] = {}
    total_with_artist = 0
    for _path, tags in tagged:
        raw = (tags.get("albumartist") or tags.get("artist") or "").strip()
        if not raw:
            continue
        low = raw.casefold()
        if low in _GENERIC_ARTISTS:
            continue
        total_with_artist += 1
        counts[low] += 1
        first_seen.setdefault(low, raw)
    if not counts or not total_with_artist:
        return "", 0.0
    top_key, top_count = counts.most_common(1)[0]
    return first_seen[top_key], top_count / total_with_artist


def expand_album_groups(groups: list[AlbumGroup], root: Path | None = None,
                        cancel: threading.Event | None = None,
                        progress: Callable[[int, int], None] | None = None) -> list[AlbumGroup]:
    """Inspect each folder's tags to handle flat artist folders gracefully:
    - Multiple distinct multi-track albums in one folder → split into per-album
      groups (plus an `artist_singles` group for remaining loose tracks).
    - Single-artist folder of scattered singles/different albums → mark as
      `kind="artist_singles"` for artist-catalog batch matching.
    - Standard single-album folders → unchanged (with optional parent artist hint).

    Reading tags is the slow part on a network share: `progress(done, total)`
    counts files as their folders are handled, and setting `cancel` stops
    early (the groups returned are then partial).
    """
    expanded: list[AlbumGroup] = []
    total_files = sum(len(g.files) for g in groups)
    done_files = 0
    for group in groups:
        if cancel is not None and cancel.is_set():
            break
        if progress:
            progress(done_files, total_files)
        done_files += len(group.files)
        if group.kind != "album" or group.disc_of or len(group.files) < 2:
            if not group.artist_hint:
                hint = _parent_artist_hint(group.folder, root)
                if hint:
                    group = AlbumGroup(
                        folder=group.folder,
                        files=list(group.files),
                        disc_of=dict(group.disc_of),
                        kind=group.kind,
                        label=group.label,
                        artist_hint=hint,
                    )
            expanded.append(group)
            continue

        tagged = [(f, read_audio(f) or {}) for f in sorted(group.files)]
        by_album: dict[str, list[Path]] = {}
        album_display: dict[str, str] = {}
        no_album: list[Path] = []
        for path, tags in tagged:
            alb = (tags.get("album") or "").strip()
            if alb:
                key = alb.casefold()
                by_album.setdefault(key, []).append(path)
                album_display.setdefault(key, alb)
            else:
                no_album.append(path)

        dom_artist, artist_share = _dominant_artist(tagged)
        hint = group.artist_hint or dom_artist or _parent_artist_hint(group.folder, root)

        # Case 1: Flat folder containing >= 2 multi-track albums.
        multi_albums = [k for k, fs in by_album.items() if len(fs) >= 2]
        if len(multi_albums) >= 2:
            for key in sorted(multi_albums, key=lambda k: album_display[k].casefold()):
                sub_files = sorted(by_album[key])
                expanded.append(AlbumGroup(
                    folder=group.folder,
                    files=sub_files,
                    kind="album",
                    label=album_display[key],
                    artist_hint=hint,
                ))
            loose: list[Path] = list(no_album)
            for _key, fs in by_album.items():
                if len(fs) == 1:
                    loose.extend(fs)
            if loose:
                expanded.append(AlbumGroup(
                    folder=group.folder,
                    files=sorted(loose),
                    kind="artist_singles" if (dom_artist and artist_share >= 0.6) else "album",
                    label=tr("单曲"),
                    artist_hint=hint,
                ))
            continue

        # Case 2: Single-artist singles / greatest-hits flat folder:
        # multiple distinct albums where no single album dominates the folder.
        max_album_size = max((len(fs) for fs in by_album.values()), default=0)
        distinct_albums = len(by_album)
        is_scattered_albums = (
            (distinct_albums >= 3 and max_album_size < len(group.files) * 0.5)
            or (distinct_albums >= 2 and max_album_size == 1)
        )
        if is_scattered_albums and dom_artist and artist_share >= 0.6:
            expanded.append(AlbumGroup(
                folder=group.folder,
                files=sorted(group.files),
                kind="artist_singles",
                label="",
                artist_hint=dom_artist,
            ))
            continue

        # Case 3: Standard single album.
        parent_hint = group.artist_hint or _parent_artist_hint(group.folder, root)
        if parent_hint and not group.artist_hint:
            expanded.append(AlbumGroup(
                folder=group.folder,
                files=list(group.files),
                disc_of=dict(group.disc_of),
                kind=group.kind,
                label=group.label,
                artist_hint=parent_hint,
            ))
        else:
            expanded.append(group)
    return expanded
