import _isolate  # noqa: F401
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from cntag.tags import (
    TAG_FIELDS,
    NUMBER_FIELDS,
    read_audio,
    read_tags,
    sanitize_filename,
    build_track_filename,
    write_tags,
)


def make_wav(path: Path, seconds: float = 0.05, rate: int = 8000) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00" * int(rate * seconds) * 2)
    return path


def make_flac(path: Path) -> Path:
    """Minimal FLAC: signature + one STREAMINFO metadata block.

    STREAMINFO (34 bytes): min/max blocksize (4096), min/max framesize (0),
    then 8 bytes packing sample-rate:channels:bps:total-samples, then a
    16-byte (zeroed) MD5. mutagen only needs this to open the file; the
    file has no audio frames, which tag writing doesn't require."""
    streaminfo = struct.pack(">HH", 4096, 4096) + b"\x00" * 6
    packed = (44100 << 44) | (1 << 41) | (15 << 36)
    streaminfo += packed.to_bytes(8, "big") + b"\x00" * 16
    header = b"\x80" + len(streaminfo).to_bytes(3, "big")  # last-block | type 0
    path.write_bytes(b"fLaC" + header + streaminfo)
    return path


class ReadWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_flac_fixture_is_parseable(self):
        from mutagen.flac import FLAC
        path = make_flac(self.dir / "a.flac")
        self.assertIsNotNone(FLAC(str(path)))

    def test_wav_read_write_read(self):
        path = make_wav(self.dir / "raw.wav")
        self.assertEqual(read_tags(path), {f: "" for f in TAG_FIELDS + NUMBER_FIELDS})

        write_tags(path, {"title": "晴天", "artist": "周杰伦",
                          "album": "叶惠美", "tracknumber": "4"})
        tags = read_tags(path)
        self.assertEqual(tags["title"], "晴天")
        self.assertEqual(tags["artist"], "周杰伦")
        self.assertEqual(tags["album"], "叶惠美")
        self.assertEqual(tags["tracknumber"], "4")
        self.assertEqual(tags["discnumber"], "")

    def test_wav_delete_field(self):
        path = make_wav(self.dir / "del.wav")
        write_tags(path, {"title": "X", "artist": "Y"})
        write_tags(path, {"artist": None})          # what undo does for a field that was absent
        tags = read_tags(path)
        self.assertEqual(tags["title"], "X")
        self.assertEqual(tags["artist"], "")

    def test_flac_read_write_rename(self):
        path = make_flac(self.dir / "04 - Old Title.flac")
        write_tags(path, {"title": "七里香", "tracknumber": "4"})
        tags = read_tags(path)
        self.assertEqual(tags["title"], "七里香")

        new_path = write_tags(path, {"title": "晴天", "tracknumber": "5"}, rename=True)
        self.assertEqual(new_path.name, "05 - 晴天.flac")
        self.assertTrue(new_path.exists())
        self.assertFalse(path.exists())

    def test_write_tags_none_deletes_field(self):
        path = make_wav(self.dir / "none.wav")
        write_tags(path, {"genre": "Pop", "title": "A"})
        write_tags(path, {"genre": None})
        self.assertEqual(read_tags(path)["genre"], "")
        self.assertEqual(read_tags(path)["title"], "A")

    def test_wav_empty_string_does_not_overwrite_existing_tag(self):
        path = make_wav(self.dir / "empty.wav")
        write_tags(path, {"title": "原曲名", "artist": "周杰伦"})
        write_tags(path, {"title": "", "artist": "新歌手"})
        tags = read_tags(path)
        self.assertEqual(tags["title"], "原曲名")
        self.assertEqual(tags["artist"], "新歌手")

    def test_case_only_rename_does_not_append_counter(self):
        path = make_wav(self.dir / "01 - abc.wav")
        new_path = write_tags(path, {"title": "ABC", "tracknumber": "1"}, rename=True)
        self.assertEqual(new_path.name, "01 - ABC.wav")
        self.assertTrue(new_path.exists())

    def test_read_duration_for_wav_and_missing_file(self):
        path = make_wav(self.dir / "dur.wav", seconds=0.5, rate=8000)
        dur = read_audio(path).get("_duration")
        self.assertIsNotNone(dur)
        self.assertAlmostEqual(dur, 0.5, places=1)
        self.assertIsNone(read_audio(self.dir / "missing.wav"))

    def test_read_identifiers_from_wav_and_flac(self):
        from mutagen.flac import FLAC
        from mutagen.id3 import TSRC, TXXX
        from mutagen.wave import WAVE

        wav_path = make_wav(self.dir / "ids.wav")
        w = WAVE(str(wav_path))
        w.add_tags()
        w.tags.add(TSRC(encoding=3, text="twk970400102"))
        w.tags.add(TXXX(encoding=3, desc="MusicBrainz Album Id", text="rel-123"))
        w.save()
        self.assertEqual(
            read_audio(wav_path)["_ids"],
            {"isrc": "TWK970400102", "mb_album_id": "rel-123"},
        )

        flac_path = make_flac(self.dir / "ids.flac")
        fl = FLAC(str(flac_path))
        fl["isrc"] = "USRC17607839"
        fl["musicbrainz_albumid"] = "rel-456"
        fl["barcode"] = "4710000000012"
        fl.save()
        self.assertEqual(
            read_audio(flac_path)["_ids"],
            {"isrc": "USRC17607839", "mb_album_id": "rel-456", "barcode": "4710000000012"},
        )

    def test_read_audio_opens_each_file_once_and_remembers_it(self):
        from unittest.mock import patch

        from cntag import tags

        tags.clear_read_cache()
        flac = make_flac(self.dir / "one.flac")
        write_tags(flac, {"title": "晴天", "isrc": "TWK970400102"})
        wav = make_wav(self.dir / "one.wav", seconds=1.0)
        write_tags(wav, {"title": "七里香"})

        real_open = tags.MutagenFile
        opened = []
        with patch.object(tags, "MutagenFile", side_effect=lambda *a, **k: opened.append(a) or real_open(*a, **k)):
            info = tags.read_audio(flac)
            again = tags.read_audio(flac)
        self.assertEqual(len(opened), 1)                       # tags, duration and IDs from one open; then cached
        self.assertEqual(info["title"], "晴天")
        self.assertEqual(info["_ids"], {"isrc": "TWK970400102"})
        self.assertEqual(again, info)
        again["title"] = "mutated"                             # callers get their own copy
        self.assertEqual(tags.read_audio(flac)["title"], "晴天")

        wav_info = tags.read_audio(wav)
        self.assertEqual((wav_info["title"], wav_info["_duration"]), ("七里香", 1.0))

    def test_read_audio_sees_writes_and_renames(self):
        from cntag import tags

        path = make_wav(self.dir / "01 - old.wav")
        write_tags(path, {"title": "Old", "tracknumber": "1"})
        self.assertEqual(tags.read_audio(path)["title"], "Old")
        renamed = write_tags(path, {"title": "新标题"}, rename=True)
        self.assertEqual(renamed.name, "01 - 新标题.wav")
        self.assertEqual(tags.read_audio(renamed)["title"], "新标题")
        self.assertIsNone(tags.read_audio(path))               # the old name is gone, not served from memory


class FilenameTests(unittest.TestCase):
    def test_sanitize_strips_illegal_chars(self):
        self.assertEqual(sanitize_filename('a/b:c*d?"e<>f|g'), "abcdefg")
        self.assertEqual(sanitize_filename(" name. "), "name")
        self.assertEqual(sanitize_filename("CON"), "CON_")
        self.assertEqual(sanitize_filename("nul"), "nul_")
        long_with_dot = "a" * 179 + ".bc"
        self.assertFalse(sanitize_filename(long_with_dot).endswith("."))

    def test_build_track_filename(self):
        self.assertEqual(build_track_filename("5", "晴天", ".mp3"), "05 - 晴天.mp3")
        self.assertEqual(build_track_filename("5", "晴天", ".mp3", disc_no="2"), "2-05 - 晴天.mp3")
        self.assertEqual(build_track_filename(None, "晴天", ".mp3"), "晴天.mp3")
        self.assertEqual(build_track_filename("4/10", "七里香", ".flac"), "04 - 七里香.flac")


if __name__ == "__main__":
    unittest.main()
