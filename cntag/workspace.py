"""The albums of the open library and what has been decided about them.

Everything about the result list that doesn't need a window lives here, so
it can be tested without Tk: which rows are checked, what an album's status
is, which folders may be renamed, what an apply or an undo did to the
results. The UI mixins keep the widgets and delegate to this.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from .history import rebase_path
from .matching import row_has_changes
from .models import AlbumResult, Row
from .tags import sanitize_filename
from .textutil import has_cjk


class Workspace:
    def __init__(self) -> None:
        self.library_path = ""
        self.albums: list[AlbumResult] = []
        self.selected_index: int | None = None
        self.scanning = False
        self.applying = False

    @property
    def busy(self) -> bool:
        return self.scanning or self.applying

    # ---------------------------------------------------------------- queries

    def checked_rows(self) -> list[Row]:
        return [row for result in self.albums for row in result.rows if row.apply]

    def apply_targets(self) -> list[AlbumResult]:
        """Albums with at least one checked row."""
        return [result for result in self.albums if any(row.apply for row in result.rows)]

    @staticmethod
    def status_of(result: AlbumResult) -> str:
        """Status as shown in the list: "applied" once written, "retry" for an
        album nothing was found for because a catalog couldn't be asked."""
        if result.applied:
            return "applied"
        if result.incomplete and result.status == "unmatched":
            return "retry"
        return result.status

    @staticmethod
    def is_visible(result: AlbumResult, wanted: str | None, query: str = "") -> bool:
        """Does `result` pass the status filter (`None` = all) and the text filter?"""
        if wanted == "applied":
            if not result.applied:
                return False
        elif wanted == "retry":
            if not result.incomplete or result.applied:
                return False
        elif wanted is not None:
            if (result.status if not result.applied else "matched") != wanted:
                return False
        query = query.strip().casefold()
        if query:
            haystack = [str(result.group.folder)]
            if result.chosen is not None:
                haystack.extend([result.chosen.name, result.chosen.artist])
            if not any(query in (part or "").casefold() for part in haystack):
                return False
        return True

    def counts(self) -> dict[str, int]:
        out = {"matched": 0, "needs_confirm": 0, "unmatched": 0, "error": 0, "retry": 0}
        for result in self.albums:
            if result.status in out:
                out[result.status] += 1
            if result.incomplete and not result.applied:
                out["retry"] += 1
        return out

    def is_pending(self, index: int) -> bool:
        result = self.albums[index]
        return result.status == "needs_confirm" and not result.applied

    def pending_after(self, listed: list[int], step: int = 1) -> int | None:
        """Index of the next (`step=1`) or previous (`step=-1`) album among
        `listed` (indices in display order) that waits for confirmation,
        starting from the selected one and wrapping around; None when no
        other is left."""
        pending = {i for i in listed if self.is_pending(i) and i != self.selected_index}
        if not pending:
            return None
        if self.selected_index in listed:
            start = listed.index(self.selected_index)
        else:
            start = -1 if step > 0 else len(listed)
        for offset in range(1, len(listed) + 1):
            index = listed[(start + step * offset) % len(listed)]
            if index in pending:
                return index
        return None

    def target_folder_name(self, result: AlbumResult) -> str:
        """Proposed new album folder name for a single-album group, or '' when
        the folder must not be renamed (library root, split multi-album folder,
        artist-singles folder, or unchanged name)."""
        group = result.group
        if group.kind != "album" or group.label:
            return ""
        if self.library_path:
            try:
                if group.folder.resolve() == Path(self.library_path).resolve():
                    return ""
            except OSError:
                if str(group.folder) == str(self.library_path):
                    return ""
        # Pick the target album name from checked rows first, else chosen candidate.
        album_names = [row.new_album.strip() for row in result.rows
                       if row.apply and row.new_album.strip()]
        if not album_names and result.chosen is not None and result.chosen.name:
            if any(row.apply for row in result.rows):
                album_names = [result.chosen.name.strip()]
        if not album_names or len({name.casefold() for name in album_names}) != 1:
            return ""
        safe = sanitize_filename(album_names[0])
        if not safe or safe == group.folder.name:
            return ""
        return safe

    def folder_renames(self, targets: list[AlbumResult]) -> dict[Path, str]:
        """Folders to rename when applying `targets`. None while a scan runs:
        which folders hold more than one album isn't known until it is
        through, and it may be reading from them right now."""
        if self.scanning:
            return {}
        shared: dict[str, int] = {}
        for result in self.albums:
            key = str(result.group.folder)
            shared[key] = shared.get(key, 0) + 1
        renames: dict[Path, str] = {}
        for result in targets:
            if shared.get(str(result.group.folder), 0) > 1:
                continue
            name = self.target_folder_name(result)
            if name:
                renames[result.group.folder] = name
        return renames

    # ---------------------------------------------------------------- changes

    @staticmethod
    def passes_threshold(row: Row, threshold: float) -> bool:
        """Whether the row is checked automatically at `threshold`: confident
        enough, proposing Chinese, and changing something in the file."""
        return bool(row.confidence >= threshold
                    and (has_cjk(row.new_title) or has_cjk(row.new_artist))
                    and row_has_changes(row))

    def recheck_threshold(self, threshold: float) -> int:
        """Apply a changed threshold to every album that was matched
        automatically: rows the user hasn't checked, unchecked or edited by
        hand are re-ticked against it. Albums waiting for confirmation and
        albums already applied are left alone. Returns the rows that changed."""
        changed = 0
        for result in self.albums:
            if result.status != "matched" or result.applied:
                continue
            for row in result.rows:
                if row.manual:
                    continue
                value = self.passes_threshold(row, threshold)
                if row.apply != value:
                    row.apply = value
                    changed += 1
        return changed

    def follow_folder_moves(self, moved_folders: dict[str, str]) -> None:
        """Update every group and row path after album folders were renamed."""
        moves = [(Path(old), Path(new)) for old, new in moved_folders.items()]
        for result in self.albums:
            group = result.group
            for old_dir, new_dir in moves:
                group.folder = Path(rebase_path(str(group.folder), old_dir, new_dir))
                group.files = [Path(rebase_path(str(f), old_dir, new_dir)) for f in group.files]
                if group.disc_of:
                    group.disc_of = {
                        Path(rebase_path(str(f), old_dir, new_dir)): d
                        for f, d in group.disc_of.items()
                    }
                for row in result.rows:
                    row.file = rebase_path(row.file, old_dir, new_dir)

    @staticmethod
    def _follow_file_moves(result: AlbumResult, targets: dict[Path, Path]) -> None:
        """Keep the group's file list in step with renames (`targets`: old
        path → new path), so rescanning the album or checking it against the
        saved session looks at real files."""
        group = result.group
        if not any(f in targets for f in group.files):
            return
        if group.disc_of:
            group.disc_of = {targets.get(f, f): d for f, d in group.disc_of.items()}
        group.files = [targets.get(f, f) for f in group.files]

    def record_apply(self, report, reread: Callable[[Row], None]) -> None:
        """Bring the results in line with what an apply did (`report` is a
        history.ApplyReport): rows follow their renamed files and folders,
        written rows are refreshed from disk through `reread`, and their
        albums are marked applied."""
        moved = report.moved
        moved_folders = getattr(report, "moved_folders", {}) or {}
        succeeded = getattr(report, "succeeded", None)
        failed_paths = {name for name, _err in report.failures}
        move_targets = {Path(old): Path(new) for old, new in moved.items()}
        for result in self.albums:
            touched = False
            for row in result.rows:
                file_path = row.file
                was_written = (
                    file_path in succeeded
                    if succeeded is not None
                    else bool(row.apply) and file_path not in failed_paths
                )
                if file_path in moved:
                    row.file = moved[file_path]
                else:
                    for old_dir, new_dir in moved_folders.items():
                        row.file = rebase_path(row.file, Path(old_dir), Path(new_dir))
                if was_written:
                    touched = True
                    reread(row)
            self._follow_file_moves(result, move_targets)
            if touched:
                result.applied = True
                result.signature = ""   # the files changed; refreshed at the next save
        self.follow_folder_moves(moved_folders)

    def record_undo(self, report, reread: Callable[[Row], None]) -> None:
        """Bring the results in line with what an undo did: paths go back,
        restored rows are refreshed from disk, and their albums are no longer
        applied. Their proposals were cleared when they were applied, so the
        albums are marked stale for the next incremental scan."""
        moved = report.moved
        moved_folders = getattr(report, "moved_folders", {}) or {}
        succeeded = getattr(report, "succeeded", set())
        move_targets = {Path(old): Path(new) for old, new in moved.items()}
        # `moved` is keyed by where a file was before its folder was renamed
        # back; the groups have already followed the folder by the time they
        # are looked up.
        for cur_dir, orig_dir in moved_folders.items():
            for old, new in moved.items():
                move_targets[Path(rebase_path(old, Path(cur_dir), Path(orig_dir)))] = Path(new)
        self.follow_folder_moves(moved_folders)
        for result in self.albums:
            touched = False
            for row in result.rows:
                # Check both the current path and the one before the folder moved back.
                key = row.file
                if key not in moved and key not in succeeded:
                    for old_dir, new_dir in moved_folders.items():
                        alt = rebase_path(row.file, Path(new_dir), Path(old_dir))
                        if alt in moved or alt in succeeded:
                            key = alt
                            break
                if key in moved:
                    row.file = moved[key]
                if key in moved or key in succeeded:
                    reread(row)
                    touched = True
            self._follow_file_moves(result, move_targets)
            if touched or str(result.group.folder) in moved_folders.values():
                result.applied = False
                result.signature = ""
            if touched:
                result.stale = True
