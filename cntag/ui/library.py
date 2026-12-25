"""Library card: folder selection, scanning, album list."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from ..i18n import tr
from ..library import expand_album_groups, group_albums
from ..models import AlbumGroup
from ..scanner import scan_album
from ..session import files_signature, is_current, plan_incremental
from ..tags import clear_read_cache
from .common import DANGER, MUTED, SUCCESS


def filter_names() -> list[str]:
    return [tr("全部"), tr("待确认"), tr("未匹配"), tr("已匹配"), tr("出错"), tr("已应用"), tr("待重试")]


FILTER_STATUSES = (None, "needs_confirm", "unmatched", "matched", "error", "applied", "retry")


def status_label(status: str) -> str:
    return {
        "matched": tr("✓ 已匹配"),
        "needs_confirm": tr("? 待确认"),
        "unmatched": tr("— 未匹配"),
        "error": tr("! 出错"),
        "applied": tr("● 已应用"),
        "retry": tr("↻ 待重试"),
    }.get(status, status)


class LibraryMixin:
    def _build_library_card(self, parent) -> None:
        ttk.Label(parent, text=tr("音乐库"), style="Title.Card.TLabel").pack(
            anchor="w", pady=(0, self._px(10)))

        self.choose_button = ttk.Button(parent, text=tr("选择文件夹…"),
                                        command=self._choose_folder)
        self.choose_button.pack(anchor="w")
        ttk.Label(parent, textvariable=self.library_var, style="Muted.Card.TLabel",
                  wraplength=self._px(330), justify="left").pack(
            anchor="w", pady=(self._px(6), self._px(10)))

        scan_row = ttk.Frame(parent, style="Card.TFrame")
        scan_row.pack(fill="x")
        self.scan_button = ttk.Button(scan_row, text=tr("开始扫描"),
                                      style="Accent.TButton", command=self._toggle_scan)
        self.scan_button.pack(side="left")
        # Progress widgets stay hidden while idle (created un-packed, so the
        # card doesn't jump when they appear); the count label remains after
        # a scan finishes to show the final "n / m" total.
        self.progress = ttk.Progressbar(scan_row, mode="determinate", length=self._px(120))
        self.album_count_var = tk.StringVar(value="")
        self.album_count_label = ttk.Label(scan_row, textvariable=self.album_count_var,
                                           style="Muted.Card.TLabel")

        filter_row = ttk.Frame(parent, style="Card.TFrame")
        filter_row.pack(fill="x", pady=(self._px(10), self._px(6)))
        self.filter_var = tk.StringVar(value=filter_names()[0])
        self.filter_combo = ttk.Combobox(filter_row, textvariable=self.filter_var,
                                         values=filter_names(), state="readonly",
                                         width=12)
        self.filter_combo.pack(side="left", padx=(0, self._px(6)))
        self.filter_combo.bind("<<ComboboxSelected>>", lambda _e: self._refilter_albums())
        ttk.Label(filter_row, text=tr("过滤"), style="Muted.Card.TLabel").pack(
            side="left", padx=(0, self._px(4)))
        self.library_filter_var = tk.StringVar()
        self.library_filter_entry = ttk.Entry(filter_row, textvariable=self.library_filter_var)
        self.library_filter_entry.pack(side="left", fill="x", expand=True)
        self.library_filter_var.trace_add("write", lambda *_a: self._refilter_albums())

        tree_frame = ttk.Frame(parent, style="Card.TFrame")
        tree_frame.pack(fill="both", expand=True)
        columns = ("status", "folder", "files", "match")
        self.album_tree = ttk.Treeview(tree_frame, columns=columns, show="headings",
                                       selectmode="browse")
        self.album_tree.heading("status", text=tr("状态"))
        self.album_tree.heading("folder", text=tr("文件夹"))
        self.album_tree.heading("files", text=tr("文件"))
        self.album_tree.heading("match", text=tr("匹配"))
        self.album_tree.column("status", width=self._px(76), stretch=False)
        self.album_tree.column("folder", width=self._px(170), stretch=False)
        self.album_tree.column("files", width=self._px(40), stretch=False, anchor="center")
        self.album_tree.column("match", width=self._px(160))
        self.album_tree.tag_configure("needs_confirm", foreground="#9A5B00")
        self.album_tree.tag_configure("unmatched", foreground=MUTED)
        self.album_tree.tag_configure("error", foreground=DANGER)
        self.album_tree.tag_configure("applied", foreground=SUCCESS)
        self.album_tree.tag_configure("retry", foreground="#9A5B00")
        scrollbar = ttk.Scrollbar(tree_frame, orient="vertical",
                                  command=self.album_tree.yview)
        self.album_tree.configure(yscrollcommand=scrollbar.set)
        self.album_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.album_tree.bind("<<TreeviewSelect>>", self._on_album_select)
        self._album_menu = tk.Menu(self.root, tearoff=0)
        self._album_menu.add_command(label=tr("打开所在文件夹"), command=self._open_selected_album_folder)
        self._album_menu.add_command(label=tr("重新扫描此专辑"), command=self._rescan_selected_album)
        self._album_menu.add_separator()
        self._album_menu.add_command(label=tr("按单曲 / 艺人目录匹配"), command=self._rescan_as_artist_singles)
        self._album_menu.add_command(label=tr("指定艺人批量匹配…"), command=self._rescan_with_custom_artist)
        self._album_menu.add_command(label=tr("按整张专辑重新匹配"), command=self._rescan_as_single_album)
        self._album_menu.add_separator()
        self._album_menu.add_command(label=tr("下一张待确认"), accelerator="F6",
                                     command=lambda: self._select_pending(1))
        self._album_menu.add_command(label=tr("上一张待确认"), accelerator="Shift+F6",
                                     command=lambda: self._select_pending(-1))
        right_click = "<Button-2>" if sys.platform == "darwin" else "<Button-3>"
        self.album_tree.bind(right_click, self._on_album_context_menu)

        self._scan_kept = 0
        # Restore last library path (display only; nothing scanned yet).
        saved = self.settings.get("library")
        if saved and Path(saved).is_dir():
            self.library_path = saved
            self.library_var.set(saved)
            self.root.after(150, self._restore_session)

    # ------------------------------------------------------------------ scan

    def _choose_folder(self) -> None:
        if self.scanning or self.applying:
            return
        initial = self.library_path or str(Path.home())
        folder = filedialog.askdirectory(parent=self.root, initialdir=initial,
                                         title=tr("选择音乐库文件夹"))
        if not folder:
            return
        if folder != self.library_path:
            # Another library: keep what was found in the old one, then show
            # what was found last time in the new one.
            self._save_session_now()
            self.albums = []
            self.selected_index = None
            self.album_tree.delete(*self.album_tree.get_children())
            self._clear_album_view()
            self.album_count_var.set("")
            self._update_apply_count()
        self.library_path = folder
        self.library_var.set(folder)
        self._save_settings()
        self._restore_session()

    def _toggle_scan(self) -> None:
        if self.scanning:
            if self.scan_cancel is not None:
                self.scan_cancel.set()
            return
        self._request_scan()

    def _request_scan(self) -> None:
        """Start a scan on the user's request. With results already on screen
        the user chooses between scanning only what is new, changed or still
        unmatched (keeping every confirmation and edit) and starting over."""
        if self.scanning or self.applying:
            return
        incremental = False
        if self.albums:
            choice = messagebox.askyesnocancel(
                tr("重新扫描"),
                tr("已有 {0} 张专辑的扫描结果。\n\n"
                   "“是”：只扫描新增、有变动和尚未匹配的文件夹，保留已有的结果、确认和编辑。\n"
                   "“否”：全部重新扫描，已有的结果会被丢弃。", len(self.albums)),
                parent=self.root)
            if choice is None:
                return
            incremental = choice
        self._start_scan(incremental=incremental)

    def _start_scan(self, incremental: bool = False) -> None:
        if self.scanning or self.applying:
            return
        if not self.library_path or not Path(self.library_path).is_dir():
            self._choose_folder()
            if not self.library_path:
                return
        previous = list(self.albums) if incremental else []
        self._scan_previous = previous
        if not incremental:
            clear_read_cache()
        self.scanning = True
        self.scan_cancel = threading.Event()
        self.albums = []
        self.selected_index = None
        self.album_tree.delete(*self.album_tree.get_children())
        self._clear_album_view()
        self.progress.configure(value=0, maximum=1)
        self.progress.pack(side="left", padx=(self._px(10), self._px(6)),
                           fill="x", expand=True)
        self.album_count_var.set("")
        self.album_count_label.pack(side="left")
        self.scan_button.configure(text=tr("取消扫描"))
        self._set_options_state()
        self._update_apply_count()
        self._scan_kept = 0

        root = Path(self.library_path)
        opts = self.scan_options()
        cancel = self.scan_cancel
        last_post = [0.0]

        def report(message: str, done: int = 0, total: int = 0, force: bool = False) -> None:
            # Thousands of files go by per second on a local disk; a few
            # updates a second are plenty.
            now = time.monotonic()
            if force or now - last_post[0] >= 0.15:
                last_post[0] = now
                self._post(lambda: self._set_scan_preparing(message, done, total))

        def log(message: str) -> None:
            self._post(lambda m=message: self.status_var.set(m))

        def work():
            folders = group_albums(
                root, cancel=cancel,
                progress=lambda found: report(tr("正在查找音频文件… 已找到 {0} 个", found)))
            if cancel.is_set():
                return True
            plan = plan_incremental(folders, previous) if previous else list(folders)
            to_read = [item for item in plan if isinstance(item, AlbumGroup)]
            expanded: dict[str, list[AlbumGroup]] = {}
            for group in expand_album_groups(
                    to_read, root=root, cancel=cancel,
                    progress=lambda done, total: report(
                        tr("正在读取标签… {0} / {1} 个文件", done, total), done, total)):
                expanded.setdefault(str(group.folder), []).append(group)
            work_items: list = []
            for item in plan:
                if isinstance(item, AlbumGroup):
                    work_items.extend(expanded.get(str(item.folder), []))
                else:
                    work_items.append(item)
            self._post(lambda: self._set_scan_total(len(work_items)))

            for item in work_items:
                if isinstance(item, AlbumGroup):
                    if cancel.is_set():
                        continue  # keep going: results kept from before are still handed back
                    result = scan_album(item, opts, log=log, cancel=cancel)
                    if cancel.is_set() and result.status == "unmatched" and not result.rows:
                        continue  # interrupted mid-album, not a real "unmatched"
                    result.signature = files_signature(item.files)
                    self._post(lambda r=result: self._on_album_scanned(r))
                else:
                    self._post(lambda r=item: self._on_album_scanned(r, kept=True))
            return True

        self._run_async(
            work,
            lambda _r: self._finish_scan(),
            lambda exc: self._scan_failed(exc),
        )

    def _set_scan_preparing(self, message: str, done: int, total: int) -> None:
        if not self.scanning:
            return
        self.status_var.set(message)
        if total:
            self.progress.configure(maximum=total, value=done)

    def _set_scan_total(self, total: int) -> None:
        self.progress.configure(maximum=max(total, 1), value=0)

    def _on_album_scanned(self, result, kept: bool = False) -> None:
        self.albums.append(result)
        if kept:
            self._scan_kept += 1
        if self._album_visible(result):
            self._insert_album_row(len(self.albums) - 1)
        done = len(self.albums)
        self.progress.configure(value=done)
        total = int(self.progress["maximum"])
        self.album_count_var.set(tr("{0} / {1} 张专辑", done, total))
        self._update_apply_count()

    def _finish_scan(self, failed: bool = False) -> None:
        canceled = bool(self.scan_cancel and self.scan_cancel.is_set())
        if canceled or failed:
            # Results from before an incremental scan that it never got to
            # are still good, as long as their files haven't changed.
            unreached = [r for r in self._results_to_save()[len(self.albums):] if is_current(r)]
            if unreached:
                self.albums.extend(unreached)
                self._refilter_albums()
        self._scan_previous = []
        self.scanning = False
        self.progress.pack_forget()
        self.scan_button.configure(text=tr("开始扫描"))
        self._set_options_state()
        self._set_apply_state()
        total = len(self.albums)
        kept = self._scan_kept
        if canceled:
            self.status_var.set(tr("扫描已取消（已有 {0} 张专辑的结果）", total))
        else:
            counts = self.workspace.counts()
            confirm = counts["needs_confirm"]
            summary = tr("扫描完成：共 {0} 张专辑（已匹配 {1}，待确认 {2}，未匹配 {3}，出错 {4}）",
                         total, counts["matched"], confirm, counts["unmatched"], counts["error"])
            if kept:
                summary += tr("，其中 {0} 张沿用上次结果", kept)
            retry = counts["retry"]
            if retry:
                summary += tr("；{0} 张因曲库暂时无法访问没查全，再次扫描并选“是”会重试它们", retry)
            if confirm:
                summary += tr("。按 F6 逐张处理待确认的专辑")
            self.status_var.set(summary)
        self._mark_session_dirty()
        self._save_session_async()

    def _scan_failed(self, exc) -> None:
        self._finish_scan(failed=True)
        self.status_var.set(tr("扫描出错：{0}", exc))

    # ------------------------------------------------------------- album list

    def _album_status(self, result) -> str:
        return self.workspace.status_of(result)

    def _album_visible(self, result) -> bool:
        try:
            index = filter_names().index(self.filter_var.get())
        except ValueError:
            index = 0
        return self.workspace.is_visible(result, FILTER_STATUSES[index], self.library_filter_var.get())

    def _target_folder_name(self, result) -> str:
        return self.workspace.target_folder_name(result)

    def _album_row_values(self, result):
        try:
            folder = os.path.relpath(result.group.folder, self.library_path)
        except (ValueError, TypeError):
            folder = str(result.group.folder)
        if folder == ".":
            folder = Path(self.library_path).name or str(result.group.folder)
        if getattr(result.group, "label", ""):
            folder = f"{folder} · {result.group.label}"
        elif self.rename_folder_var.get():
            new_folder = self._target_folder_name(result)
            if new_folder:
                folder = f"{folder} → {new_folder}"
        match = ""
        if result.chosen is not None:
            match = f"{result.chosen.artist} / {result.chosen.name}"
        elif getattr(result.group, "kind", "album") == "artist_singles":
            matched = sum(1 for r in result.rows if r.external_id)
            artist_disp = (
                next((r.get("new_artist") for r in result.rows if r.get("new_artist")), "")
                or getattr(result.group, "artist_hint", "")
            )
            if artist_disp:
                match = tr("单曲：{0}（{1}/{2}）", artist_disp, matched, len(result.group.files))
            else:
                match = tr("单曲批量（{0}/{1}）", matched, len(result.group.files))
        elif result.status == "error" and result.error:
            match = result.error
        return (status_label(self._album_status(result)), folder,
                len(result.group.files), match)

    def _insert_album_row(self, index: int) -> None:
        result = self.albums[index]
        self.album_tree.insert("", "end", iid=str(index),
                               values=self._album_row_values(result),
                               tags=(self._album_status(result),))

    def _refresh_album_row(self, index: int) -> None:
        iid = str(index)
        if self.album_tree.exists(iid):
            result = self.albums[index]
            self.album_tree.item(iid, values=self._album_row_values(result),
                                 tags=(self._album_status(result),))

    def _refilter_albums(self) -> None:
        selected = str(self.selected_index) if self.selected_index is not None else None
        self.album_tree.delete(*self.album_tree.get_children())
        for index, result in enumerate(self.albums):
            if self._album_visible(result):
                self._insert_album_row(index)
        if selected and self.album_tree.exists(selected):
            self.album_tree.selection_set(selected)

    def _select_pending(self, step: int = 1, announce: bool = True) -> bool:
        """Select the next (`step=1`) or previous (`step=-1`) listed album that
        still waits for confirmation, wrapping around. Returns False when
        none is left."""
        listed = [int(iid) for iid in self.album_tree.get_children()]
        index = self.workspace.pending_after(listed, step)
        if index is None:
            if announce:
                self.status_var.set(tr("列表里没有其他待确认的专辑了"))
            return False
        iid = str(index)
        self.album_tree.selection_set(iid)
        self.album_tree.focus(iid)
        self.album_tree.see(iid)
        self._on_album_select(None)
        return True

    def _on_album_context_menu(self, event) -> None:
        iid = self.album_tree.identify_row(event.y)
        if not iid:
            return
        self.album_tree.selection_set(iid)
        self._on_album_select(None)
        busy = self.scanning or self.applying
        state = "disabled" if busy else "normal"
        for menu_index in (1, 3, 4, 5):
            self._album_menu.entryconfigure(menu_index, state=state)
        try:
            self._album_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._album_menu.grab_release()

    def _open_selected_album_folder(self) -> None:
        if self.selected_index is None or self.selected_index >= len(self.albums):
            return
        folder = self.albums[self.selected_index].group.folder
        try:
            if sys.platform == "win32":
                os.startfile(str(folder))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except OSError as exc:
            self.status_var.set(tr("无法打开文件夹：{0}", exc))

    def _rescan_selected_album(self, group_override: AlbumGroup | None = None) -> None:
        if self.scanning or self.applying:
            return
        if self.selected_index is None or self.selected_index >= len(self.albums):
            return
        index = self.selected_index
        original_group = self.albums[index].group
        target_group = group_override or original_group
        opts = self.scan_options()
        self.status_var.set(tr("正在重新扫描：{0}", target_group.folder.name))

        def work():
            def log(message: str) -> None:
                self._post(lambda m=message: self.status_var.set(m))

            result = scan_album(target_group, opts, log=log)
            result.signature = files_signature(target_group.files)
            return result

        def done(new_result):
            if index >= len(self.albums) or self.albums[index].group is not original_group:
                return
            self.albums[index] = new_result
            self._refresh_album_row(index)
            if self.selected_index == index:
                self._show_album(new_result)
            self._update_apply_count()
            self.status_var.set(tr("重新扫描完成：{0}", target_group.folder.name))

        self._run_async(work, done,
                        lambda exc: self.status_var.set(tr("扫描出错：{0}", exc)))

    def _rescan_as_artist_singles(self) -> None:
        if self.selected_index is None or self.selected_index >= len(self.albums):
            return
        group = self.albums[self.selected_index].group
        override = AlbumGroup(
            folder=group.folder,
            files=list(group.files),
            disc_of=dict(group.disc_of),
            kind="artist_singles",
            label=group.label,
            artist_hint=group.artist_hint,
        )
        self._rescan_selected_album(group_override=override)

    def _rescan_with_custom_artist(self) -> None:
        if self.scanning or self.applying:
            return
        if self.selected_index is None or self.selected_index >= len(self.albums):
            return
        result = self.albums[self.selected_index]
        group = result.group
        initial = group.artist_hint
        if not initial and result.rows:
            first = result.rows[0]
            initial = first.get("old_albumartist") or first.get("old_artist") or ""
        artist = simpledialog.askstring(
            tr("指定艺人"),
            tr("输入该文件夹的艺人名称（中文或英文）："),
            initialvalue=initial or group.folder.name,
            parent=self.root,
        )
        if not artist or not artist.strip():
            return
        override = AlbumGroup(
            folder=group.folder,
            files=list(group.files),
            disc_of=dict(group.disc_of),
            kind="artist_singles",
            label=group.label,
            artist_hint=artist.strip(),
        )
        self._rescan_selected_album(group_override=override)

    def _rescan_as_single_album(self) -> None:
        if self.selected_index is None or self.selected_index >= len(self.albums):
            return
        group = self.albums[self.selected_index].group
        override = AlbumGroup(
            folder=group.folder,
            files=list(group.files),
            disc_of=dict(group.disc_of),
            kind="album",
            label=group.label,
            artist_hint=group.artist_hint,
        )
        self._rescan_selected_album(group_override=override)

    def _on_album_select(self, _event) -> None:
        selection = self.album_tree.selection()
        if not selection:
            return
        index = int(selection[0])
        result = self.albums[index]
        if index == self.selected_index and result is self._current_result:
            # Tk repeats the event whenever the selection is set again, even to
            # the same album (refiltering on each key in the filter box, F6).
            # Showing it again would throw away the candidate preview on screen.
            return
        self.selected_index = index
        match = ""
        if result.chosen is not None:
            match = f" · {result.chosen.artist} / {result.chosen.name}"
        elif result.status == "error" and result.error:
            match = " · " + tr("扫描出错：{0}", result.error)
        self.status_var.set(f"{result.group.folder}{match}")
        self._show_album(result)
