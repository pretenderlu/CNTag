"""UI tests for CNTagApp — skipped when Tk is unavailable."""
import _isolate  # noqa: F401
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import tkinter  # noqa: F401
    _TK_OK = True
except ImportError:
    _TK_OK = False

if _TK_OK:
    try:
        import tkinter as tk
        _root_probe = tk.Tk()
        _root_probe.destroy()
    except tk.TclError:
        _TK_OK = False

from cntag.app import CNTagApp
from cntag.history import ApplyReport
from cntag.models import AlbumGroup, AlbumResult, Candidate, Row


def make_group(files=2):
    return AlbumGroup(folder=Path("lib/album1"), files=[Path(f"f{i}.wav") for i in range(files)])


def make_row(file="lib/album1/a.wav", apply=True, conf=0.9, new_title="晴天"):
    return Row.from_dict({
        "file": file, "apply": apply, "confidence": conf, "source": "itunes",
        "external_id": "1", "match_method": "exact",
        "old_title": "Qing Tian", "new_title": new_title,
        "old_artist": "Jay", "new_artist": "周杰伦",
        "old_album": "Alb", "new_album": "叶惠美",
        "old_tracknumber": "", "new_tracknumber": "",
        "old_discnumber": "", "new_discnumber": "",
        "old_albumartist": "", "new_albumartist": "",
        "old_genre": "", "new_genre": "",
    })


def make_result(status="matched", files=2, rows=None, candidates=None, chosen=None):
    group = make_group(files)
    return AlbumResult(group=group, status=status, rows=rows or [],
                       candidates=candidates or [], chosen=chosen)


def make_report(moved=None) -> ApplyReport:
    """What apply_rows or undo hands back: one file written by default."""
    return ApplyReport(ok=1, moved=dict(moved or {}))


