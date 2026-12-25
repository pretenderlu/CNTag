import _isolate  # noqa: F401
import os
import tempfile
import unittest
from pathlib import Path

from cntag import session
from cntag.models import AlbumGroup, AlbumResult, Candidate, Row


def make_file(path: Path, content: bytes = b"audio") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def make_result(folder: Path, names=("01.flac", "02.flac"), status="matched", **kwargs) -> AlbumResult:
    files = [make_file(folder / name) for name in names]
    result = AlbumResult(group=AlbumGroup(folder=folder, files=files), status=status, **kwargs)
    result.signature = session.files_signature(files)
    return result


def save(library: Path, results: list[AlbumResult]) -> None:
    """Save the way the app does: snapshots taken first, then written."""
    session.write_session(library, [session.snapshot_result(r) for r in results])


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.library = Path(self.tmp.name) / "library"

    def test_round_trip_keeps_rows_candidates_and_choice(self):
        chosen = Candidate(source="musicbrainz", album_id="r1", name="叶惠美", artist="周杰伦",
                           track_count=1, tracks=[{"id": "t1", "name": "晴天", "no": 3, "cd": 1}])
        other = Candidate(source="itunes", album_id="9", name="叶惠美 (Live)", artist="周杰伦", track_count=1)
        result = make_result(self.library / "Ye Hui Mei", status="needs_confirm",
                             rows=[{"file": "x", "apply": False, "new_title": "晴天", "confidence": 0.9}],
                             candidates=[other, chosen], chosen=chosen)
        result.group.disc_of = {result.group.files[0]: 2}
        result.group.artist_hint = "Jay Chou"
        save(self.library, [result])

        loaded = session.load_session(self.library)
        self.assertEqual(len(loaded), 1)
        back = loaded[0]
        self.assertEqual(back.group, result.group)
        self.assertEqual([row.to_dict() for row in back.rows],
                         [Row.from_dict(row).to_dict() for row in result.rows])
        self.assertEqual([c.album_id for c in back.candidates], ["9", "r1"])
        self.assertIs(back.chosen, back.candidates[1])      # the UI marks the choice by identity
        self.assertEqual(back.chosen.tracks[0]["name"], "晴天")
        self.assertEqual(back.status, "needs_confirm")

    def test_matched_result_keeps_only_its_chosen_candidate(self):
        chosen = Candidate(source="itunes", album_id="1", name="七里香", artist="周杰伦", track_count=10)
        extras = [Candidate(source="itunes", album_id=str(i), name="x", artist="y", track_count=1)
                  for i in range(2, 6)]
        result = make_result(self.library / "a", candidates=[chosen, *extras], chosen=chosen)
        data = session.snapshot_result(result)
        self.assertEqual([c.album_id for c in data["candidates"]], ["1"])
        self.assertEqual(data["chosen"], 0)

    def test_results_whose_files_changed_are_dropped(self):
        kept = make_result(self.library / "kept")
        changed = make_result(self.library / "changed")
        removed = make_result(self.library / "removed")
        save(self.library, [kept, changed, removed])

        make_file(changed.group.files[0], b"retagged elsewhere")
        removed.group.files[1].unlink()
        loaded = session.load_session(self.library)
        self.assertEqual([r.group.folder.name for r in loaded], ["kept"])
        self.assertEqual(len(session.load_session(self.library, only_current=False)), 3)

    def test_same_size_edit_is_noticed_by_modification_time(self):
        result = make_result(self.library / "a")
        path = result.group.files[0]
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
        self.assertFalse(session.is_current(result))

    def test_missing_or_foreign_session_is_empty(self):
        self.assertEqual(session.load_session(self.library), [])
        path = session.session_path(self.library)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"version": 999, "results": [{}]}', encoding="utf-8")
        self.assertEqual(session.load_session(self.library), [])
        path.write_text("not json", encoding="utf-8")
        self.assertEqual(session.load_session(self.library), [])

    def test_each_library_has_its_own_session(self):
        other = Path(self.tmp.name) / "other"
        save(self.library, [make_result(self.library / "a")])
        self.assertEqual(session.load_session(other), [])
        self.assertNotEqual(session.session_path(self.library), session.session_path(other))

    def test_incremental_plan(self):
        matched = make_result(self.library / "matched")
        confirm = make_result(self.library / "confirm", status="needs_confirm")
        applied = make_result(self.library / "applied", status="matched", applied=True)
        unmatched = make_result(self.library / "unmatched", status="unmatched")
        failed = make_result(self.library / "failed", status="error")
        undone = make_result(self.library / "undone", stale=True)
        refused = make_result(self.library / "refused", status="needs_confirm", incomplete=True)
        changed = make_result(self.library / "changed")
        grown = make_result(self.library / "grown")
        # One folder that was split into two albums.
        split_a = make_result(self.library / "flat", names=("a1.flac", "a2.flac"))
        split_b = make_result(self.library / "flat", names=("b1.flac", "b2.flac"))
        previous = [matched, confirm, applied, unmatched, failed, undone, refused,
                    changed, grown, split_a, split_b]

        make_file(changed.group.files[0], b"edited")
        new_file = make_file(grown.group.folder / "03.flac")
        brand_new = AlbumGroup(folder=self.library / "new", files=[make_file(self.library / "new" / "01.flac")])

        def folder_group(*results, extra=()):
            files = sorted([f for r in results for f in r.group.files] + list(extra))
            return AlbumGroup(folder=results[0].group.folder, files=files)

        groups = [folder_group(matched), folder_group(confirm), folder_group(applied),
                  folder_group(unmatched), folder_group(failed), folder_group(undone),
                  folder_group(refused),
                  folder_group(changed), folder_group(grown, extra=[new_file]),
                  folder_group(split_a, split_b), brand_new]
        plan = session.plan_incremental(groups, previous)

        kept = [item for item in plan if isinstance(item, AlbumResult)]
        rescanned = [item.folder.name for item in plan if isinstance(item, AlbumGroup)]
        self.assertEqual(kept, [matched, confirm, applied, split_a, split_b])
        self.assertEqual(rescanned, ["unmatched", "failed", "undone", "refused", "changed", "grown", "new"])


if __name__ == "__main__":
    unittest.main()
