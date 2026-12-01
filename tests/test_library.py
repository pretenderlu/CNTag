import _isolate  # noqa: F401
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

from cntag.library import disc_number_from_name, expand_album_groups, group_albums, iter_music_files


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


class DiscNameTests(unittest.TestCase):
    def test_disc_patterns(self):
        for name, expect in (
            ("CD1", 1), ("cd 2", 2), ("CD-3", 3), ("Disc 2", 2), ("disk_1", 1),
            ("碟2", 2), ("第2碟", 2), ("第 3 碟", 3), ("2碟", 2),
        ):
            self.assertEqual(disc_number_from_name(name), expect, name)
        for name in ("Album", "CD", "CD 版", "CD Collection", "discography", ""):
            self.assertIsNone(disc_number_from_name(name), name)


class GroupAlbumsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_cd_subfolders_merge_into_parent(self):
        a = touch(self.root / "Album" / "CD1" / "t1.flac")
        b = touch(self.root / "Album" / "CD2" / "t2.flac")
        other = touch(self.root / "Other" / "o.mp3")

        groups = group_albums(self.root)
        self.assertEqual(len(groups), 2)
        merged = next(g for g in groups if g.folder == self.root / "Album")
        self.assertEqual(set(merged.files), {a, b})
        self.assertEqual(merged.disc_of, {a: 1, b: 2})

        single = next(g for g in groups if g.folder == self.root / "Other")
        self.assertEqual(single.files, [other])
        self.assertEqual(single.disc_of, {})

    def test_disc_2_and_chinese_disc_names(self):
        a = touch(self.root / "A" / "Disc 2" / "x.wav")
        b = touch(self.root / "B" / "第2碟" / "y.flac")
        groups = group_albums(self.root)
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0].disc_of, {a: 2})
        self.assertEqual(groups[1].disc_of, {b: 2})

    def test_loose_files_become_disc_1_when_no_disc1_folder(self):
        loose = touch(self.root / "Album" / "bonus.flac")
        d2 = touch(self.root / "Album" / "CD2" / "t2.flac")
        groups = group_albums(self.root)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].disc_of, {loose: 1, d2: 2})

    def test_loose_files_stay_separate_when_disc1_exists(self):
        loose = touch(self.root / "Album" / "bonus.flac")
        d1 = touch(self.root / "Album" / "CD1" / "t1.flac")
        d2 = touch(self.root / "Album" / "CD2" / "t2.flac")
        groups = group_albums(self.root)
        self.assertEqual(len(groups), 2)
        merged = next(g for g in groups if set(g.files) == {d1, d2})
        self.assertEqual(merged.disc_of, {d1: 1, d2: 2})
        loose_group = next(g for g in groups if g.files == [loose])
        self.assertEqual(loose_group.folder, self.root / "Album")

    def test_hidden_and_system_dirs_are_skipped(self):
        touch(self.root / ".hidden" / "x.mp3")
        touch(self.root / "$RECYCLE.BIN" / "y.mp3")
        touch(self.root / "@eaDir" / "z.mp3")
        touch(self.root / ".DS_Store_dir" / "w.mp3")
        keep = touch(self.root / "Album" / "ok.flac")
        self.assertEqual(list(iter_music_files(self.root)), [keep])

    def test_groups_sorted_by_folder(self):
        touch(self.root / "b" / "x.mp3")
        touch(self.root / "a" / "y.mp3")
        groups = group_albums(self.root)
        self.assertEqual([g.folder for g in groups], [self.root / "a", self.root / "b"])

    def test_expand_splits_flat_folder_with_multiple_albums_and_singles(self):
        files = [
            touch(self.root / "Jay Chou" / f"t{i}.flac")
            for i in range(1, 6)
        ]
        tag_map = {
            files[0]: {"artist": "Jay Chou", "album": "Fantasy"},
            files[1]: {"artist": "Jay Chou", "album": "Fantasy"},
            files[2]: {"artist": "Jay Chou", "album": "Ye Hui Mei"},
            files[3]: {"artist": "Jay Chou", "album": "Ye Hui Mei"},
            files[4]: {"artist": "Jay Chou", "album": "Mojito - Single"},
        }
        groups = group_albums(self.root)
        with patch("cntag.library.read_audio", side_effect=lambda p: tag_map.get(p, {})):
            expanded = expand_album_groups(groups, root=self.root)
        self.assertEqual(len(expanded), 3)
        by_label = {g.label: g for g in expanded}
        self.assertEqual(by_label["Fantasy"].kind, "album")
        self.assertEqual(len(by_label["Fantasy"].files), 2)
        self.assertEqual(by_label["Ye Hui Mei"].kind, "album")
        self.assertEqual(len(by_label["Ye Hui Mei"].files), 2)
        singles = next(g for g in expanded if g.kind == "artist_singles")
        self.assertEqual(singles.files, [files[4]])
        self.assertEqual(singles.artist_hint, "Jay Chou")

    def test_expand_detects_single_artist_singles_folder(self):
        files = [
            touch(self.root / "Eason Chan" / f"s{i}.flac")
            for i in range(1, 4)
        ]
        tag_map = {
            files[0]: {"artist": "Eason Chan", "album": "Single A"},
            files[1]: {"artist": "Eason Chan", "album": "Single B"},
            files[2]: {"artist": "Eason Chan", "album": "Single C"},
        }
        groups = group_albums(self.root)
        with patch("cntag.library.read_audio", side_effect=lambda p: tag_map.get(p, {})):
            expanded = expand_album_groups(groups, root=self.root)
        self.assertEqual(len(expanded), 1)
        self.assertEqual(expanded[0].kind, "artist_singles")
        self.assertEqual(expanded[0].artist_hint, "Eason Chan")

    def test_expand_infers_parent_artist_hint_ignoring_generic_roots(self):
        f1 = touch(self.root / "Jay Chou" / "Fantasy" / "01.flac")
        f2 = touch(self.root / "Music" / "Fantasy" / "01.flac")
        groups = group_albums(self.root)
        with patch("cntag.library.read_audio", return_value={"album": "Fantasy"}):
            expanded = expand_album_groups(groups, root=self.root)
        by_folder = {g.folder: g for g in expanded}
        self.assertEqual(by_folder[f1.parent].artist_hint, "Jay Chou")
        self.assertEqual(by_folder[f2.parent].artist_hint, "")

    def test_walk_reports_progress_and_can_be_canceled(self):
        import threading

        for i in range(450):
            touch(self.root / f"Album {i // 50}" / f"{i:03d}.flac")
        seen = []
        groups = group_albums(self.root, progress=seen.append)
        self.assertEqual(sum(len(g.files) for g in groups), 450)
        self.assertEqual(seen, [200, 400, 450])

        cancel = threading.Event()
        cancel.set()
        self.assertEqual(group_albums(self.root, cancel=cancel), [])

    def test_tag_reading_reports_progress_and_can_be_canceled(self):
        import threading

        for album in ("A", "B", "C"):
            for i in (1, 2):
                touch(self.root / album / f"{i}.flac")
        groups = group_albums(self.root)
        cancel = threading.Event()
        read = []

        def reader(path):
            read.append(path)
            if len(read) == 2:        # the user cancels while the first folder is being read
                cancel.set()
            return {"album": "X", "artist": "Y"}

        progress = []
        with patch("cntag.library.read_audio", side_effect=reader):
            expanded = expand_album_groups(groups, root=self.root, cancel=cancel,
                                           progress=lambda done, total: progress.append((done, total)))
        self.assertEqual(len(read), 2)            # the other folders were never opened
        self.assertEqual(len(expanded), 1)
        self.assertEqual(progress, [(0, 6)])


if __name__ == "__main__":
    unittest.main()
