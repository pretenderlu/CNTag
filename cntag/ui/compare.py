"""Compare card: per-file old → new tag table with apply checkboxes."""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import simpledialog, ttk

from ..i18n import tr
from ..matching import row_has_changes
from ..tags import NUMBER_FIELDS, TAG_FIELDS, build_track_filename
from ..textutil import parse_int
from .common import CARD, MUTED

DISPLAY_FIELDS = ("title", "artist", "album")


def _diff(old: str, new: str) -> str:
    if new and new != old:
        return f"{old} → {new}" if old else new
    return old


def method_label(method: str) -> str:
    """What a row's match rests on, in words (the engine's identifiers are
    `tracknumber+title`, `alias-fuzzy(0.87)` and the like)."""
    if method.startswith("alias-fuzzy"):
        return tr("近似标题")
    labels = {
        "isrc": "ISRC",
        "mb-track-id": "MusicBrainz ID",
        "tracknumber+title": tr("曲号 + 标题"),
        "tracknumber+duration": tr("曲号 + 时长"),
        "tracknumber+alias": tr("曲号 + 别名"),
        "tracknumber": tr("曲号"),
        "tracknumber-conflict": tr("曲号（时长不符）"),
        "tracknumber-ambiguous": tr("曲号（碟号不明）"),
        "alias-exact": tr("别名"),
        "title-pinyin": tr("标题"),
        "duration": tr("时长"),
        "position": tr("文件顺序"),
        "artist-catalog": tr("艺人曲库"),
        "artist-catalog+duration": tr("艺人曲库 + 时长"),
        "per-track": tr("逐曲搜索"),
        "already-cn": tr("已是中文"),
        "no-match": tr("无对应曲目"),
    }
    return labels.get(method, method)


