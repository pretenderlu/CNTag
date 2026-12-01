"""Apply & undo: writes tags in place with a retryable undo log."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from ..history import apply_rows, list_history, undo
from ..i18n import tr
from ..tags import NUMBER_FIELDS, TAG_FIELDS, read_tags
from .common import CARD


class ApplyMixin:
    def _build_apply_bar(self, parent) -> None:
        self.undo_button = ttk.Button(parent, text=tr("撤销…"),
                                      command=self._open_history)
        self.undo_button.pack(side="right", padx=(self._px(6), 0))
        self.apply_var = tk.StringVar(value=tr("应用到 {0} 个文件", 0))
        self.apply_button = ttk.Button(parent, textvariable=self.apply_var,
                                       style="Accent.TButton", command=self._apply)
        self.apply_button.pack(side="right")
        self._advance_after_apply = False

    # ------------------------------------------------------------- counting

    def _checked_rows(self):
        return self.workspace.checked_rows()

    def _update_apply_count(self) -> None:
        self.apply_var.set(tr("应用到 {0} 个文件", len(self._checked_rows())))
        self._set_apply_state()
        self._mark_session_dirty()   # nearly every change to the results passes through here

    def _set_apply_state(self) -> None:
        busy = self.scanning or self.applying
        self.apply_button.configure(state="disabled" if busy else "normal")
        self.undo_button.configure(state="disabled" if busy else "normal")
        self.scan_button.configure(state="disabled" if self.applying else "normal")
        # One album can be applied while the scan goes on: a cold scan of a
        # large library takes hours, and its finished albums don't depend
        # on the rest.
        current = self._compare_result
        has_current = bool(current and any(r.apply for r in current.rows))
        self.apply_album_button.configure(
            state="normal" if (has_current and not self.applying) else "disabled")

    # ----------------------------------------------------------------- apply

    def _apply(self) -> None:
        if self.scanning or self.applying:
            return
        targets = self.workspace.apply_targets()
        rows = [row for result in targets for row in result.rows if row.apply]
        self._apply_selected_rows(rows, targets)

    def _apply_current_album(self) -> None:
        if self.applying:
            return
        current = self._compare_result
        if current is None:
            return
        rows = [r for r in current.rows if r.apply]
        self._apply_selected_rows(rows, [current] if rows else [], single_album=True)

    def _collect_folder_renames(self, targets: list) -> dict[Path, str]:
        if not self.rename_folder_var.get():
            return {}
        return self.workspace.folder_renames(targets)

    def _apply_selected_rows(self, rows: list[dict], targets: list, single_album: bool = False) -> None:
        if not rows:
            messagebox.showinfo(tr("应用更改"), tr("没有选中的行。"), parent=self.root)
            return
        rename_files = bool(self.rename_var.get())
        folder_renames = self._collect_folder_renames(targets)
        rename_folders = bool(folder_renames)
        if rename_files and rename_folders:
            rename_note = tr("同时重命名文件和文件夹。")
        elif rename_files:
            rename_note = tr("同时会重命名文件。")
        elif rename_folders:
            rename_note = tr("同时会重命名专辑文件夹。")
        else:
            rename_note = tr("不会重命名文件。")
        if self.scanning and self.rename_folder_var.get():
            rename_note += tr("扫描进行中，这次不重命名文件夹。")
        message = tr("将写入 {0} 个文件，涉及 {1} 张专辑。{2}\n\n是否继续？",
                     len(rows), len(targets), rename_note)
        if not messagebox.askyesno(tr("应用更改"), message, parent=self.root):
            return
        self.applying = True
        self._advance_after_apply = single_album
        self._set_options_state()
        self._set_apply_state()

        def work():
            if folder_renames:
                return apply_rows(rows, rename=rename_files, folder_renames=folder_renames)
            return apply_rows(rows, rename=rename_files)

        self._run_async(work, self._finish_apply,
                        lambda exc: self._apply_failed(exc))

    def _finish_apply(self, report) -> None:
        self.applying = False
        self.workspace.record_apply(report, self._reread_row)
        if self.selected_index is not None and self.selected_index < len(self.albums):
            self._show_album(self.albums[self.selected_index])
        self._refilter_albums()
        self._set_options_state()
        self._set_apply_state()
        self._update_apply_count()
        folders_renamed = getattr(report, "folders_renamed", 0)
        if folders_renamed:
            summary = tr("已写入 {0} 个文件，跳过 {1} 个，重命名 {2} 个文件、{3} 个文件夹。",
                         report.ok, report.skipped, report.renamed, folders_renamed)
        else:
            summary = tr("已写入 {0} 个文件，跳过 {1} 个，重命名 {2} 个。",
                         report.ok, report.skipped, report.renamed)
        advance = self._advance_after_apply
        self._advance_after_apply = False
        if report.failures:
            failures = "\n".join(f"· {name}：{err}" for name, err in report.failures[:10])
            summary += "\n\n" + tr("失败：\n{0}", failures)
            messagebox.showwarning(tr("应用结果"), summary, parent=self.root)
        elif advance:
            # Working through albums one by one: report in the status bar and
            # move on to the next one waiting, instead of a dialog per album.
            self.status_var.set(summary)
            self._select_pending(1, announce=False)
        else:
            messagebox.showinfo(tr("应用结果"), summary, parent=self.root)

    def _apply_failed(self, exc) -> None:
        self.applying = False
        self._set_options_state()
        self._set_apply_state()
        messagebox.showerror(tr("应用失败"), str(exc), parent=self.root)

    def _reread_row(self, row: dict) -> None:
        """After a write, refresh the row's old_* values from disk and clear
        new_* + apply so the table shows the new baseline."""
        try:
            tags = read_tags(Path(row.file)) or {}
        except Exception:
            tags = {}
        for f in TAG_FIELDS + NUMBER_FIELDS:
            row[f"old_{f}"] = tags.get(f, "")
            row[f"new_{f}"] = ""
        row.apply = False

    # ------------------------------------------------------------------ undo

    def _open_history(self) -> None:
        if self.scanning or self.applying:
            return
        window = tk.Toplevel(self.root)
        window.title(tr("撤销记录"))
        window.configure(bg=CARD)
        window.transient(self.root)
        ttk.Label(window, text=tr("撤销记录"), style="Title.Card.TLabel").pack(
            anchor="w", padx=self._px(14), pady=(self._px(14), self._px(8)))
        columns = ("time", "files", "status")
        tree = ttk.Treeview(window, columns=columns, show="headings",
                            selectmode="browse", height=10)
        tree.heading("time", text=tr("时间"))
        tree.heading("files", text=tr("文件数"))
        tree.heading("status", text=tr("状态"))
        tree.column("time", width=self._px(160))
        tree.column("files", width=self._px(70), anchor="center")
        tree.column("status", width=self._px(140))
        tree.pack(fill="both", expand=True, padx=self._px(14), pady=(0, self._px(6)))

        records = {"list": list_history()}

        undo_button = ttk.Button(window, text=tr("撤销所选"))

        def record_status(record) -> str:
            if record.undone:
                return tr("已撤销")
            if record.pending < record.file_count:
                return tr("部分撤销（剩 {0}）", record.pending)
            return tr("可撤销 {0} 个文件", record.pending)

        def update_undo_button(*_args):
            selection = tree.selection()
            enabled = bool(selection) and not records["list"][int(selection[0])].undone
            undo_button.configure(state="normal" if enabled else "disabled")

        def refresh():
            tree.delete(*tree.get_children())
            records["list"] = list_history()
            for i, record in enumerate(records["list"]):
                tree.insert("", "end", iid=str(i),
                            values=(record.created.replace("T", " "),
                                    record.file_count, record_status(record)))
            update_undo_button()

        tree.bind("<<TreeviewSelect>>", update_undo_button)
        refresh()

        def undo_selected():
            selection = tree.selection()
            if not selection:
                return
            record = records["list"][int(selection[0])]
            if record.undone:
                messagebox.showinfo(tr("撤销"), tr("该记录已撤销。"), parent=window)
                return
            if not messagebox.askyesno(
                    tr("撤销"), tr("将 {0} 个文件的标签和文件名还原？",
                                   record.pending), parent=window):
                return
            self.applying = True
            self._set_options_state()
            self._set_apply_state()

            def work():
                return undo(record.path)

            def done(report):
                self.applying = False
                self._after_undo(report)
                alive = window.winfo_exists()
                if alive:
                    refresh()
                self._set_options_state()
                self._set_apply_state()
                parent = window if alive else self.root
                folders_restored = getattr(report, "folders_renamed", 0)
                if folders_restored:
                    summary = tr("已还原 {0} 个文件、{1} 个文件夹，跳过 {2} 个。",
                                 report.ok, folders_restored, report.skipped)
                else:
                    summary = tr("已还原 {0} 个文件，跳过 {1} 个。", report.ok, report.skipped)
                if report.failures:
                    failures = "\n".join(f"· {n}：{e}" for n, e in report.failures[:10])
                    summary += "\n\n" + tr("失败：\n{0}", failures)
                    messagebox.showwarning(tr("撤销结果"), summary, parent=parent)
                else:
                    messagebox.showinfo(tr("撤销结果"), summary, parent=parent)

            def failed(exc):
                self.applying = False
                alive = window.winfo_exists()
                if alive:
                    refresh()
                self._set_options_state()
                self._set_apply_state()
                messagebox.showerror(tr("撤销失败"), str(exc),
                                     parent=window if alive else self.root)

            self._run_async(work, done, failed)

        undo_button.configure(command=undo_selected, state="disabled")
        undo_button.pack(pady=(0, self._px(14)))

    def _after_undo(self, report) -> None:
        self.workspace.record_undo(report, self._reread_row)
        self._refilter_albums()
        if self.selected_index is not None and self.albums:
            self._show_album(self.albums[self.selected_index])
        self._update_apply_count()
