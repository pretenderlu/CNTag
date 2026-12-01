import _isolate  # noqa: F401
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from cntag import history
from cntag.models import Row
from cntag.tags import read_tags


def make_wav(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00" * 400)
    return path


def row(path, apply=True, **new):
    r = {"file": str(path), "apply": apply,
         "old_title": "", "old_artist": "", "old_album": "",
         "old_albumartist": "", "old_genre": "",
         "old_tracknumber": "", "old_discnumber": ""}
    for f in ("title", "artist", "album", "albumartist", "genre",
              "tracknumber", "discnumber"):
        r[f"new_{f}"] = new.get(f, "")
    return Row.from_dict(r)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.history_dir = self.dir / "history"

    def test_apply_then_undo_restores_tags_and_filename(self):
        path = make_wav(self.dir / "old.wav")
        history.write_tags(path, {"title": "Old", "artist": "A", "genre": "Pop"})
        report = history.apply_rows(
            [row(path, title="晴天", artist="周杰伦", genre="", tracknumber="4")],
            rename=True, history_dir=self.history_dir)

        self.assertEqual(report.ok, 1)
        self.assertEqual(report.renamed, 1)
        self.assertEqual(report.moved, {str(path): str(self.dir / "04 - 晴天.wav")})
        self.assertFalse(path.exists())
        new_path = self.dir / "04 - 晴天.wav"
        self.assertTrue(new_path.exists())
        self.assertIsNotNone(report.history_path)

        data = history.load_history(report.history_path)
        self.assertFalse(data["undone"])
        self.assertEqual(len(data["entries"]), 1)
        # Only fields that were actually written are captured.
        self.assertEqual(data["entries"][0]["old_tags"]["title"], "Old")
        self.assertEqual(data["entries"][0]["old_tags"]["artist"], "A")
        self.assertNotIn("genre", data["entries"][0]["old_tags"])
        self.assertIsNone(data["entries"][0]["old_tags"]["tracknumber"])

        undo_report = history.undo(report.history_path)
        self.assertEqual(undo_report.failures, [])
        self.assertTrue(path.exists())
        tags = read_tags(path)
        self.assertEqual(tags["title"], "Old")
        self.assertEqual(tags["artist"], "A")
        self.assertEqual(tags["genre"], "Pop")
        # Fields that were absent before the apply must be deleted, not blanked.
        self.assertEqual(tags["tracknumber"], "")
        self.assertTrue(history.load_history(report.history_path)["undone"])

    def test_history_written_after_each_file(self):
        """A crash (exception on file 2) still leaves an accurate log for file 1."""
        good = make_wav(self.dir / "good.wav")
        bad = make_wav(self.dir / "bad.wav")
        real_write = history.write_tags

        def flaky(path, new_tags, rename=False):
            if Path(path).name == "bad.wav":
                raise RuntimeError("boom")
            return real_write(path, new_tags, rename=rename)

        with patch("cntag.history.write_tags", side_effect=flaky):
            report = history.apply_rows(
                [row(good, title="A"), row(bad, title="B")],
                rename=False, history_dir=self.history_dir)

        self.assertEqual(report.ok, 1)
        self.assertEqual(len(report.failures), 1)
        self.assertIsNotNone(report.history_path)
        data = history.load_history(report.history_path)
        self.assertEqual([e["original"] for e in data["entries"]], [str(good)])

    def test_no_history_when_nothing_written(self):
        report = history.apply_rows([row(self.dir / "missing.wav")],
                                    rename=False, history_dir=self.history_dir)
        self.assertIsNone(report.history_path)
        self.assertFalse(self.history_dir.exists())

    def test_undo_missing_current_is_failure(self):
        path = make_wav(self.dir / "x.wav")
        report = history.apply_rows([row(path, title="新")], rename=False,
                                    history_dir=self.history_dir)
        path.unlink()
        undo_report = history.undo(report.history_path)
        self.assertEqual(len(undo_report.failures), 1)
        self.assertEqual(undo_report.ok, 0)

    def test_undo_is_retryable_after_failure(self):
        """A failed entry stays pending; fixing the blocker and retrying
        completes the undo and only then marks the record undone."""
        path = make_wav(self.dir / "r.wav")
        history.write_tags(path, {"title": "Old"})
        report = history.apply_rows([row(path, title="新标题", tracknumber="1")],
                                    rename=True, history_dir=self.history_dir)
        renamed = self.dir / "01 - 新标题.wav"
        blocker = make_wav(path)  # occupy the original name
        first = history.undo(report.history_path)
        self.assertEqual(len(first.failures), 1)
        self.assertFalse(history.load_history(report.history_path)["undone"])
        blocker.unlink()
        second = history.undo(report.history_path)
        self.assertEqual(second.failures, [])
        self.assertEqual(second.moved, {str(renamed): str(path)})
        self.assertTrue(path.exists())
        self.assertEqual(read_tags(path)["title"], "Old")
        self.assertTrue(history.load_history(report.history_path)["undone"])
        with self.assertRaises(ValueError):
            history.undo(report.history_path)

    def test_undo_when_original_name_taken_keeps_file_but_restores_tags(self):
        path = make_wav(self.dir / "t.wav")
        history.write_tags(path, {"title": "Old"})
        report = history.apply_rows([row(path, title="新标题", tracknumber="1")],
                                    rename=True, history_dir=self.history_dir)
        renamed = self.dir / "01 - 新标题.wav"
        self.assertTrue(renamed.exists())
        # Recreate a file at the original name — undo must not clobber it.
        make_wav(path)
        undo_report = history.undo(report.history_path)
        self.assertEqual(len(undo_report.failures), 1)
        self.assertTrue(renamed.exists())
        self.assertEqual(read_tags(renamed)["title"], "Old")

    def test_double_undo_raises(self):
        path = make_wav(self.dir / "d.wav")
        report = history.apply_rows([row(path, title="A")], rename=False,
                                    history_dir=self.history_dir)
        history.undo(report.history_path)
        with self.assertRaises(ValueError):
            history.undo(report.history_path)

    def test_list_history_newest_first(self):
        import time
        for i in range(2):
            p = make_wav(self.dir / f"f{i}.wav")
            history.apply_rows([row(p, title=f"T{i}")], rename=False,
                               history_dir=self.history_dir)
            time.sleep(0.01)
        records = history.list_history(self.history_dir)
        self.assertEqual(len(records), 2)
        self.assertEqual([r.file_count for r in records], [1, 1])
        self.assertGreaterEqual(records[0].created, records[1].created)
        self.assertFalse(any(r.undone for r in records))

    def test_succeeded_tracks_unrenamed_apply_and_undo(self):
        path = make_wav(self.dir / "stay.wav")
        history.write_tags(path, {"title": "Old"})
        report = history.apply_rows([row(path, title="新标题")],
                                    rename=False, history_dir=self.history_dir)
        self.assertIn(str(path), report.succeeded)
        self.assertEqual(report.moved, {})
        undo_report = history.undo(report.history_path)
        self.assertIn(str(path), undo_report.succeeded)
        self.assertEqual(read_tags(path)["title"], "Old")

    def test_case_only_rename_undo_succeeds(self):
        path = make_wav(self.dir / "01 - hello.wav")
        history.write_tags(path, {"title": "hello", "tracknumber": "1"})
        report = history.apply_rows([row(path, title="HELLO", tracknumber="1")],
                                    rename=True, history_dir=self.history_dir)
        self.assertEqual(report.failures, [])
        self.assertEqual(report.renamed, 1)
        undo_report = history.undo(report.history_path)
        self.assertEqual(undo_report.failures, [])
        self.assertEqual(read_tags(path)["title"], "hello")

    def test_multi_disc_same_dir_rename_prefixes_disc_number(self):
        p1 = make_wav(self.dir / "d1.wav")
        p2 = make_wav(self.dir / "d2.wav")
        report = history.apply_rows(
            [
                row(p1, title="序曲", tracknumber="1", discnumber="1"),
                row(p2, title="序曲", tracknumber="1", discnumber="2"),
            ],
            rename=True,
            history_dir=self.history_dir,
        )
        self.assertEqual(report.failures, [])
        self.assertTrue((self.dir / "1-01 - 序曲.wav").is_file())
        self.assertTrue((self.dir / "2-01 - 序曲.wav").is_file())
        undo_report = history.undo(report.history_path)
        self.assertEqual(undo_report.failures, [])
        self.assertTrue(p1.is_file() and p2.is_file())

    def test_write_history_retries_transient_permission_error(self):
        target = self.history_dir / "retry.json"
        self.history_dir.mkdir(parents=True, exist_ok=True)
        real_replace = history.os.replace
        attempts = {"n": 0}

        def flaky_replace(src, dst):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise PermissionError(13, "Access is denied", str(src), 5, str(dst))
            return real_replace(src, dst)

        with patch("cntag.history.os.replace", side_effect=flaky_replace), \
             patch("cntag.history.time.sleep"):
            history._write_history(target, {"version": 1, "entries": []})

        self.assertEqual(attempts["n"], 3)
        self.assertTrue(target.is_file())
        self.assertEqual(list(self.history_dir.glob("*.tmp")), [])

    def test_apply_and_undo_with_folder_rename_and_multidisc(self):
        album_dir = self.dir / "Common Jasmin Orange"
        track_path = make_wav(album_dir / "CD1" / "01 - old.wav")
        history.write_tags(track_path, {"title": "Old", "album": "Common Jasmin Orange", "tracknumber": "1"})

        report = history.apply_rows(
            [row(track_path, title="我的地盘", album="七里香", tracknumber="1")],
            rename=True,
            history_dir=self.history_dir,
            folder_renames={album_dir: "七里香"},
        )
        new_dir = self.dir / "七里香"
        new_file = new_dir / "CD1" / "01 - 我的地盘.wav"
        self.assertEqual(report.failures, [])
        self.assertEqual(report.folders_renamed, 1)
        self.assertEqual(report.moved_folders, {str(album_dir): str(new_dir)})
        self.assertEqual(report.moved, {str(track_path): str(new_file)})
        self.assertFalse(album_dir.exists())
        self.assertTrue(new_file.is_file())

        undo_report = history.undo(report.history_path)
        self.assertEqual(undo_report.failures, [])
        self.assertEqual(undo_report.folders_renamed, 1)
        self.assertEqual(undo_report.moved_folders, {str(new_dir): str(album_dir)})
        self.assertTrue(track_path.is_file())
        self.assertFalse(new_dir.exists())
        self.assertEqual(read_tags(track_path)["title"], "Old")
        self.assertEqual(read_tags(track_path)["album"], "Common Jasmin Orange")

    def test_folder_rename_collision_appends_counter_and_undoes(self):
        existing = self.dir / "七里香"
        existing.mkdir()
        album_dir = self.dir / "Qi Li Xiang"
        f = make_wav(album_dir / "01.wav")
        report = history.apply_rows(
            [row(f, title="七里香", album="七里香")],
            rename=False,
            history_dir=self.history_dir,
            folder_renames={album_dir: "七里香"},
        )
        renamed_dir = self.dir / "七里香 (2)"
        self.assertTrue(renamed_dir.is_dir())
        self.assertEqual(report.moved_folders, {str(album_dir): str(renamed_dir)})
        undo_report = history.undo(report.history_path)
        self.assertEqual(undo_report.failures, [])
        self.assertTrue(album_dir.is_dir())
        self.assertFalse(renamed_dir.exists())

    def test_folder_rename_undo_is_retryable_when_original_dir_taken(self):
        album_dir = self.dir / "OldAlbum"
        f = make_wav(album_dir / "01.wav")
        history.write_tags(f, {"title": "Old"})
        report = history.apply_rows(
            [row(f, title="新歌", album="新专辑")],
            rename=True,
            history_dir=self.history_dir,
            folder_renames={album_dir: "新专辑"},
        )
        new_dir = self.dir / "新专辑"
        self.assertTrue(new_dir.is_dir())

        # Occupy the original folder name so folder restore fails while file restore succeeds.
        album_dir.mkdir()
        first = history.undo(report.history_path)
        self.assertEqual(len(first.failures), 1)
        self.assertEqual(first.ok, 1)
        self.assertTrue((new_dir / "01.wav").is_file())
        self.assertEqual(read_tags(new_dir / "01.wav")["title"], "Old")
        records = history.list_history(self.history_dir)
        self.assertFalse(records[0].undone)
        self.assertEqual(records[0].pending, 1)

        # Remove blocker and retry undo.
        album_dir.rmdir()
        second = history.undo(report.history_path)
        self.assertEqual(second.failures, [])
        self.assertEqual(second.folders_renamed, 1)
        self.assertTrue(f.is_file())
        self.assertFalse(new_dir.exists())
        self.assertTrue(history.list_history(self.history_dir)[0].undone)

    def test_rename_failure_after_tags_written_stays_undoable(self):
        """Tags are saved before the rename; a failed rename must not lose the undo record."""
        path = make_wav(self.dir / "01 - Qing Tian.wav")
        history.write_tags(path, {"title": "Qing Tian"})
        with patch("cntag.tags.rename_with_retry", side_effect=PermissionError("locked")):
            report = history.apply_rows([row(path, title="晴天", tracknumber="1")],
                                        rename=True, history_dir=self.history_dir)

        self.assertEqual(read_tags(path)["title"], "晴天")
        self.assertEqual(report.ok, 1)
        self.assertEqual(report.renamed, 0)
        self.assertIn(str(path), report.succeeded)
        self.assertEqual(len(report.failures), 1)
        self.assertIn("rename failed", report.failures[0][1])
        self.assertIsNotNone(report.history_path)

        undo_report = history.undo(report.history_path)
        self.assertEqual(undo_report.failures, [])
        self.assertEqual(read_tags(path)["title"], "Qing Tian")

    def test_entry_is_logged_before_the_file_is_written(self):
        path = make_wav(self.dir / "ahead.wav")
        real_write = history.write_tags
        logged_before_write = []

        def spy(target, new_tags, **kwargs):
            logs = list(self.history_dir.glob("*.jsonl"))
            logged_before_write.append(
                [e["original"] for e in history.load_history(logs[0])["entries"]] if logs else [])
            return real_write(target, new_tags, **kwargs)

        with patch("cntag.history.write_tags", side_effect=spy):
            history.apply_rows([row(path, title="新")], rename=False, history_dir=self.history_dir)
        self.assertEqual(logged_before_write, [[str(path)]])

    def test_failed_write_that_changed_the_file_keeps_its_entry(self):
        path = make_wav(self.dir / "partial.wav")
        history.write_tags(path, {"title": "Old"})
        real_write = history.write_tags

        def write_then_fail(target, new_tags, **kwargs):
            real_write(target, new_tags, **kwargs)
            raise OSError("disk hiccup after save")

        with patch("cntag.history.write_tags", side_effect=write_then_fail):
            report = history.apply_rows([row(path, title="新")], rename=False,
                                        history_dir=self.history_dir)
        self.assertEqual(report.ok, 0)
        self.assertEqual(len(report.failures), 1)
        self.assertIsNotNone(report.history_path)
        history.undo(report.history_path)
        self.assertEqual(read_tags(path)["title"], "Old")

    def test_log_is_appended_not_rewritten(self):
        paths = [make_wav(self.dir / f"n{i}.wav") for i in range(3)]
        report = history.apply_rows([row(p, title=f"标题{i}") for i, p in enumerate(paths)],
                                    rename=False, history_dir=self.history_dir)
        lines = report.history_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["type"] for line in lines],
                         ["header", "file", "file", "file"])
        history.undo(report.history_path)
        after = report.history_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(after[:4], lines)
        self.assertEqual([json.loads(line)["type"] for line in after[4:]], ["undone"] * 3)

    def test_torn_last_line_is_ignored(self):
        path = make_wav(self.dir / "torn.wav")
        history.write_tags(path, {"title": "Old"})
        report = history.apply_rows([row(path, title="新")], rename=False,
                                    history_dir=self.history_dir)
        with report.history_path.open("a", encoding="utf-8") as handle:
            handle.write('{"type": "file", "id": 9, "orig')
        self.assertEqual(len(history.load_history(report.history_path)["entries"]), 1)
        history.undo(report.history_path)
        self.assertEqual(read_tags(path)["title"], "Old")

    def test_legacy_json_history_is_listed_and_undone(self):
        path = make_wav(self.dir / "legacy.wav")
        history.write_tags(path, {"title": "新标题"})
        self.history_dir.mkdir(parents=True)
        legacy = self.history_dir / "20250101-000000-000000.json"
        legacy.write_text(json.dumps({
            "version": 1, "created": "2025-01-01T00:00:00", "undone": False,
            "entries": [{"original": str(path), "current": str(path),
                         "old_tags": {"title": "Old"}, "undone": False}],
            "folder_entries": [],
        }, ensure_ascii=False), encoding="utf-8")

        records = history.list_history(self.history_dir)
        self.assertEqual([(r.file_count, r.pending, r.undone) for r in records], [(1, 1, False)])
        report = history.undo(legacy)
        self.assertEqual(report.ok, 1)
        self.assertEqual(read_tags(path)["title"], "Old")
        self.assertTrue(json.loads(legacy.read_text(encoding="utf-8"))["undone"])
        self.assertTrue(history.list_history(self.history_dir)[0].undone)


if __name__ == "__main__":
    unittest.main()