class CompareMixin:
    def _build_compare_card(self, parent) -> None:
        ttk.Label(parent, text=tr("标签对比"), style="Title.Card.TLabel").pack(
            anchor="w", pady=(0, self._px(8)))

        buttons = ttk.Frame(parent, style="Card.TFrame")
        buttons.pack(fill="x", pady=(0, self._px(8)))
        ttk.Button(buttons, text=tr("全选"), command=lambda: self._set_all(True)).pack(
            side="left", padx=(0, self._px(6)))
        ttk.Button(buttons, text=tr("全不选"), command=lambda: self._set_all(False)).pack(
            side="left", padx=(0, self._px(6)))
        ttk.Button(buttons, text=tr("仅高置信"), command=self._select_high_confidence).pack(
            side="left", padx=(0, self._px(6)))
        ttk.Button(buttons, text=tr("批量编辑…"), command=self._batch_edit_album).pack(
            side="left")
        self.apply_album_button = ttk.Button(
            buttons, text=tr("应用当前专辑"), command=self._apply_current_album,
            state="disabled",
        )
        self.apply_album_button.pack(side="right")

        self.confirm_hint = ttk.Label(parent, style="Muted.Card.TLabel")

        tree_frame = ttk.Frame(parent, style="Card.TFrame")
        tree_frame.pack(fill="both", expand=True)
        columns = ("apply", "file", "title", "artist", "album",
                   "albumartist", "track", "confidence", "method")
        self.compare_tree = ttk.Treeview(tree_frame, columns=columns, show="headings")
        self.compare_tree.heading("apply", text=tr("应用"))
        self.compare_tree.heading("file", text=tr("文件"))
        self.compare_tree.heading("title", text=tr("标题"))
        self.compare_tree.heading("artist", text=tr("歌手"))
        self.compare_tree.heading("album", text=tr("专辑"))
        self.compare_tree.heading("albumartist", text=tr("专辑歌手"))
        self.compare_tree.heading("track", text=tr("曲号"))
        self.compare_tree.heading("confidence", text=tr("置信度"))
        self.compare_tree.heading("method", text=tr("方法"))
        self.compare_tree.column("apply", width=self._px(44), stretch=False, anchor="center")
        self.compare_tree.column("file", width=self._px(160))
        self.compare_tree.column("title", width=self._px(160))
        self.compare_tree.column("artist", width=self._px(110))
        self.compare_tree.column("album", width=self._px(130))
        self.compare_tree.column("albumartist", width=self._px(100))
        self.compare_tree.column("track", width=self._px(64), stretch=False, anchor="center")
        self.compare_tree.column("confidence", width=self._px(58), stretch=False, anchor="center")
        self.compare_tree.column("method", width=self._px(118), stretch=False)
        self.compare_tree.tag_configure("changed", background="#F7F5FF")
        self.compare_tree.tag_configure("unchanged", foreground=MUTED)
        scroll = ttk.Scrollbar(tree_frame, orient="vertical",
                               command=self.compare_tree.yview)
        self.compare_tree.configure(yscrollcommand=scroll.set)
        self.compare_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self.compare_tree.bind("<Button-1>", self._on_compare_click)
        self.compare_tree.bind("<space>", lambda _e: self._toggle_selection())
        self.compare_tree.bind("<Return>", lambda _e: self._edit_selection())
        self.compare_tree.bind("<Double-Button-1>", self._on_compare_double)
        self._compare_result = None
        self._preview = None     # {"candidate", "rows", "weak"} while a candidate is only being looked at

    # -------------------------------------------------------------- display

    def _clear_compare_view(self) -> None:
        self._compare_result = None
        self._preview = None
        self.confirm_hint.pack_forget()
        self.compare_tree.delete(*self.compare_tree.get_children())

    def _display_rows(self) -> list[dict]:
        """The rows on screen: a candidate's preview, else the album's own."""
        if self._preview is not None:
            return self._preview["rows"]
        return self._compare_result.rows if self._compare_result is not None else []

    def _show_rows(self, result) -> None:
        self._compare_result = result
        self._preview = None
        self._render_rows(tr("自动匹配不可靠，请在上方确认专辑后再应用")
                          if result.status == "needs_confirm" else "")
        self._update_apply_count()

    def _show_preview(self, result, candidate, rows: list[dict], weak: bool) -> None:
        """Show what picking `candidate` would do, without picking it."""
        self._compare_result = result
        self._preview = {"candidate": candidate, "rows": rows, "weak": weak}
        hint = tr("预览「{0}」：尚未选用。点“使用此专辑”（或双击候选、按回车）后才会采用。", candidate.name)
        if weak:
            hint += tr(" 对得上的文件太少或时长不符，选用后需要逐行确认。")
        self._render_rows(hint)

    def _render_rows(self, hint: str) -> None:
        if hint:
            self.confirm_hint.configure(text=hint)
            self.confirm_hint.pack(anchor="w", pady=(0, self._px(6)),
                                   before=self.compare_tree.master)
        else:
            self.confirm_hint.pack_forget()
        self.compare_tree.delete(*self.compare_tree.get_children())
        multi_dirs = self._current_multi_disc_dirs()
        for index, row in enumerate(self._display_rows()):
            self.compare_tree.insert("", "end", iid=str(index),
                                     values=self._row_values(row, multi_dirs),
                                     tags=self._row_tags(row))

    def _editable(self) -> bool:
        """Rows can be checked and edited once they belong to the album; a
        preview has to be picked first."""
        if self._compare_result is None:
            return False
        if self._preview is not None:
            self.status_var.set(tr("这是候选专辑的预览：先点“使用此专辑”，再勾选或编辑。"))
            return False
        return True

    def _refresh_compare_table(self) -> None:
        if self._compare_result is None:
            return
        multi_dirs = self._current_multi_disc_dirs()
        for index, row in enumerate(self._display_rows()):
            iid = str(index)
            if self.compare_tree.exists(iid):
                self.compare_tree.item(iid, values=self._row_values(row, multi_dirs),
                                       tags=self._row_tags(row))

    def _current_multi_disc_dirs(self) -> set[Path]:
        if self._compare_result is None:
            return set()
        discs_by_dir: dict[Path, set[int]] = {}
        for row in self._display_rows():
            file_str = row.file
            if not file_str:
                continue
            d = parse_int(row.get("new_discnumber") or row.get("old_discnumber"))
            if d is not None:
                discs_by_dir.setdefault(Path(file_str).parent, set()).add(d)
        return {folder for folder, discs in discs_by_dir.items() if len(discs) > 1}

    def _file_display(self, row: dict, multi_dirs: set[Path]) -> str:
        path = Path(row.file)
        old_name = path.name
        if self.rename_var.get():
            new_title = (row.get("new_title") or "").strip()
            if new_title:
                track_no = row.get("new_tracknumber") or row.get("old_tracknumber")
                disc_no = (
                    (row.get("new_discnumber") or row.get("old_discnumber"))
                    if path.parent in multi_dirs
                    else None
                )
                preview = build_track_filename(track_no, new_title, path.suffix, disc_no=disc_no)
                if preview and preview != old_name:
                    return f"{old_name} → {preview}"
        return old_name

    def _track_display(self, row: dict) -> str:
        track = _diff(row.get("old_tracknumber", ""), row.get("new_tracknumber", ""))
        new_disc = (row.get("new_discnumber") or "").strip()
        old_disc = (row.get("old_discnumber") or "").strip()
        if new_disc and new_disc != old_disc:
            disc = _diff(old_disc, new_disc)
            return f"D{disc} · {track}" if track else f"D{disc}"
        return track

    def _row_tags(self, row: dict) -> tuple[str, ...]:
        if row.apply:
            return ("changed",)
        if not row_has_changes(row):
            return ("unchanged",)
        return ()

    def _row_values(self, row: dict, multi_dirs: set[Path] | None = None):
        dirs = multi_dirs if multi_dirs is not None else self._current_multi_disc_dirs()
        return (
            "☑" if row.apply else "☐",
            self._file_display(row, dirs),
            _diff(row.get("old_title", ""), row.get("new_title", "")),
            _diff(row.get("old_artist", ""), row.get("new_artist", "")),
            _diff(row.get("old_album", ""), row.get("new_album", "")),
            _diff(row.get("old_albumartist", ""), row.get("new_albumartist", "")),
            self._track_display(row),
            f"{row.get('confidence', 0.0):.2f}",
            method_label(row.match_method),
        )

    def _refresh_row_item(self, index: int) -> None:
        row = self._display_rows()[index]
        self.compare_tree.item(str(index), values=self._row_values(row),
                               tags=self._row_tags(row))

    # --------------------------------------------------------------- toggle

    def _row_index_from_event(self, event) -> int | None:
        if self._compare_result is None:
            return None
        iid = self.compare_tree.identify_row(event.y)
        if not iid:
            return None
        return int(iid)

    def _on_compare_click(self, event):
        if self.compare_tree.identify_column(event.x) != "#1":
            return None
        index = self._row_index_from_event(event)
        if index is None:
            return "break"
        self._toggle_row(index)
        return "break"

    def _on_compare_double(self, event):
        index = self._row_index_from_event(event)
        if index is not None:
            self._edit_row(index)
            return "break"
        return None

    def _toggle_row(self, index: int) -> None:
        if not self._editable():
            return
        row = self._compare_result.rows[index]
        row.apply = not row.apply
        row.manual = True     # the user's call: a later threshold change leaves it alone
        self._refresh_row_item(index)
        self._update_apply_count()

    def _toggle_selection(self):
        if self._compare_result is None:
            return
        for iid in self.compare_tree.selection():
            self._toggle_row(int(iid))

    def _set_all(self, value: bool) -> None:
        if not self._editable():
            return
        for index, row in enumerate(self._compare_result.rows):
            row.manual = True
            if bool(row.apply) != value:
                row.apply = value
                self._refresh_row_item(index)
        self._update_apply_count()

    def _select_high_confidence(self) -> None:
        if not self._editable():
            return
        threshold = self._threshold()
        for index, row in enumerate(self._compare_result.rows):
            value = self.workspace.passes_threshold(row, threshold)
            row.manual = False   # back under the threshold's control
            if bool(row.apply) != value:
                row.apply = value
                self._refresh_row_item(index)
        self._update_apply_count()

    def _recheck_by_threshold(self) -> int:
        """Apply a changed threshold to the albums matched automatically;
        returns the number of rows whose check mark changed."""
        return self.workspace.recheck_threshold(self._threshold())

    # ------------------------------------------------------------------ edit

    def _edit_selection(self):
        if self._compare_result is None:
            return
        selection = self.compare_tree.selection()
        if selection:
            self._edit_row(int(selection[0]))

    def _edit_row(self, index: int) -> None:
        if not self._editable():
            return
        row = self._compare_result.rows[index]
        dialog = RowEditDialog(self.root, row, self.ui_font, self._px)
        if dialog.result is None:
            return
        changed = False
        for field_name, value in dialog.result.items():
            old_val = (row.get(f"old_{field_name}") or "").strip()
            if value == old_val:
                row[f"new_{field_name}"] = ""
            else:
                row[f"new_{field_name}"] = value
                if value:
                    changed = True
        if changed:
            row.apply = True
            row.manual = True
        self._refresh_row_item(index)
        self._update_apply_count()

    def _batch_edit_album(self) -> None:
        if not self._editable() or not self._compare_result.rows:
            return
        dialog = AlbumBatchEditDialog(self.root, self._compare_result.rows, self.cjk_font, self._px)
        if not dialog.result:
            return
        for index, row in enumerate(self._compare_result.rows):
            row_changed = False
            for field_name, value in dialog.result.items():
                if not value:
                    continue
                old_val = (row.get(f"old_{field_name}") or "").strip()
                row[f"new_{field_name}"] = "" if value == old_val else value
                if value != old_val:
                    row_changed = True
            if row_changed:
                row.apply = True
                row.manual = True
            self._refresh_row_item(index)
        self._update_apply_count()