@unittest.skipUnless(_TK_OK, "Tk unavailable")
class UITests(unittest.TestCase):
    def setUp(self):
        try:
            with patch.object(CNTagApp, "_check_for_updates", lambda s: None):
                self.app = CNTagApp()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.app.root.withdraw()
        self.app.root.update()

    def tearDown(self):
        try:
            self.app.root.destroy()
        except tk.TclError:
            pass

    def pump(self, rounds=10):
        for _ in range(rounds):
            self.app._drain_ui_queue()
            self.app.root.update()
            time.sleep(0.01)

    # ------------------------------------------------------------- scanning

    def test_scan_populates_album_tree_and_progress(self):
        result = make_result("matched")
        with tempfile.TemporaryDirectory() as tmp, \
             patch("cntag.ui.library.group_albums", return_value=[make_group()]), \
             patch("cntag.ui.library.scan_album", return_value=result):
            self.app.library_path = tmp
            self.app._start_scan()
            deadline = time.time() + 5
            while self.app.scanning and time.time() < deadline:
                self.pump(3)
            self.pump(5)
        self.assertFalse(self.app.scanning)
        items = self.app.album_tree.get_children()
        self.assertEqual(len(items), 1)
        values = self.app.album_tree.item(items[0], "values")
        self.assertIn("已匹配", values[0])
        self.assertEqual(values[2], "2")
        self.assertEqual(int(self.app.progress["value"]), 1)
        self.assertIn("1 / 1", self.app.album_count_var.get())

    def test_scan_updates_apply_count(self):
        result = make_result("matched", rows=[make_row(), make_row(file="lib/album1/b.wav")])
        self.app.albums = [make_result("matched", rows=[make_row()])]
        self.app._update_apply_count()
        self.assertIn("1", self.app.apply_var.get())
        with tempfile.TemporaryDirectory() as tmp,              patch("cntag.ui.library.group_albums", return_value=[make_group()]),              patch("cntag.ui.library.scan_album", return_value=result):
            self.app.library_path = tmp
            self.app._start_scan()
            self.assertIn("0", self.app.apply_var.get())
            deadline = time.time() + 5
            while self.app.scanning and time.time() < deadline:
                self.pump(3)
            self.pump(5)
        self.assertIn("2", self.app.apply_var.get())

    def test_album_in_library_root_shows_folder_name(self):
        self.app.albums = [make_result("matched")]
        self.app.library_path = "lib/album1"
        self.app._refilter_albums()
        self.assertEqual(self.app.album_tree.item("0", "values")[1], "album1")

    def test_filter_combobox(self):
        self.app.albums = [
            make_result("matched"), make_result("needs_confirm"),
            make_result("unmatched"),
        ]
        self.app.library_path = "lib"
        self.app._refilter_albums()
        self.assertEqual(len(self.app.album_tree.get_children()), 3)
        from cntag.ui.library import filter_names
        self.app.filter_var.set(filter_names()[1])
        self.app._refilter_albums()
        self.assertEqual(len(self.app.album_tree.get_children()), 1)
        self.app.filter_var.set(filter_names()[2])
        self.app._refilter_albums()
        self.assertEqual(len(self.app.album_tree.get_children()), 1)

    def test_select_album_fills_candidates_and_compare(self):
        cand = Candidate(source="itunes", album_id="1", name="七里香",
                         artist="周杰伦", track_count=10)
        result = make_result("needs_confirm", rows=[make_row()],
                             candidates=[cand], chosen=cand)
        self.app.albums = [result]
        self.app.library_path = "lib"
        self.app._refilter_albums()
        self.app.album_tree.selection_set("0")
        self.app._on_album_select(None)
        self.pump(3)
        self.assertEqual(len(self.app.candidate_tree.get_children()), 1)
        values = self.app.candidate_tree.item("0", "values")
        self.assertIn("七里香", values[0])
        self.assertEqual(values[2], "10 / 2")
        self.assertEqual(len(self.app.compare_tree.get_children()), 1)

    def test_candidate_shows_the_catalog_title_its_name_was_translated_from(self):
        cand = Candidate(source="musicbrainz", album_id="1", name="15 香港演唱会2011", artist="方大同",
                         track_count=16, catalog_name="Khalil Fong (Wonderland Live 2008)")
        result = make_result("needs_confirm", rows=[make_row()], candidates=[cand], chosen=cand)
        self.app._fill_candidates([cand], result)
        name = self.app.candidate_tree.item("0", "values")[0]
        self.assertIn("15 香港演唱会2011", name)
        self.assertIn("Khalil Fong (Wonderland Live 2008)", name)

    def test_selecting_failed_album_shows_full_error(self):
        result = make_result("error")
        result.error = "[Errno 2] No such file or directory: 'zhcdict.json'"
        self.app.albums = [result]
        self.app.library_path = "lib"
        self.app._refilter_albums()
        self.app.album_tree.selection_set("0")
        self.app._on_album_select(None)
        self.assertIn(result.error, self.app.status_var.get())

    # -------------------------------------------------------------- compare

    def test_toggle_and_bulk_buttons_update_apply_count(self):
        result = make_result(rows=[make_row(), make_row(file="b.wav")])
        self.app.albums = [result]
        self.app._show_rows(result)
        self.assertIn("2", self.app.apply_var.get())
        self.app._toggle_row(0)
        self.assertIn("1", self.app.apply_var.get())
        self.app._set_all(False)
        self.assertIn("0", self.app.apply_var.get())
        self.app._set_all(True)
        self.assertIn("2", self.app.apply_var.get())
        result.rows[0]["confidence"] = 0.1
        result.rows[0]["apply"] = False
        result.rows[1]["apply"] = False
        self.app._select_high_confidence()
        self.assertFalse(result.rows[0]["apply"])
        self.assertTrue(result.rows[1]["apply"])

    def test_edit_not_triggered_on_empty(self):
        self.app._show_rows(make_result(rows=[]))
        self.app._edit_selection()  # no crash

    # ----------------------------------------------------------- candidates

    def test_use_candidate_replaces_rows(self):
        cand = Candidate(source="itunes", album_id="1", name="七里香",
                         artist="周杰伦", track_count=3,
                         tracks=[{"no": 1, "cd": 1, "name": "A"}])
        result = make_result("needs_confirm", files=3, rows=[make_row(apply=False)],
                             candidates=[cand])
        new_rows = [make_row(new_title="东风破")]  # 1 matched of 3 → weak
        with patch("cntag.ui.candidates.candidate_rows", return_value=(new_rows, True)) as rfc:
            self.app.selected_index = 0
            self.app._current_result = result
            self.app._fill_candidates([cand], result)
            self.app.candidate_tree.selection_set("0")
            self.app._use_candidate()
            deadline = time.time() + 5
            while rfc.call_count == 0 and time.time() < deadline:
                time.sleep(0.01)
            self.pump(10)
        self.assertIs(result.rows, new_rows)
        self.assertIs(result.chosen, cand)
        self.assertEqual(result.status, "needs_confirm")  # 1/2 matched < ceil(2/2)

    def test_stale_search_result_ignored(self):
        result = make_result()
        result2 = make_result()
        self.app._current_result = result
        released = []
        with patch("cntag.ui.candidates.search_candidates",
                   side_effect=lambda *a: released.append(True) or [Candidate(
                       source="itunes", album_id="9", name="X", artist="Y",
                       track_count=1)]):
            self.app.search_album_var.set("a")
            self.app._manual_search()          # request 1 for result
            self.app._current_result = result2  # user switches album meanwhile
            self.app.search_album_var.set("b")
            self.app._manual_search()          # request 2 for result2
            deadline = time.time() + 5
            while len(released) < 2 and time.time() < deadline:
                time.sleep(0.01)
            self.pump(10)
        # Only the latest result object got the candidates (request ordering
        # is racy, so check the invariant: result was never updated).
        self.assertEqual(result.candidates, [])
        self.assertEqual(len(result2.candidates), 1)

    def test_search_button_recovers_when_the_album_changes_mid_search(self):
        import threading

        first, second = make_result(), make_result()
        self.app.albums = [first, second]
        self.app._show_album(first)
        release = threading.Event()

        def slow_search(*_args):
            release.wait(5)
            return []

        with patch("cntag.ui.candidates.search_candidates", side_effect=slow_search):
            self.app.search_album_var.set("a")
            self.app._manual_search()
            self.assertEqual(self.app.search_button.cget("text"), "搜索中…")
            self.app._show_album(second)            # the user moves on while it runs
            release.set()
            deadline = time.time() + 5
            while self.app.search_button.cget("text") != "搜索" and time.time() < deadline:
                self.pump(2)
        self.assertEqual(self.app.search_button.cget("text"), "搜索")

    def test_refiltering_does_not_reload_the_album_on_screen(self):
        self.app.albums = [make_result(rows=[make_row()]), make_result(rows=[make_row()])]
        self.app._refilter_albums()
        self.app.album_tree.selection_set("1")
        self.pump(3)
        self.assertEqual(self.app.selected_index, 1)
        with patch.object(self.app, "_show_album", wraps=self.app._show_album) as show:
            self.app.library_filter_var.set("")       # typing in the filter box refilters the list
            self.app._refilter_albums()
            self.pump(5)
            show.assert_not_called()
            self.app.album_tree.selection_set("0")     # a different album is still shown
            self.pump(3)
            show.assert_called_once()

    # ---------------------------------------------------------------- apply

    def test_apply_updates_paths_and_marks_applied(self):
        import tempfile as tf
        row = make_row(file="old.wav")
        result = make_result(rows=[row])
        self.app.albums = [result]
        self.app.selected_index = 0
        report = make_report(moved={"old.wav": "new.wav"})
        with tf.TemporaryDirectory() as tmp:
            new_file = Path(tmp) / "new.wav"
            row["file"] = "old.wav"
            report.moved = {"old.wav": str(new_file)}
            report.succeeded = {"old.wav"}
            with patch("cntag.ui.apply.apply_rows", return_value=report), \
                 patch("cntag.ui.apply.messagebox.askyesno", return_value=True), \
                 patch("cntag.ui.apply.messagebox.showinfo"), \
                 patch("cntag.ui.apply.read_tags", return_value={"title": "晴天"}):
                self.app._apply()
                deadline = time.time() + 5
                while self.app.applying and time.time() < deadline:
                    self.pump(3)
                self.pump(10)
        self.assertEqual(row["file"], str(new_file))
        self.assertEqual(row["old_title"], "晴天")
        self.assertEqual(row["new_title"], "")
        self.assertFalse(row["apply"])
        self.assertTrue(result.applied)

    def test_undo_window_lists_records(self):
        from cntag.history import HistoryRecord
        records = [HistoryRecord(path=Path("h/1.json"), created="2025-01-01T00:00:00",
                                 file_count=3, undone=False, pending=3),
                   HistoryRecord(path=Path("h/2.json"), created="2025-01-02T00:00:00",
                                 file_count=1, undone=True, pending=0)]
        with patch("cntag.ui.apply.list_history", return_value=records):
            self.app._open_history()
            windows = [w for w in self.app.root.winfo_children()
                       if isinstance(w, tk.Toplevel)]
            self.assertEqual(len(windows), 1)
            trees = [w for w in windows[0].winfo_children()
                     if isinstance(w, tk.ttk.Treeview)]
            self.assertEqual(len(trees), 1)
            items = trees[0].get_children()
            self.assertEqual(len(items), 2)
            windows[0].destroy()

    # -------------------------------------------------------------- options

    def test_settings_roundtrip(self):
        self.app.rename_var.set(True)
        self.app.threshold_var.set("0.75")
        self.app.library_path = "lib"
        snapshot = self.app._persistable_options()
        self.assertTrue(snapshot["rename"])
        self.assertEqual(snapshot["threshold"], 0.75)
        self.assertEqual(snapshot["library"], "lib")
        # simulate reload
        self.app.settings = snapshot
        self.app._init_option_vars()
        self.assertEqual(self.app._threshold(), 0.75)

    def test_invalid_country_falls_back_to_default(self):
        self.app.settings = {"country": "invalid"}
        self.app._init_option_vars()
        self.assertEqual(self.app._country(), "tw")

    def test_apply_failure_keeps_failed_row_and_does_not_mark_applied(self):
        row = make_row(file="locked.wav")
        result = make_result(rows=[row])
        self.app.albums = [result]
        self.app.selected_index = 0
        report = make_report()
        report.ok = 0
        report.succeeded = set()
        report.failures = [("locked.wav", "permission denied")]
        with patch("cntag.ui.apply.messagebox.showwarning"):
            self.app._finish_apply(report)
        self.assertTrue(row["apply"])
        self.assertEqual(row["new_title"], "晴天")
        self.assertFalse(getattr(result, "applied", False))

    def test_after_undo_refreshes_unrenamed_rows_and_clears_applied(self):
        row = make_row(file="stay.wav", apply=False, new_title="")
        row["old_title"] = "晴天"
        result = make_result(rows=[row])
        result.applied = True
        self.app.albums = [result]
        self.app.selected_index = 0
        report = make_report()
        report.succeeded = {"stay.wav"}
        with patch("cntag.ui.apply.read_tags", return_value={"title": "Qing Tian"}):
            self.app._after_undo(report)
        self.assertEqual(row["old_title"], "Qing Tian")
        self.assertFalse(result.applied)

    def test_rename_preview_updates_compare_file_column(self):
        row = make_row(file="lib/album1/01.wav", new_title="晴天")
        row["old_tracknumber"] = "1"
        result = make_result(rows=[row])
        self.app.albums = [result]
        self.app.rename_var.set(False)
        self.app._show_rows(result)
        self.assertEqual(self.app.compare_tree.item("0", "values")[1], "01.wav")
        self.app.rename_var.set(True)
        self.app._options_changed()
        self.assertEqual(self.app.compare_tree.item("0", "values")[1], "01.wav → 01 - 晴天.wav")

    def test_text_filter_and_error_applied_status_filters(self):
        r1 = make_result("error")
        r2 = make_result("matched")
        r2.applied = True
        r2.chosen = Candidate(source="itunes", album_id="1", name="七里香", artist="周杰伦", track_count=2)
        self.app.albums = [r1, r2]
        self.app.library_path = "lib"
        from cntag.ui.library import filter_names
        self.app.filter_var.set(filter_names()[4])  # 出错
        self.app._refilter_albums()
        self.assertEqual(list(self.app.album_tree.get_children()), ["0"])
        self.app.filter_var.set(filter_names()[5])  # 已应用
        self.app._refilter_albums()
        self.assertEqual(list(self.app.album_tree.get_children()), ["1"])
        self.app.filter_var.set(filter_names()[0])  # 全部
        self.app.library_filter_var.set("七里香")
        self.assertEqual(list(self.app.album_tree.get_children()), ["1"])

    def test_manual_search_empty_results_preserves_existing_candidates(self):
        cand = Candidate(source="itunes", album_id="1", name="七里香", artist="周杰伦", track_count=1)
        result = make_result("matched", candidates=[cand], chosen=cand)
        self.app._current_result = result
        self.app.search_album_var.set("nothing")
        with patch("cntag.ui.candidates.search_candidates", return_value=[]):
            self.app._manual_search()
            deadline = time.time() + 5
            while self.app.search_button.cget("text") != "搜索" and time.time() < deadline:
                self.pump(3)
            self.pump(5)
        self.assertEqual(result.candidates, [cand])
        self.assertIs(result.chosen, cand)

    def test_skip_chinese_persisted_in_settings(self):
        self.app.skip_chinese_var.set(True)
        snapshot = self.app._persistable_options()
        self.assertTrue(snapshot["skip_chinese"])
        self.assertTrue(self.app.scan_options().skip_chinese)
        self.app.settings = snapshot
        self.app._init_option_vars()
        self.assertTrue(self.app.skip_chinese_var.get())

    def test_artist_singles_display_and_mode_switch_rescan(self):
        group = AlbumGroup(
            folder=Path("lib/Jay Chou"),
            files=[Path("a.wav"), Path("b.wav")],
            kind="artist_singles",
            label="单曲",
            artist_hint="周杰伦",
        )
        res = AlbumResult(group=group, status="matched", rows=[make_row()])
        self.app.albums = [res]
        self.app.library_path = "lib"
        self.app._refilter_albums()
        values = self.app.album_tree.item("0", "values")
        self.assertEqual(values[1], "Jay Chou · 单曲")
        self.assertIn("单曲：周杰伦（1/2）", values[3])

        self.app.selected_index = 0
        new_res = AlbumResult(
            group=AlbumGroup(folder=group.folder, files=group.files, kind="artist_singles", artist_hint="陈奕迅"),
            status="matched",
            rows=[make_row()],
        )
        with patch("cntag.ui.library.simpledialog.askstring", return_value="陈奕迅"), \
             patch("cntag.ui.library.scan_album", return_value=new_res) as scan_mock:
            self.app._rescan_with_custom_artist()
            deadline = time.time() + 5
            while scan_mock.call_count == 0 and time.time() < deadline:
                time.sleep(0.01)
            self.pump(10)
        self.assertEqual(scan_mock.call_args.args[0].kind, "artist_singles")
        self.assertEqual(scan_mock.call_args.args[0].artist_hint, "陈奕迅")

    def test_catalog_source_preset_and_country_combo_state(self):
        from cntag.ui.options import SOURCE_PRESETS, source_preset_names

        # Default stays MB first.
        self.assertEqual(self.app.scan_options().sources, ("musicbrainz", "itunes"))
        qq_only_idx = SOURCE_PRESETS.index(("qq",))
        self.app.source_var.set(source_preset_names()[qq_only_idx])
        self.app._options_changed()
        self.assertEqual(self.app.scan_options().sources, ("qq",))
        self.assertEqual(str(self.app.country_combo.cget("state")), "disabled")

        qq_first_idx = SOURCE_PRESETS.index(("qq", "musicbrainz", "itunes"))
        self.app.source_var.set(source_preset_names()[qq_first_idx])
        self.app._options_changed()
        self.assertEqual(self.app.scan_options().sources, ("qq", "musicbrainz", "itunes"))
        self.assertEqual(str(self.app.country_combo.cget("state")), "readonly")

        snapshot = self.app._persistable_options()
        self.assertEqual(snapshot["sources"], ["qq", "musicbrainz", "itunes"])
        self.app.settings = snapshot
        self.app._init_option_vars()
        self.assertEqual(self.app._sources(), ("qq", "musicbrainz", "itunes"))

    def test_rename_folder_preview_safety_guards_and_persistence(self):
        normal = make_result("matched", rows=[make_row()])
        singles = AlbumResult(
            group=AlbumGroup(folder=Path("lib/singles"), files=[Path("lib/singles/a.wav")],
                             kind="artist_singles"),
            status="matched", rows=[make_row(file="lib/singles/a.wav")],
        )
        split = AlbumResult(
            group=AlbumGroup(folder=Path("lib/flat"), files=[Path("lib/flat/a.wav")],
                             kind="album", label="Sub"),
            status="matched", rows=[make_row(file="lib/flat/a.wav")],
        )
        root_album = AlbumResult(
            group=AlbumGroup(folder=Path("lib"), files=[Path("lib/a.wav")]),
            status="matched", rows=[make_row(file="lib/a.wav")],
        )
        self.app.albums = [normal, singles, split, root_album]
        self.app.library_path = "lib"
        self.app.rename_folder_var.set(True)
        self.app._refilter_albums()

        self.assertEqual(self.app.album_tree.item("0", "values")[1], "album1 → 叶惠美")
        self.assertEqual(self.app.album_tree.item("1", "values")[1], "singles")
        self.assertEqual(self.app.album_tree.item("2", "values")[1], "flat · Sub")
        self.assertEqual(self.app.album_tree.item("3", "values")[1], "lib")

        renames = self.app._collect_folder_renames(self.app.albums)
        self.assertEqual(renames, {normal.group.folder: "叶惠美"})

        snap = self.app._persistable_options()
        self.assertTrue(snap["rename_folder"])
        self.app.settings = snap
        self.app._init_option_vars()
        self.assertTrue(self.app.rename_folder_var.get())

    def test_finish_apply_and_after_undo_sync_moved_folder_paths(self):
        old_dir = Path("lib/album1")
        new_dir = Path("lib/叶惠美")
        old_file = str(old_dir / "a.wav")
        new_file = str(new_dir / "01 - 晴天.wav")
        row = make_row(file=old_file)
        result = AlbumResult(
            group=AlbumGroup(folder=old_dir, files=[Path(old_file)]),
            status="matched", rows=[row],
        )
        self.app.albums = [result]
        self.app.library_path = "lib"
        self.app.selected_index = 0

        report = make_report(moved={old_file: new_file})
        report.folders_renamed = 1
        report.moved_folders = {str(old_dir): str(new_dir)}
        report.succeeded = {old_file}
        with patch("cntag.ui.apply.messagebox.showinfo"), \
             patch("cntag.ui.apply.read_tags", return_value={"title": "晴天", "album": "叶惠美"}):
            self.app._finish_apply(report)
        self.assertEqual(result.group.folder, new_dir)
        self.assertEqual(row["file"], new_file)
        self.assertTrue(result.applied)

        undo_rep = make_report(moved={new_file: old_file})
        undo_rep.folders_renamed = 1
        undo_rep.moved_folders = {str(new_dir): str(old_dir)}
        undo_rep.succeeded = {new_file}
        with patch("cntag.ui.apply.read_tags", return_value={"title": "Qing Tian", "album": "Alb"}):
            self.app._after_undo(undo_rep)
        self.assertEqual(result.group.folder, old_dir)
        self.assertEqual(row["file"], old_file)
        self.assertEqual(row["old_title"], "Qing Tian")
        self.assertFalse(result.applied)
        self.assertEqual(result.group.files, [Path(old_file)])   # file and folder both back
        self.assertTrue(result.stale)                             # proposals are gone: rescan next time

    # -------------------------------------------------------------- session

    def wait_scan(self):
        deadline = time.time() + 5
        while self.app.scanning and time.time() < deadline:
            self.pump(3)
        self.pump(5)

    def library_with_albums(self, tmp, names):
        from cntag.session import files_signature

        results = []
        for name in names:
            folder = Path(tmp) / name
            folder.mkdir()
            files = [folder / "01.flac", folder / "02.flac"]
            for f in files:
                f.write_bytes(b"audio")
            result = AlbumResult(group=AlbumGroup(folder=folder, files=files), status="matched",
                                 rows=[make_row(file=str(files[0]))])
            result.signature = files_signature(files)
            results.append(result)
        return results

    def test_incremental_scan_keeps_results_and_scans_only_what_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            kept, changed = self.library_with_albums(tmp, ["kept", "changed"])
            kept.rows[0]["new_title"] = "用户改过的标题"
            changed.group.files[0].write_bytes(b"retagged elsewhere")
            new_folder = Path(tmp) / "new"
            new_folder.mkdir()
            (new_folder / "01.flac").write_bytes(b"audio")

            scanned = []

            def fake_scan(group, _opts, **_kwargs):
                scanned.append(group.folder.name)
                return AlbumResult(group=group, status="unmatched")

            self.app.library_path = tmp
            self.app.albums = [kept, changed]
            with patch("cntag.ui.library.scan_album", side_effect=fake_scan), \
                 patch("cntag.library.read_audio", return_value={}):
                self.app._start_scan(incremental=True)
                self.wait_scan()

            self.assertEqual(sorted(scanned), ["changed", "new"])
            self.assertIn(kept, self.app.albums)                  # the very same object, edits intact
            self.assertEqual(kept.rows[0]["new_title"], "用户改过的标题")
            self.assertEqual(len(self.app.albums), 3)
            self.assertIn("沿用", self.app.status_var.get())

    def test_saving_during_an_incremental_scan_keeps_results_it_has_not_reached(self):
        from cntag.session import load_session

        with tempfile.TemporaryDirectory() as tmp:
            first, second = self.library_with_albums(tmp, ["a", "b"])
            self.app.library_path = tmp
            # The scan has handed back the first album so far.
            self.app.scanning = True
            self.app._scan_previous = [first, second]
            self.app.albums = [first]
            self.app._mark_session_dirty()
            self.app._save_session_now()
            self.assertEqual([r.group.folder.name for r in load_session(Path(tmp))], ["a", "b"])

            # Canceled or failed before getting to it: the second album comes back on screen.
            self.app._finish_scan(failed=True)
            self.assertEqual(self.app.albums, [first, second])
            self.assertEqual(self.app._scan_previous, [])

    def test_a_completed_scan_does_not_bring_back_results_it_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, dropped = self.library_with_albums(tmp, ["a", "dropped"])
            self.app.library_path = tmp
            self.app.scanning = True
            self.app._scan_previous = [first, dropped]
            self.app.albums = [first]
            self.app._finish_scan()
            self.assertEqual(self.app.albums, [first])

    def test_scan_request_asks_before_touching_existing_results(self):
        self.app.albums = [make_result("matched")]
        with tempfile.TemporaryDirectory() as tmp:
            self.app.library_path = tmp
            with patch("cntag.ui.library.messagebox.askyesnocancel", return_value=None) as ask, \
                 patch.object(self.app, "_start_scan") as start:
                self.app._request_scan()
            ask.assert_called_once()
            start.assert_not_called()                             # Cancel: nothing is lost
            self.assertEqual(len(self.app.albums), 1)

            for answer in (True, False):
                with patch("cntag.ui.library.messagebox.askyesnocancel", return_value=answer), \
                     patch.object(self.app, "_start_scan") as start:
                    self.app._request_scan()
                start.assert_called_once_with(incremental=answer)

            self.app.albums = []
            with patch("cntag.ui.library.messagebox.askyesnocancel") as ask, \
                 patch.object(self.app, "_start_scan") as start:
                self.app._request_scan()
            ask.assert_not_called()                               # nothing to lose, no question
            start.assert_called_once_with(incremental=False)

    def test_results_are_saved_and_restored_for_the_library(self):
        from cntag.session import load_session

        with tempfile.TemporaryDirectory() as tmp:
            first, second = self.library_with_albums(tmp, ["a", "b"])
            second.status = "needs_confirm"
            self.app.library_path = tmp
            self.app.albums = [first, second]
            self.app._mark_session_dirty()
            self.app._save_session_now()
            self.assertEqual(len(load_session(Path(tmp))), 2)

            self.app.albums = []
            self.app._restore_session()
            deadline = time.time() + 5
            while not self.app.albums and time.time() < deadline:
                self.pump(2)
            self.assertEqual([r.group.folder.name for r in self.app.albums], ["a", "b"])
            self.assertEqual(len(self.app.album_tree.get_children()), 2)
            self.assertIn("1", self.app.status_var.get())         # one album still to confirm

    def test_file_renames_reach_the_group(self):
        old_file, new_file = "lib/album1/a.wav", "lib/album1/01 - 晴天.wav"
        result = AlbumResult(group=AlbumGroup(folder=Path("lib/album1"), files=[Path(old_file)],
                                              disc_of={Path(old_file): 1}),
                             status="matched", rows=[make_row(file=old_file)], signature="before")
        self.app.albums = [result]
        report = make_report(moved={old_file: new_file})
        report.succeeded = {old_file}
        with patch("cntag.ui.apply.messagebox.showinfo"), \
             patch("cntag.ui.apply.read_tags", return_value={"title": "晴天"}):
            self.app._finish_apply(report)
        self.assertEqual(result.group.files, [Path(new_file)])
        self.assertEqual(result.group.disc_of, {Path(new_file): 1})
        self.assertEqual(result.signature, "")                    # recomputed at the next save

    # ------------------------------------------------- confirming albums

    def wait_for(self, condition, timeout=5.0):
        deadline = time.time() + timeout
        while not condition() and time.time() < deadline:
            self.pump(2)
        self.pump(3)

    def test_selecting_a_candidate_previews_without_committing(self):
        chosen = Candidate(source="itunes", album_id="1", name="叶惠美", artist="周杰伦",
                           track_count=1, tracks=[{"no": 1, "cd": 1, "name": "晴天"}])
        other = Candidate(source="itunes", album_id="2", name="叶惠美 (Live)", artist="周杰伦",
                          track_count=1, tracks=[{"no": 1, "cd": 1, "name": "晴天 (Live)"}])
        own_rows = [make_row()]
        result = make_result("matched", rows=own_rows, candidates=[chosen, other], chosen=chosen)
        self.app.albums = [result]
        self.app.selected_index = 0
        preview_rows = [make_row(new_title="晴天 (Live)")]
        with patch("cntag.ui.candidates.candidate_rows", return_value=(preview_rows, False)):
            self.app._show_album(result)
            self.app.candidate_tree.selection_set("1")
            self.wait_for(lambda: self.app._preview is not None)

            self.assertIs(self.app._preview["candidate"], other)
            self.assertIn("晴天 (Live)", self.app.compare_tree.item("0", "values")[2])
            self.assertIs(result.rows, own_rows)                  # nothing committed
            self.assertIs(result.chosen, chosen)

            self.app._toggle_row(0)                               # a preview can't be edited
            self.assertTrue(preview_rows[0]["apply"])
            self.assertIn("预览", self.app.status_var.get())

            self.app._use_candidate()                             # picking takes the rows as previewed
            self.assertIs(result.rows, preview_rows)
            self.assertIs(result.chosen, other)
            self.assertIsNone(self.app._preview)

    def test_candidates_show_how_many_file_lengths_they_match(self):
        tracks = [{"no": 1, "cd": 1, "name": "晴天", "duration": 269.0},
                  {"no": 2, "cd": 1, "name": "稻香", "duration": 223.0}]
        cand = Candidate(source="itunes", album_id="1", name="专辑", artist="周杰伦",
                         track_count=2, tracks=tracks)
        result = make_result("needs_confirm", candidates=[cand])
        tagged = [(Path("f0.wav"), {"_duration": 269.4}), (Path("f1.wav"), {"_duration": 300.0})]
        with patch("cntag.ui.candidates.load_tagged", return_value=tagged), \
             patch("cntag.ui.candidates.candidate_rows", return_value=([], True)):
            self.app._show_album(result)
            self.wait_for(lambda: self.app.candidate_tree.set("0", "fit") != "")
        self.assertEqual(self.app.candidate_tree.set("0", "fit"), "1 / 2")

    def test_f6_steps_through_albums_waiting_for_confirmation(self):
        done = make_result("needs_confirm")
        done.applied = True
        self.app.albums = [make_result("matched"), make_result("needs_confirm"), done,
                           make_result("unmatched"), make_result("needs_confirm")]
        self.app.library_path = "lib"
        self.app._refilter_albums()
        visited = []
        with patch.object(self.app, "_show_album"):
            for _ in range(3):
                self.assertTrue(self.app._select_pending(1))
                visited.append(self.app.selected_index)
            self.assertTrue(self.app._select_pending(-1))
            visited.append(self.app.selected_index)
        self.assertEqual(visited, [1, 4, 1, 4])                   # wraps; skips matched, applied, unmatched

        self.app.albums[1].applied = True
        with patch.object(self.app, "_show_album"):
            self.assertFalse(self.app._select_pending(1))         # the selected one is the last left
        self.assertIn("没有", self.app.status_var.get())

    def test_one_album_can_be_applied_while_the_scan_runs(self):
        result = AlbumResult(group=AlbumGroup(folder=Path("lib/Ye Hui Mei"), files=[Path("lib/Ye Hui Mei/a.wav")]),
                             status="matched", rows=[make_row(file="lib/Ye Hui Mei/a.wav")])
        self.app.albums = [result]
        self.app.library_path = "lib"
        self.app.rename_folder_var.set(True)
        self.app._show_rows(result)
        self.app.scanning = True
        self.app._set_apply_state()
        self.assertEqual(str(self.app.apply_album_button["state"]), "normal")
        self.assertEqual(str(self.app.apply_button["state"]), "disabled")   # the whole library waits for the scan

        calls = []

        def fake_apply(rows, rename, **kwargs):
            calls.append((len(rows), kwargs))
            return make_report()

        with patch("cntag.ui.apply.messagebox.askyesno", return_value=True) as ask, \
             patch("cntag.ui.apply.apply_rows", side_effect=fake_apply), \
             patch("cntag.ui.apply.read_tags", return_value={"title": "晴天"}), \
             patch("cntag.ui.apply.messagebox.showinfo") as info:
            self.app._apply_current_album()
            self.wait_for(lambda: not self.app.applying)
        self.assertEqual(calls, [(1, {})])                        # no folder renames during a scan
        self.assertIn("不重命名文件夹", ask.call_args.args[1])
        info.assert_not_called()                                  # one album: status bar, no dialog
        self.assertIn("已写入", self.app.status_var.get())
        self.assertTrue(self.app.scanning)
        self.app.scanning = False

    def test_applying_one_album_moves_on_to_the_next_to_confirm(self):
        current = make_result("matched", rows=[make_row()])
        waiting = make_result("needs_confirm")
        self.app.albums = [current, waiting]
        self.app.library_path = "lib"
        self.app._refilter_albums()
        self.app.album_tree.selection_set("0")
        self.app._on_album_select(None)
        report = make_report()
        report.succeeded = {"lib/album1/a.wav"}
        self.app._advance_after_apply = True
        with patch("cntag.ui.apply.read_tags", return_value={"title": "晴天"}), \
             patch("cntag.ui.apply.messagebox.showinfo"):
            self.app._finish_apply(report)
        self.assertEqual(self.app.selected_index, 1)

    def test_threshold_change_rechecks_rows_the_user_has_not_touched(self):
        auto, manual, low = make_row(conf=0.7), make_row(conf=0.7), make_row(conf=0.4, apply=False)
        manual.manual = True
        matched = make_result("matched", rows=[auto, manual, low])
        waiting_row = make_row(conf=0.7, apply=False)
        waiting = make_result("needs_confirm", rows=[waiting_row])
        applied_row = make_row(conf=0.7, apply=False)
        applied = make_result("matched", rows=[applied_row])
        applied.applied = True
        self.app.albums = [matched, waiting, applied]

        self.app.threshold_var.set("0.80")
        self.app._options_changed()
        self.assertEqual([auto["apply"], manual["apply"], low["apply"]], [False, True, False])
        self.app.threshold_var.set("0.35")
        self.app._options_changed()
        self.assertEqual([auto["apply"], manual["apply"], low["apply"]], [True, True, True])
        self.assertFalse(waiting_row["apply"])                    # still needs confirming
        self.assertFalse(applied_row["apply"])                    # already written
        self.assertIn("2", self.app.status_var.get())

    def test_typed_threshold_is_kept_within_the_offered_range(self):
        for typed, used in (("5", 0.95), ("0.1", 0.3), ("abc", 0.6), ("nan", 0.6), ("0.75", 0.75)):
            self.app.threshold_var.set(typed)
            self.app._options_changed()
            self.assertEqual(self.app._threshold(), used)
            self.assertEqual(self.app.threshold_var.get(), f"{used:.2f}")

    def test_high_confidence_button_leaves_rows_without_changes_unchecked(self):
        unchanged = make_row(conf=0.9, apply=False)
        for field in ("title", "artist", "album"):
            unchanged[f"old_{field}"] = unchanged[f"new_{field}"]   # nothing to write
        changed = make_row(conf=0.9, apply=False)
        result = make_result(rows=[unchanged, changed])
        self.app.albums = [result]
        self.app._show_rows(result)
        self.app._select_high_confidence()
        self.assertEqual([unchanged.apply, changed.apply], [False, True])

    def test_albums_that_could_not_be_looked_up_are_listed_for_retry(self):
        from cntag.ui.library import filter_names

        refused = make_result("unmatched")
        refused.incomplete = True
        self.app.albums = [make_result("unmatched"), refused, make_result("matched")]
        self.app.library_path = "lib"
        self.app._refilter_albums()
        self.assertIn("待重试", self.app.album_tree.item("1", "values")[0])
        self.assertIn("未匹配", self.app.album_tree.item("0", "values")[0])
        self.app.filter_var.set(filter_names()[-1])
        self.app._refilter_albums()
        self.assertEqual(self.app.album_tree.get_children(), ("1",))

    def test_method_column_is_in_words(self):
        from cntag.ui.compare import method_label

        self.assertEqual(method_label("tracknumber+title"), "曲号 + 标题")
        self.assertEqual(method_label("tracknumber-conflict"), "曲号（时长不符）")
        self.assertEqual(method_label("alias-fuzzy(0.87)"), "近似标题")
        self.assertEqual(method_label("something-new"), "something-new")
        row = make_row()
        row["match_method"] = "title-pinyin"
        self.assertEqual(self.app._row_values(row, set())[-1], "标题")

    # ------------------------------------------------------------- updates

    def test_update_is_not_installed_while_files_are_being_written(self):
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            installer = Path(tmp) / "CNTagSetup.exe"
            installer.write_bytes(b"installer")
            self.app.latest_update = SimpleNamespace(download_url="https://example.invalid/setup.exe")
            self.app.applying = True
            with patch("cntag.ui.updates.messagebox.showwarning") as warn, \
                 patch.object(self.app, "_show_update_dialog") as dialog:
                self.app._start_update_download()
            warn.assert_called_once()
            dialog.assert_not_called()

            # The download finishes while a write is still going: keep the installer for later.
            with patch("cntag.ui.updates.subprocess.Popen") as popen:
                self.app._install_update(installer)
            popen.assert_not_called()
            self.assertTrue(self.app.root.winfo_exists())
            self.assertIn("点击圆点安装", self.app.status_var.get())

            # Once the write is done, the next click installs it, saving the session first.
            self.app.applying = False
            order = []
            with patch("cntag.ui.updates.subprocess.Popen", side_effect=lambda *a, **k: order.append("install")), \
                 patch.object(self.app, "_save_session_now", side_effect=lambda: order.append("save")), \
                 patch.object(self.app, "_show_update_dialog") as dialog:
                self.app._start_update_download()
            dialog.assert_not_called()
            self.assertEqual(order, ["save", "install"])


if __name__ == "__main__":
    unittest.main()
