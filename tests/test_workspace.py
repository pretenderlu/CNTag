import _isolate  # noqa: F401
import unittest
from pathlib import Path
from types import SimpleNamespace

from cntag.models import AlbumGroup, AlbumResult, Candidate, Row, Track
from cntag.workspace import Workspace


def result(name="album", status="matched", rows=None, **kwargs) -> AlbumResult:
    folder = Path("lib") / name
    group = AlbumGroup(folder=folder, files=[folder / "a.flac", folder / "b.flac"])
    return AlbumResult(group=group, status=status, rows=rows or [], **kwargs)


def row(name="album", file="a.flac", apply=True, confidence=0.9, **fields) -> Row:
    return Row(file=str(Path("lib") / name / file), apply=apply, confidence=confidence,
               new_title=fields.pop("new_title", "晴天"), old_title="Qing Tian", **fields)


class WorkspaceTests(unittest.TestCase):
    """The result list's logic, with no window involved."""

    def setUp(self):
        self.ws = Workspace()
        self.ws.library_path = "lib"

    def test_checked_rows_and_apply_targets(self):
        a = result("a", rows=[row("a"), row("a", "b.flac", apply=False)])
        b = result("b", rows=[row("b", apply=False)])
        self.ws.albums = [a, b]
        self.assertEqual(self.ws.checked_rows(), [a.rows[0]])
        self.assertEqual(self.ws.apply_targets(), [a])

    def test_status_and_filters(self):
        refused = result("refused", "unmatched", incomplete=True)
        written = result("written", "needs_confirm", applied=True)
        chosen = Candidate(source="itunes", album_id="1", name="七里香", artist="周杰伦", track_count=10)
        found = result("found", "matched", chosen=chosen)
        self.assertEqual([self.ws.status_of(r) for r in (refused, written, found)],
                         ["retry", "applied", "matched"])
        self.assertTrue(self.ws.is_visible(refused, "retry"))
        self.assertTrue(self.ws.is_visible(refused, "unmatched"))
        self.assertFalse(self.ws.is_visible(written, "needs_confirm"))   # applied: no longer waiting
        self.assertTrue(self.ws.is_visible(written, "applied"))
        self.assertTrue(self.ws.is_visible(found, None, "周杰"))          # text matches the chosen album
        self.assertTrue(self.ws.is_visible(found, "matched", "FOUND"))    # ...or the folder, any case
        self.assertFalse(self.ws.is_visible(found, None, "nothing like it"))
        self.ws.albums = [refused, written, found]
        self.assertEqual(self.ws.counts(),
                         {"matched": 1, "needs_confirm": 1, "unmatched": 1, "error": 0, "retry": 1})

    def test_pending_after_steps_and_wraps(self):
        self.ws.albums = [result("0"), result("1", "needs_confirm"), result("2", "needs_confirm", applied=True),
                          result("3", "unmatched"), result("4", "needs_confirm")]
        listed = [0, 1, 2, 3, 4]
        self.assertEqual(self.ws.pending_after(listed), 1)
        self.ws.selected_index = 1
        self.assertEqual(self.ws.pending_after(listed), 4)
        self.ws.selected_index = 4
        self.assertEqual(self.ws.pending_after(listed), 1)             # wraps
        self.assertEqual(self.ws.pending_after(listed, step=-1), 1)
        self.assertEqual(self.ws.pending_after([0, 3, 4]), None)       # 1 is filtered out of the list
        self.ws.albums[1].applied = True
        self.assertIsNone(self.ws.pending_after(listed))               # only the selected one is left

    def test_folder_renames_skip_shared_folders_roots_and_scans(self):
        single = result("Ye Hui Mei", rows=[row("Ye Hui Mei", new_album="叶惠美")])
        part_a = result("flat", rows=[row("flat", new_album="甲")])
        part_b = result("flat", rows=[row("flat", "b.flac", new_album="乙")])
        unchecked = result("other", rows=[row("other", apply=False, new_album="丙")])
        self.ws.albums = [single, part_a, part_b, unchecked]
        self.assertEqual(self.ws.folder_renames(self.ws.albums), {single.group.folder: "叶惠美"})
        self.ws.library_path = str(single.group.folder)                # the library root itself
        self.assertEqual(self.ws.folder_renames([single]), {})
        self.ws.library_path = "lib"
        self.ws.scanning = True
        self.assertEqual(self.ws.folder_renames([single]), {})

    def test_threshold_recheck_leaves_manual_rows_and_unsettled_albums(self):
        auto, manual = row(confidence=0.7), row(file="b.flac", confidence=0.7, manual=True)
        matched = result("m", rows=[auto, manual])
        waiting = result("w", "needs_confirm", rows=[row("w", confidence=0.7, apply=False)])
        self.ws.albums = [matched, waiting]
        self.assertEqual(self.ws.recheck_threshold(0.8), 1)
        self.assertEqual([auto.apply, manual.apply, waiting.rows[0].apply], [False, True, False])
        self.assertEqual(self.ws.recheck_threshold(0.5), 1)
        self.assertTrue(auto.apply)

    def test_apply_then_undo_keeps_results_in_step_with_the_files(self):
        old_dir, new_dir = Path("lib") / "Ye Hui Mei", Path("lib") / "叶惠美"
        old_file, new_file = str(old_dir / "a.flac"), str(new_dir / "01 - 晴天.flac")
        res = result("Ye Hui Mei", rows=[row("Ye Hui Mei")], signature="before")
        res.group.files = [Path(old_file)]
        self.ws.albums = [res]
        reread = []

        applied = SimpleNamespace(moved={old_file: new_file}, moved_folders={str(old_dir): str(new_dir)},
                                  succeeded={old_file}, failures=[])
        self.ws.record_apply(applied, reread.append)
        self.assertEqual((res.rows[0].file, res.group.folder, res.group.files),
                         (new_file, new_dir, [Path(new_file)]))
        self.assertTrue(res.applied)
        self.assertEqual(res.signature, "")                            # files changed: recompute on save
        self.assertEqual(reread, [res.rows[0]])

        undone = SimpleNamespace(moved={new_file: old_file}, moved_folders={str(new_dir): str(old_dir)},
                                 succeeded={new_file}, failures=[])
        self.ws.record_undo(undone, reread.append)
        self.assertEqual((res.rows[0].file, res.group.folder, res.group.files),
                         (old_file, old_dir, [Path(old_file)]))
        self.assertFalse(res.applied)
        self.assertTrue(res.stale)

    def test_failed_rows_are_not_marked_applied(self):
        res = result(rows=[row()])
        self.ws.albums = [res]
        report = SimpleNamespace(moved={}, succeeded=set(), failures=[(res.rows[0].file, "locked")])
        self.ws.record_apply(report, lambda _row: self.fail("a failed row must not be reread"))
        self.assertFalse(res.applied)
        self.assertTrue(res.rows[0].apply)                             # still checked, to try again


class RecordTests(unittest.TestCase):
    def test_rows_reject_fields_that_do_not_exist(self):
        r = Row(file="a.flac")
        r["new_title"] = "晴天"
        self.assertEqual((r.new_title, r.get("new_title"), r["new_title"]), ("晴天",) * 3)
        with self.assertRaises(KeyError):
            r["new_titel"] = "typo"
        with self.assertRaises(KeyError):
            r["nope"]
        self.assertEqual(r.get("nope", "fallback"), "fallback")
        with self.assertRaises(TypeError):
            Row(new_titel="typo")

    def test_rows_and_tracks_load_from_saved_dicts(self):
        r = Row.from_dict({"file": "a", "_manual": True, "apply": True, "left over": 1})
        self.assertTrue(r.manual and r.apply)
        self.assertEqual(Row.from_dict(r.to_dict()), r)
        t = Track.from_dict({"id": "t1", "name": "晴天", "no": 3})
        self.assertEqual((t.cd, t.aliases, t.duration), (1, [], None))
        self.assertIsNot(Track().aliases, Track().aliases)             # no shared default list


if __name__ == "__main__":
    unittest.main()