EDIT_FIELDS = TAG_FIELDS + NUMBER_FIELDS
BATCH_FIELDS = ("album", "artist", "albumartist", "genre")


class RowEditDialog(simpledialog.Dialog):
    """Modal editor for a row's new_* fields."""

    def __init__(self, parent, row: dict, font, px):
        self.row = row
        self.font = font
        self.px = px
        self.entries: dict[str, tk.Entry] = {}
        self.result: dict | None = None
        super().__init__(parent, tr("编辑标签"))

    def body(self, master):
        master.configure(bg=CARD)
        labels = {
            "title": tr("标题"), "artist": tr("歌手"), "album": tr("专辑"),
            "albumartist": tr("专辑歌手"), "genre": tr("流派"),
            "tracknumber": tr("曲号"), "discnumber": tr("碟号"),
        }
        for i, field_name in enumerate(EDIT_FIELDS):
            tk.Label(master, text=labels[field_name], bg=CARD,
                     font=(self.font, 10)).grid(row=i, column=0, sticky="w",
                                                padx=self.px(10), pady=self.px(4))
            entry = tk.Entry(master, width=42, font=(self.font, 10))
            value = self.row.get(f"new_{field_name}") or self.row.get(f"old_{field_name}") or ""
            entry.insert(0, value)
            entry.grid(row=i, column=1, sticky="we", padx=self.px(10), pady=self.px(4))
            self.entries[field_name] = entry
        return next(iter(self.entries.values()))

    def apply(self):
        self.result = {f: e.get().strip() for f, e in self.entries.items()}


