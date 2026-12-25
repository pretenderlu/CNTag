"""Scan session persistence: restore the last results for a library, keep them saved."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path

from ..i18n import tr
from ..session import load_session, snapshot_result, write_session

AUTOSAVE_MS = 20000


class SessionMixin:
    def _init_session(self) -> None:
        self._session_dirty = False
        self._session_saving = False
        self._scan_previous: list = []   # results an incremental scan started from
        self._autosave_after_id = self.root.after(AUTOSAVE_MS, self._autosave_tick)

    def _results_to_save(self) -> list:
        """The results on screen plus, while an incremental scan is still
        handing results back, the ones from before it that it hasn't reached
        yet: a save in the middle of the scan (the autosave, quitting) must
        not drop them. Saved results whose files changed since are dropped
        when the session is loaded."""
        results = list(self.albums)
        if self.scanning and self._scan_previous:
            reached = {str(r.group.folder) for r in results}
            results.extend(r for r in self._scan_previous if str(r.group.folder) not in reached)
        return results

    def _mark_session_dirty(self) -> None:
        self._session_dirty = True

    def _autosave_tick(self) -> None:
        self._autosave_after_id = None
        if self._session_dirty and not self.applying:
            self._save_session_async()
        try:
            if self.root.winfo_exists():
                self._autosave_after_id = self.root.after(AUTOSAVE_MS, self._autosave_tick)
        except tk.TclError:
            pass

    def _save_session_async(self) -> None:
        """Write the current results in the background. Nothing is written
        while there are no results, so an interrupted scan can't wipe the
        saved session."""
        results = self._results_to_save()
        if self._session_saving or not self.library_path or not results:
            return
        library = Path(self.library_path)
        snapshots = [snapshot_result(result) for result in results]
        self._session_dirty = False
        self._session_saving = True

        def done(signatures):
            self._session_saving = False
            for result, signature in zip(results, signatures, strict=True):
                if not result.signature:
                    result.signature = signature

        def failed(_exc):
            self._session_saving = False
            self._session_dirty = True

        self._run_async(lambda: write_session(library, snapshots), done, failed)

    def _save_session_now(self) -> None:
        """Synchronous save for shutdown."""
        results = self._results_to_save()
        if not self._session_dirty or not self.library_path or not results:
            return
        try:
            write_session(Path(self.library_path), [snapshot_result(r) for r in results])
            self._session_dirty = False
        except OSError:
            pass

    def _restore_session(self) -> None:
        """Bring back what the last scan of this library found, minus any
        folder whose files changed since."""
        if self.scanning or self.applying or not self.library_path:
            return
        library = self.library_path

        def done(results):
            if self.library_path != library or self.scanning or self.albums or not results:
                return
            self.albums = results
            self.selected_index = None
            self._refilter_albums()
            self._update_apply_count()
            self._session_dirty = False
            pending = sum(1 for r in results if r.status == "needs_confirm" and not r.applied)
            self.album_count_var.set(tr("{0} 张专辑", len(results)))
            self.album_count_label.pack(side="left", padx=(self._px(10), 0))
            self.status_var.set(tr("已恢复上次的扫描结果：{0} 张专辑，其中 {1} 张待确认", len(results), pending))

        self._run_async(lambda: load_session(Path(library)), done, lambda _exc: None)