class AlbumBatchEditDialog(simpledialog.Dialog):
    """Modal batch editor for album-wide tag fields."""

    def __init__(self, parent, rows: list[dict], font, px):
        self.rows = rows
        self.font = font
        self.px = px
        self.entries: dict[str, tk.Entry] = {}
        self.result: dict | None = None
        super().__init__(parent, tr("批量编辑专辑标签"))

    def body(self, master):
        master.configure(bg=CARD)
        tk.Label(
            master,
            text=tr("留空表示保持各曲目原值不变"),
            bg=CARD,
            fg=MUTED,
            font=(self.font, 9),
        ).grid(row=0, column=0, columnspan=2, sticky="w",
               padx=self.px(10), pady=(self.px(8), self.px(6)))
        labels = {
            "album": tr("专辑"),
            "artist": tr("歌手"),
            "albumartist": tr("专辑歌手"),
            "genre": tr("流派"),
        }
        first = self.rows[0] if self.rows else {}
        for i, field_name in enumerate(BATCH_FIELDS, start=1):
            tk.Label(master, text=labels[field_name], bg=CARD,
                     font=(self.font, 10)).grid(row=i, column=0, sticky="w",
                                                padx=self.px(10), pady=self.px(4))
            entry = tk.Entry(master, width=42, font=(self.font, 10))
            if field_name in ("album", "albumartist"):
                suggested = first.get(f"new_{field_name}") or first.get(f"old_{field_name}") or ""
                entry.insert(0, suggested)
            entry.grid(row=i, column=1, sticky="we", padx=self.px(10), pady=self.px(4))
            self.entries[field_name] = entry
        return next(iter(self.entries.values()))

    def apply(self):
        self.result = {f: e.get().strip() for f, e in self.entries.items()}
