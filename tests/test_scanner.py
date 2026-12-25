import _isolate  # noqa: F401
import unittest
from pathlib import Path
from unittest.mock import patch

from cntag.matching import build_rows, match_file_to_track
from cntag.models import AlbumGroup, Candidate, Row, ScanOptions
from cntag.scanner import scan_album


def track(name, no, cd=1, **kwargs):
    base = {
        "source": "itunes", "id": f"id-{cd}-{no}", "name": name,
        "artist_name": "周杰伦", "album_id": "100", "album_name": "七里香",
        "album_artist_name": "周杰伦", "no": no, "cd": cd, "aliases": [],
    }
    base.update(kwargs)
    return base


def candidate(tracks, **kwargs):
    return Candidate(source="itunes", album_id="100", name="七里香",
                     artist="周杰伦", track_count=len(tracks), tracks=tracks,
                     **kwargs)


class ScanAlbumStatusTests(unittest.TestCase):
    def setUp(self):
        self.group = AlbumGroup(folder=Path("album"), files=[Path("a.wav"), Path("b.wav")])
        self.opts = ScanOptions(sources=("itunes",), delay=0)

    @patch("cntag.scanner.read_audio", return_value={"title": "", "artist": "J", "album": "X"})
    @patch("cntag.scanner.album_detail")
    @patch("cntag.scanner.resolve_album_two_stage")
    def test_resolved_is_matched_with_chosen(self, resolve, detail, _rt):
        resolve.return_value = ("itunes", "100", 0.9, "周杰伦")
        detail.return_value = (
            {"source": "itunes", "id": "100", "name": "七里香", "artist_name": "周杰伦"},
            [track("A", 1), track("B", 2)],
        )
        result = scan_album(self.group, self.opts)
        self.assertEqual(result.status, "matched")
        self.assertIsNotNone(result.chosen)
        self.assertIn(result.chosen, result.candidates)
        self.assertEqual(len(result.rows), 2)

    @patch("cntag.scanner.read_audio", return_value={"title": "", "artist": "J", "album": "X"})
    @patch("cntag.scanner.artist_catalog_candidates")
    @patch("cntag.scanner.album_detail")
    @patch("cntag.scanner.resolve_album_two_stage")
    def test_weak_resolution_demotes_to_needs_confirm(self, resolve, detail, catalog, _rt):
        """Resolved album whose rows mostly don't match is needs_confirm, not matched."""
        resolve.return_value = ("itunes", "100", 0.9, "谢惜萍")
        detail.return_value = (
            {"source": "itunes", "id": "100", "name": "幽幽七里香 - Single",
             "artist_name": "谢惜萍"},
            [track("X", 1), track("Y", 2), track("Z", 3)],
        )
        catalog.return_value = [
            Candidate(source="itunes", album_id="200", name="七里香",
                      artist="周杰伦", track_count=10)
        ]
        logs = []
        result = scan_album(self.group, self.opts, log=logs.append)
        self.assertEqual(result.status, "needs_confirm")
        self.assertIsNotNone(result.chosen)          # weak choice stays visible
        self.assertTrue(all(not r["apply"] for r in result.rows))
        ids = [c.album_id for c in result.candidates]
        self.assertEqual(ids[0], "100")              # chosen first
        self.assertIn("200", ids)
        self.assertEqual(len(ids), len(set(ids)))    # deduped
        self.assertTrue(any("待确认" in m for m in logs))

    @patch("cntag.scanner.read_audio", return_value={"title": "x", "artist": "Gareth.T"})
    @patch("cntag.catalog_itunes._itunes_artist_song_album_candidates")
    @patch("cntag.scanner.resolve_album_two_stage", return_value=None)
    def test_artist_catalog_is_needs_confirm_without_rows(self, _resolve, song_groups, _rt):
        song_groups.return_value = [
            ({"source": "itunes", "id": "9", "name": "玻璃 - Single",
              "artist_name": "Gareth.T", "track_count": 1},
             [track("玻璃", 1, album_id="9", album_name="玻璃 - Single",
                    artist_name="Gareth.T")])
        ]
        result = scan_album(self.group, self.opts)
        self.assertEqual(result.status, "needs_confirm")
        self.assertEqual(result.rows, [])
        self.assertIsNone(result.chosen)
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].via, "artist-catalog")

    @patch("cntag.scanner.read_audio", return_value={"title": "晴天", "artist": "周杰伦"})
    @patch("cntag.scanner.scan_folder_per_track")
    @patch("cntag.scanner.artist_catalog_candidates", return_value=[])
    @patch("cntag.scanner.resolve_album_two_stage", return_value=None)
    def test_per_track_match_is_matched_without_chosen(self, _r, _c, per_track, _rt):
        per_track.return_value = [Row(external_id="t1", file="a.wav", confidence=0.9)]
        result = scan_album(self.group, self.opts)
        self.assertEqual(result.status, "matched")
        self.assertIsNone(result.chosen)
        self.assertEqual(result.rows, per_track.return_value)

    @patch("cntag.scanner.read_audio", return_value={"title": "zzz"})
    @patch("cntag.scanner.scan_folder_per_track")
    @patch("cntag.scanner.artist_catalog_candidates", return_value=[])
    @patch("cntag.scanner.resolve_album_two_stage", return_value=None)
    def test_nothing_is_unmatched(self, _r, _c, per_track, _rt):
        per_track.return_value = [Row(file="a.wav")]
        result = scan_album(self.group, self.opts)
        self.assertEqual(result.status, "unmatched")
        self.assertTrue(all(not r["apply"] for r in result.rows))

    @patch("cntag.scanner.read_audio", side_effect=RuntimeError("io"))
    def test_exception_is_error(self, _rt):
        result = scan_album(self.group, self.opts)
        self.assertEqual(result.status, "error")
        self.assertIn("io", result.error)


class MultiDiscMatchingTests(unittest.TestCase):
    def test_disc_of_used_when_tags_lack_discnumber(self):
        f1, f2 = Path("a.flac"), Path("b.flac")
        group = AlbumGroup(folder=Path("album"), files=[f1, f2],
                           disc_of={f1: 1, f2: 2})
        tracks = [track("One", 1, cd=1), track("Two", 1, cd=2)]
        tagged = [(f1, {"title": "", "tracknumber": "1"}),
                  (f2, {"title": "", "tracknumber": "1"})]
        rows = build_rows(group, tagged, candidate(tracks), 0.9, ScanOptions())
        self.assertEqual([r["new_title"] for r in rows], ["One", "Two"])
        # Multi-disc album: cd differs from the absent old discnumber → filled.
        self.assertEqual(rows[0]["new_discnumber"], "1")
        self.assertEqual(rows[1]["new_discnumber"], "2")

    def test_discnumber_not_written_for_single_disc_album(self):
        f1 = Path("a.flac")
        group = AlbumGroup(folder=Path("album"), files=[f1])
        tracks = [track("One", 1, cd=1)]
        tagged = [(f1, {"title": "", "tracknumber": "1"})]
        rows = build_rows(group, tagged, candidate(tracks), 0.9, ScanOptions())
        self.assertEqual(rows[0]["new_discnumber"], "")

    def test_fractional_tracknumber_not_rewritten(self):
        """Old '4/10' vs new track 4 parses equal → no change proposed."""
        f1 = Path("a.flac")
        group = AlbumGroup(folder=Path("album"), files=[f1])
        tracks = [track("One", 4, cd=1)]
        tagged = [(f1, {"title": "", "tracknumber": "4/10"})]
        rows = build_rows(group, tagged, candidate(tracks), 0.9, ScanOptions())
        self.assertEqual(rows[0]["new_tracknumber"], "")

    def test_different_tracknumber_is_written(self):
        f1 = Path("a.flac")
        group = AlbumGroup(folder=Path("album"), files=[f1])
        tracks = [track("One", 5, cd=1)]
        tagged = [(f1, {"title": "", "tracknumber": "4"})]
        rows = build_rows(group, tagged, candidate(tracks), 0.9, ScanOptions())
        self.assertEqual(rows[0]["new_tracknumber"], "5")

    def test_position_fallback_orders_by_disc_then_filename(self):
        a, b = Path("z01.flac"), Path("a01.flac")
        group = AlbumGroup(folder=Path("album"), files=[b, a],
                           disc_of={a: 1, b: 2})
        tracks = [track("Disc1Track", 9, cd=1), track("Disc2Track", 1, cd=2)]
        tagged = [(a, {"title": ""}), (b, {"title": ""})]
        rows = build_rows(group, tagged, candidate(tracks), 0.9, ScanOptions())
        by_file = {r["file"]: r for r in rows}
        # files sorted by (disc, name): a(disc1)→Disc1Track, b(disc2)→Disc2Track
        self.assertEqual(by_file[str(a)]["new_title"], "Disc1Track")
        self.assertEqual(by_file[str(b)]["new_title"], "Disc2Track")
        self.assertTrue(all(r["match_method"] == "position" for r in rows))


if __name__ == "__main__":
    unittest.main()


class RenumberedFolderTests(unittest.TestCase):
    def test_a_bare_number_is_only_a_suggestion_when_the_folder_is_numbered_differently(self):
        """Files numbered 1-5 against a two-disc tracklist: the titles show the
        numbers point at other tracks, so file 1's number must not take 稻香
        from the file whose title is 稻香."""
        titles = ("Intro", "Dao Xiang", "Ye Qu", "Ge Qian", "Yuan You Hui")
        files = [Path(f"0{n}.flac") for n in range(1, 6)]
        tagged = [(path, {"title": title, "tracknumber": str(n), "discnumber": "1"})
                  for n, (path, title) in enumerate(zip(files, titles, strict=True), 1)]
        tracks = [track("稻香", 1), track("夜曲", 2),
                  track("搁浅", 1, cd=2), track("园游会", 2, cd=2), track("以父之名", 3, cd=2)]
        rows = build_rows(AlbumGroup(folder=Path("album"), files=files), tagged, candidate(tracks), 0.95, ScanOptions())
        self.assertEqual([r["new_title"] for r in rows[1:]], ["稻香", "夜曲", "搁浅", "园游会"])
        self.assertTrue(all(r.apply for r in rows[1:]))
        self.assertFalse(rows[0].apply)
        self.assertNotEqual(rows[0]["new_title"], "稻香")


class TitlePinyinMatchingTests(unittest.TestCase):
    def test_tracknumber_and_title_match_gives_highest_confidence(self):
        matched, method = match_file_to_track(
            {"title": "Qi Li Xiang", "tracknumber": "2"},
            [track("我的地盘", 1), track("七里香", 2)])
        self.assertEqual(matched["name"], "七里香")
        self.assertEqual(method, "tracknumber+title")

    def test_wrong_tracknumber_rescued_by_pinyin_title(self):
        matched, method = match_file_to_track(
            {"title": "Qi Li Xiang", "tracknumber": "5"},
            [track("七里香", 2), track("将军", 5)])
        self.assertEqual(matched["name"], "七里香")
        self.assertEqual(method, "title-pinyin")

    def test_english_title_stays_tracknumber(self):
        matched, method = match_file_to_track(
            {"title": "Grandfather's Tea", "tracknumber": "4"},
            [track("七里香", 2), track("外婆", 4)])
        self.assertEqual(matched["name"], "外婆")
        self.assertEqual(method, "tracknumber")

    def test_pinyin_title_without_tracknumber(self):
        matched, method = match_file_to_track(
            {"title": "Ge Qian", "tracknumber": ""},
            [track("七里香", 2), track("搁浅", 6)])
        self.assertEqual(matched["name"], "搁浅")
        self.assertEqual(method, "title-pinyin")


    def test_a_title_naming_another_track_beats_a_partly_alike_numbered_one(self):
        tracks = [track("晴天", 1, duration=269), track("七里香", 2, duration=299)]
        found, method = match_file_to_track({"title": "Qing Tian", "tracknumber": "2"}, tracks)
        self.assertEqual((found["name"], method), ("晴天", "title-pinyin"))
        # The numbered track keeps it when its length agrees as well.
        found, method = match_file_to_track(
            {"title": "Qing Tian", "tracknumber": "2", "_duration": 298.5}, tracks)
        self.assertEqual((found["name"], method), ("七里香", "tracknumber+duration"))


class ArtistMismatchDemotionTests(unittest.TestCase):
    """A resolved album by a different artist is demoted to needs_confirm."""

    def setUp(self):
        self.files = [Path("a.wav"), Path("b.wav")]
        self.group = AlbumGroup(folder=Path("album"), files=self.files)
        self.opts = ScanOptions(sources=("itunes",), delay=0)

    @patch("cntag.scanner.read_audio", return_value={"title": "", "artist": "J", "album": "X"})
    @patch("cntag.scanner.artist_catalog_candidates", return_value=[])
    @patch("cntag.scanner.album_detail")
    @patch("cntag.scanner.resolve_album_two_stage")
    def test_wrong_artist_demotes_even_when_rows_match(self, resolve, detail, _cat, _rt):
        resolve.return_value = ("itunes", "999", 0.9, "周杰伦")
        detail.return_value = (
            {"source": "itunes", "id": "999", "name": "幽幽七里香 - Single",
             "artist_name": "谢惜萍"},
            [track("X", 1), track("Y", 2)],
        )
        logs = []
        result = scan_album(self.group, self.opts, log=logs.append)
        self.assertEqual(result.status, "needs_confirm")
        self.assertTrue(all(not r["apply"] for r in result.rows))
        self.assertTrue(any("不符" in m for m in logs))


class EncyclopediaStageTests(unittest.TestCase):
    @patch("cntag.encyclopedia.artist_albums")
    @patch("cntag.encyclopedia.find_artist_candidates")
    def test_another_albums_chinese_name_is_not_a_translation(self, find_artists, albums):
        """The live album is known only by its English title; the studio
        album with a Chinese name matches less well and must not stand in."""
        from cntag.resolve import _encyclopedia_resolve
        find_artists.return_value = [{"source": "mb", "id": "art-1", "cn_name": "方大同"}]
        albums.return_value = [
            {"id": "rg-studio", "name": "愛愛愛", "aliases": ["This Love"], "cn_name": "愛愛愛"},
            {"id": "rg-live", "name": "This Love Live 2007", "aliases": []},
        ]
        found = _encyclopedia_resolve("This Love Live 2007", "Khalil Fong", ScanOptions(delay=0))
        self.assertEqual(found["ext_album_id"], "rg-live")
        self.assertEqual((found["cn_album"], found["cn_artist"]), ("This Love Live 2007", "方大同"))

    @patch("cntag.encyclopedia.artist_albums")
    @patch("cntag.encyclopedia.find_artist_candidates")
    def test_a_chinese_name_wins_a_tie(self, find_artists, albums):
        from cntag.resolve import _encyclopedia_resolve
        find_artists.return_value = [{"source": "mb", "id": "art-1", "cn_name": "李荣浩"}]
        albums.return_value = [{"id": "rg-en", "name": "Ear", "aliases": []},
                               {"id": "rg-zh", "name": "耳朵", "aliases": ["Ear"], "cn_name": "耳朵"}]
        found = _encyclopedia_resolve("Ear", "Ronghao Li", ScanOptions(delay=0))
        self.assertEqual((found["ext_album_id"], found["cn_album"]), ("rg-zh", "耳朵"))


class MatchingAndResolutionImprovementsTests(unittest.TestCase):
    def test_unchanged_row_is_not_checked_by_default(self):
        f1 = Path("01 - 晴天.flac")
        group = AlbumGroup(folder=Path("album"), files=[f1])
        tracks = [track("晴天", 1, cd=1, artist_name="周杰伦", album_name="七里香")]
        tagged = [(f1, {
            "title": "晴天", "artist": "周杰伦", "album": "七里香",
            "albumartist": "周杰伦", "genre": "", "tracknumber": "1", "discnumber": "",
        })]
        rows = build_rows(group, tagged, candidate(tracks), 0.95, ScanOptions())
        self.assertFalse(rows[0]["apply"])

    def test_unique_track_assignment_resolves_duplicate_tracknumber_collision(self):
        f1, f2 = Path("01a.flac"), Path("01b.flac")
        group = AlbumGroup(folder=Path("album"), files=[f1, f2])
        tracks = [track("七里香", 1, cd=1), track("搁浅", 1, cd=2)]
        tagged = [
            (f1, {"title": "Qi Li Xiang", "tracknumber": "1"}),
            (f2, {"title": "Unknown", "tracknumber": "1"}),
        ]
        rows = build_rows(group, tagged, candidate(tracks), 0.95, ScanOptions())
        self.assertEqual([r["new_title"] for r in rows], ["七里香", "搁浅"])

    def test_chinese_genre_filled_only_when_old_genre_not_chinese(self):
        f1, f2 = Path("a.flac"), Path("b.flac")
        group = AlbumGroup(folder=Path("album"), files=[f1, f2])
        tracks = [
            track("晴天", 1, genre="华语流行"),
            track("七里香", 2, genre="华语流行"),
        ]
        tagged = [
            (f1, {"title": "Qing Tian", "tracknumber": "1", "genre": "Pop"}),
            (f2, {"title": "Qi Li Xiang", "tracknumber": "2", "genre": "摇滚"}),
        ]
        rows = build_rows(group, tagged, candidate(tracks), 0.95, ScanOptions())
        self.assertEqual(rows[0]["new_genre"], "华语流行")
        self.assertEqual(rows[1]["new_genre"], "")

    @patch("cntag.scanner.resolve_album_two_stage")
    @patch("cntag.scanner.read_audio")
    def test_skip_chinese_option_skips_already_simplified_album(self, read_tags, resolve):
        group = AlbumGroup(folder=Path("album"), files=[Path("01.flac")])
        read_tags.return_value = {"title": "晴天", "artist": "周杰伦", "album": "叶惠美"}
        result = scan_album(group, ScanOptions(skip_chinese=True, simplified=True, delay=0))
        self.assertEqual(result.status, "matched")
        self.assertEqual(result.rows[0]["match_method"], "already-cn")
        self.assertFalse(result.rows[0]["apply"])
        resolve.assert_not_called()

    def test_extract_album_artist_prefers_albumartist_and_folder_fallback(self):
        from cntag.resolve import _raw_album_artist_from_tagged

        tagged = [
            (Path("01.flac"), {"album": "Fantasy", "artist": "Jay Chou feat. A", "albumartist": "Jay Chou"}),
            (Path("02.flac"), {"album": "Fantasy", "artist": "Jay Chou", "albumartist": "Jay Chou"}),
        ]
        self.assertEqual(_raw_album_artist_from_tagged(tagged), ("Fantasy", "Jay Chou"))

        untagged = [(Path("01.flac"), {})]
        self.assertEqual(
            _raw_album_artist_from_tagged(untagged, folder=Path("Jay Chou - Fantasy (2001) [FLAC]")),
            ("Fantasy", "Jay Chou"),
        )

    @patch("cntag.resolve.itunes_translate_album", return_value=None)
    @patch("cntag.resolve._encyclopedia_resolve", return_value=None)
    def test_two_stage_does_not_duplicate_failed_itunes_translate(self, _encyc, translate):
        from cntag.resolve import resolve_album_two_stage

        tagged = [(Path("01.flac"), {"album": "Unknown", "artist": "Nobody"})]
        self.assertIsNone(resolve_album_two_stage(tagged, ScanOptions(sources=("itunes",), delay=0)))
        self.assertEqual(translate.call_count, 1)

    @patch("cntag.catalog_itunes.itunes_album_detail")
    @patch("cntag.catalog_itunes._itunes_lookup_artist_albums")
    @patch("cntag.catalog_itunes._itunes_artist_song_album_candidates", return_value=[])
    def test_catalog_fallback_caps_album_detail_fetches(self, _song_groups, lookup, detail):
        from cntag.catalog_itunes import ARTIST_CATALOG_CANDIDATE_LIMIT, itunes_artist_catalog_candidates

        lookup.return_value = [
            {"collectionId": i, "collectionName": f"Album {i}", "artistName": "Artist", "trackCount": 10}
            for i in range(1, 40)
        ]
        detail.side_effect = lambda aid, _opts, **_kw: (
            {"source": "itunes", "id": aid, "name": f"Album {aid}", "artist_name": "Artist", "track_count": 1},
            [track(f"T{aid}", 1, album_id=aid)],
        )
        tagged = [(Path("01.flac"), {"title": "x", "artist": "Artist"})]
        cands = itunes_artist_catalog_candidates(tagged, Path("Album 1"), "Album 1", "Artist", ScanOptions())
        self.assertEqual(len(cands), ARTIST_CATALOG_CANDIDATE_LIMIT)
        self.assertLessEqual(detail.call_count, ARTIST_CATALOG_CANDIDATE_LIMIT)

    @patch("cntag.encyclopedia._mb_get")
    def test_mb_find_artist_ignores_low_score_cjk_noise(self, mb_get):
        from cntag import cache, encyclopedia

        cache.clear()
        mb_get.side_effect = [
            {"artists": [
                {"id": "low", "name": "无关中文艺人", "country": "CN", "score": 30, "aliases": []},
                {"id": "high", "name": "Jay Chou", "country": "TW", "score": 100, "aliases": []},
            ]},
            {"id": "high", "aliases": [{"name": "周杰倫", "locale": "zh_TW", "primary": True}]},
        ]
        rec = encyclopedia._mb_find_artist("Jay Chou")
        self.assertIsNotNone(rec)
        self.assertEqual(rec["id"], "high")
        self.assertEqual(rec["cn_name"], "周杰倫")


    def test_invisible_characters_in_catalog_names_are_not_written(self):
        f1 = Path("02. Wo Hen Xiao Peng You.flac")
        tracks = [track("\u2060我很小朋友", 2, album_name="THE PROTÉGÉ")]
        rows = build_rows(AlbumGroup(folder=Path("album"), files=[f1]),
                          [(f1, {"title": "Wo Hen Xiao Peng You", "tracknumber": "2"})],
                          Candidate(source="musicbrainz", album_id="1", name="THE PROTÉGÉ\ufeff",
                                    artist="汤令山", track_count=1, tracks=tracks), 0.95, ScanOptions())
        self.assertEqual((rows[0]["new_title"], rows[0]["new_album"]), ("我很小朋友", "THE PROTÉGÉ"))


class DurationAndArtistSinglesTests(unittest.TestCase):
    def test_duration_fingerprint_matches_translated_title_without_tracknumber(self):
        matched, method = match_file_to_track(
            {"title": "Grandfather's Tea", "tracknumber": "", "_duration": 244.4},
            [
                track("七里香", 2, duration=299.0),
                track("外婆", 4, duration=244.0),
                track("搁浅", 6, duration=238.0),
            ],
        )
        self.assertIsNotNone(matched)
        self.assertEqual(matched["name"], "外婆")
        self.assertEqual(method, "duration")

    def test_wrong_tracknumber_rescued_by_unique_duration(self):
        matched, method = match_file_to_track(
            {"title": "Translated Name", "tracknumber": "1", "_duration": 244.0},
            [
                track("我的地盘", 1, duration=180.0),
                track("外婆", 4, duration=244.5),
            ],
        )
        self.assertEqual(matched["name"], "外婆")
        self.assertEqual(method, "duration")

    def test_tracknumber_corroborated_by_duration(self):
        matched, method = match_file_to_track(
            {"title": "Grandfather's Tea", "tracknumber": "4", "_duration": 245.0},
            [track("七里香", 2, duration=299.0), track("外婆", 4, duration=244.0)],
        )
        self.assertEqual(matched["name"], "外婆")
        self.assertEqual(method, "tracknumber+duration")

    @patch("cntag.scanner.artist_catalog_candidates", return_value=[])
    @patch("cntag.scanner.album_detail")
    @patch("cntag.scanner.resolve_album_two_stage")
    @patch("cntag.scanner.read_audio")
    def test_duration_conflicts_demote_wrong_album_to_needs_confirm(
        self, read_tags, resolve, detail, _cat
    ):
        files = [Path("01.wav"), Path("02.wav"), Path("03.wav")]
        group = AlbumGroup(folder=Path("album"), files=files)
        read_tags.side_effect = [
            {"title": "A", "artist": "周杰伦", "album": "叶惠美", "tracknumber": "1", "_duration": 210.0},
            {"title": "B", "artist": "周杰伦", "album": "叶惠美", "tracknumber": "2", "_duration": 250.0},
            {"title": "C", "artist": "周杰伦", "album": "叶惠美", "tracknumber": "3", "_duration": 270.0},
        ]
        resolve.return_value = ("itunes", "100", 0.92, "周杰伦")
        detail.return_value = (
            {"source": "itunes", "id": "100", "name": "叶惠美 (Live)", "artist_name": "周杰伦"},
            [
                track("以父之名", 1, duration=320.0),
                track("懦夫", 2, duration=350.0),
                track("晴天", 3, duration=380.0),
            ],
        )
        result = scan_album(group, ScanOptions(delay=0))
        self.assertEqual(result.status, "needs_confirm")
        self.assertTrue(all(not r["apply"] for r in result.rows))

    @patch("cntag.resolve.itunes_translate_album")
    @patch("cntag.resolve._encyclopedia_resolve")
    def test_offline_artist_alias_skips_encyclopedia_when_album_is_cjk(self, encyc, translate):
        from cntag.resolve import resolve_album_two_stage

        translate.return_value = {
            "album_id": "100", "album_name": "七里香",
            "artist_name": "周杰伦", "track_count": 10, "score": 0.95,
        }
        tagged = [(Path("01.flac"), {"album": "七里香", "artist": "Jay Chou"})]
        res = resolve_album_two_stage(tagged, ScanOptions(sources=("itunes",), delay=0))
        self.assertEqual(res[:4], ("itunes", "100", 0.95, "周杰伦"))
        encyc.assert_not_called()
        self.assertEqual(translate.call_args.args[:2], ("七里香", "周杰伦"))

    @patch("cntag.scanner.scan_folder_per_track")
    @patch("cntag.scanner.artist_catalog_tracks")
    @patch("cntag.scanner.read_audio")
    def test_artist_singles_batch_matches_catalog_and_falls_back_for_misses(
        self, read_tags, catalog_tracks, per_track
    ):
        f1 = Path("Jay Chou/01 - Qing Tian.flac")
        f2 = Path("Jay Chou/02 - Hoi Fut Tin Hung.flac")
        f3 = Path("Jay Chou/03 - Rare Song.flac")
        group = AlbumGroup(
            folder=Path("Jay Chou"),
            files=[f1, f2, f3],
            kind="artist_singles",
            artist_hint="Jay Chou",
        )
        read_tags.side_effect = [
            {"title": "Qing Tian", "artist": "Jay Chou", "album": "Ye Hui Mei", "_duration": 269.0},
            {"title": "Hoi Fut Tin Hung", "artist": "Jay Chou", "album": "", "_duration": 326.0},
            {"title": "Rare Song", "artist": "Jay Chou", "album": ""},
        ]
        catalog_tracks.return_value = [
            track("晴天 (Live)", 1, album_name="演唱会", artist_name="周杰伦", duration=340.0, id="t-live"),
            track("晴天", 3, album_name="叶惠美", artist_name="周杰伦", duration=269.5, id="t-studio"),
            track("海阔天空", 1, album_name="精选", artist_name="周杰伦", duration=326.0, id="t-canto"),
        ]
        per_track.return_value = [Row.from_dict({
            "file": str(f3), "apply": True, "confidence": 0.85, "source": "itunes",
            "external_id": "t-rare", "match_method": "per-track",
            "old_title": "Rare Song", "new_title": "稀有单曲",
            "old_artist": "Jay Chou", "new_artist": "周杰伦",
            "old_album": "", "new_album": "单曲集",
            "old_albumartist": "", "new_albumartist": "周杰伦",
            "old_genre": "", "new_genre": "",
            "old_tracknumber": "", "new_tracknumber": "",
            "old_discnumber": "", "new_discnumber": "",
        })]

        result = scan_album(group, ScanOptions(delay=0))
        self.assertEqual(result.status, "matched")
        self.assertIsNone(result.chosen)
        self.assertEqual(len(result.rows), 3)
        # Duration disambiguated studio version over Live version.
        self.assertEqual(result.rows[0]["external_id"], "t-studio")
        self.assertEqual(result.rows[0]["new_title"], "晴天")
        self.assertEqual(result.rows[0]["new_album"], "叶惠美")
        self.assertEqual(result.rows[0]["match_method"], "artist-catalog+duration")
        # Cantonese match hit the second song.
        self.assertEqual(result.rows[1]["new_title"], "海阔天空")
        # Third song fell back to per-track with resolved Chinese artist override.
        self.assertEqual(result.rows[2]["new_title"], "稀有单曲")
        self.assertEqual(per_track.call_args.kwargs.get("artist_override"), "周杰伦")


class EvidenceGatingTests(unittest.TestCase):
    """Rows are only auto-checked when something ties the file to the track."""

    def song(self, name, duration=None, artist="周杰伦", **kwargs):
        return {"source": "itunes", "id": f"s-{name}", "name": name, "artist_name": artist,
                "album_name": kwargs.pop("album", "专辑"), "duration": duration, **kwargs}

    def test_top_hit_by_same_artist_with_other_title_is_only_a_suggestion(self):
        from cntag.matching import UNCONFIRMED_CONFIDENCE, find_top_song

        hits = [self.song("七里香", 299.0)]
        for duration in (None, 290.0, 299.5):
            best, score = find_top_song(hits, expected_title="Dao Xiang",
                                        expected_artist="周杰伦", expected_duration=duration)
            self.assertEqual(best["name"], "七里香")
            self.assertEqual(score, UNCONFIRMED_CONFIDENCE, duration)
            self.assertLess(score, 0.3)   # below every selectable threshold

    def test_matching_title_beats_search_rank(self):
        from cntag.matching import find_top_song

        hits = [self.song("七里香", 299.0), self.song("稻香", 223.0)]
        best, score = find_top_song(hits, expected_title="Dao Xiang",
                                    expected_artist="周杰伦", expected_duration=223.4)
        self.assertEqual(best["name"], "稻香")
        self.assertGreaterEqual(score, 0.9)

    def test_translated_title_needs_same_artist_and_length(self):
        from cntag.matching import UNCONFIRMED_CONFIDENCE, find_top_song

        hits = [self.song("稻香", 223.0)]
        _best, close = find_top_song(hits, expected_title="Rice Field",
                                     expected_artist="周杰伦", expected_duration=223.4)
        self.assertGreater(close, UNCONFIRMED_CONFIDENCE)
        self.assertLessEqual(close, 0.70)
        _best, far = find_top_song(hits, expected_title="Rice Field",
                                   expected_artist="周杰伦", expected_duration=240.0)
        self.assertEqual(far, UNCONFIRMED_CONFIDENCE)

    def test_tracknumber_contradicted_by_duration_is_not_checked(self):
        f1 = Path("02.flac")
        group = AlbumGroup(folder=Path("album"), files=[f1])
        tracks = [track("以父之名", 1, duration=342.0), track("懦夫", 2, duration=239.0)]
        tagged = [(f1, {"title": "Track 02", "tracknumber": "2", "_duration": 300.0})]
        rows = build_rows(group, tagged, candidate(tracks), 0.95, ScanOptions(threshold=0.3))
        self.assertEqual(rows[0]["match_method"], "tracknumber-conflict")
        self.assertEqual(rows[0]["new_title"], "懦夫")   # still offered
        self.assertFalse(rows[0]["apply"])

    def test_same_number_on_two_discs_without_a_hint_is_a_guess(self):
        f1, f2 = Path("a.flac"), Path("b.flac")
        group = AlbumGroup(folder=Path("album"), files=[f1, f2])
        tracks = [track("甲", 3, cd=1), track("乙", 3, cd=2)]
        tagged = [(f1, {"title": "Unknown", "tracknumber": "3"}),
                  (f2, {"title": "Unknown", "tracknumber": "3"})]
        rows = build_rows(group, tagged, candidate(tracks), 0.95, ScanOptions(threshold=0.3))
        self.assertEqual([r["match_method"] for r in rows], ["tracknumber-ambiguous"] * 2)
        self.assertFalse(any(r["apply"] for r in rows))

    def test_rows_resting_on_the_album_inherit_its_confidence(self):
        files = [Path(f"{i:02d}.flac") for i in (1, 2, 3, 4)]
        group = AlbumGroup(folder=Path("album"), files=files)
        tracks = [track("以父之名", 1), track("懦夫", 2), track("晴天", 3), track("三年二班", 4)]
        untitled = [(f, {"title": "", "tracknumber": str(i)}) for i, f in enumerate(files, start=1)]

        weak = build_rows(group, untitled, candidate(tracks), 0.55, ScanOptions())
        self.assertEqual({r["confidence"] for r in weak}, {0.55})
        self.assertFalse(any(r["apply"] for r in weak))

        # Confirmed by the user (or resolved with a high score): trusted as before.
        confirmed = build_rows(group, untitled, candidate(tracks), 0.95, ScanOptions())
        self.assertTrue(all(r["apply"] for r in confirmed))

        # Half the files tie themselves to the album by title: the rest follow.
        half = [(files[0], {"title": "Yi Fu Zhi Ming", "tracknumber": "1"}),
                (files[1], {"title": "Nuo Fu", "tracknumber": "2"}),
                untitled[2], untitled[3]]
        rows = build_rows(group, half, candidate(tracks), 0.55, ScanOptions())
        self.assertEqual([r["confidence"] for r in rows], [0.98, 0.98, 0.95, 0.95])

    @patch("cntag.scanner.read_audio", return_value={"title": "", "artist": "J", "album": "X"})
    @patch("cntag.scanner.artist_catalog_candidates", return_value=[])
    @patch("cntag.scanner.album_detail")
    @patch("cntag.scanner.resolve_album_two_stage")
    def test_low_scoring_resolution_without_support_needs_confirm(self, resolve, detail, _cat, _rt):
        resolve.return_value = ("itunes", "100", 0.5, "周杰伦")
        detail.return_value = (
            {"source": "itunes", "id": "100", "name": "七里香", "artist_name": "周杰伦"},
            [track("甲", 1), track("乙", 2)],
        )
        group = AlbumGroup(folder=Path("album"), files=[Path("a.wav"), Path("b.wav")])
        result = scan_album(group, ScanOptions(sources=("itunes",), delay=0))
        self.assertEqual(result.status, "needs_confirm")
        self.assertFalse(any(r["apply"] for r in result.rows))

    def test_per_track_fallback_keeps_one_album(self):
        from cntag.scanner import scan_folder_per_track

        hits = {
            "Qing Tian": self.song("晴天", 269.0, album="叶惠美", no=3),
            "Dong Feng Po": self.song("东风破", 315.0, album="叶惠美", no=5),
            "Yi Fu Zhi Ming": self.song("以父之名", 342.0, album="周杰伦精选", no=11),
        }
        tagged = [
            (Path(f"{title}.flac"), {"title": title, "artist": "周杰伦", "album": "Ye Hui Mei",
                                     "tracknumber": "", "_duration": hit["duration"]})
            for title, hit in hits.items()
        ]

        def search(_source, query, _opts, **_kwargs):
            return [hit for title, hit in hits.items() if title in query]

        with patch("cntag.scanner.search_songs", side_effect=search):
            rows = scan_folder_per_track(tagged, ScanOptions(sources=("itunes",), delay=0))

        self.assertEqual([r["new_title"] for r in rows], ["晴天", "东风破", "以父之名"])
        # Two of three hits agree on the album; the third keeps it too...
        self.assertEqual({r["new_album"] for r in rows}, {"叶惠美"})
        # ...but takes no track number from the compilation it was found on.
        self.assertEqual([r["new_tracknumber"] for r in rows], ["3", "5", ""])
        self.assertTrue(all(r["apply"] for r in rows))

    def test_per_track_fallback_without_album_agreement_leaves_album_alone(self):
        from cntag.scanner import scan_folder_per_track

        hits = {
            "Qing Tian": self.song("晴天", 269.0, album="叶惠美", no=3),
            "Dao Xiang": self.song("稻香", 223.0, album="魔杰座", no=7),
        }
        tagged = [
            (Path(f"{title}.flac"), {"title": title, "artist": "周杰伦", "album": "Mix",
                                     "_duration": hit["duration"]})
            for title, hit in hits.items()
        ]

        def search(_source, query, _opts, **_kwargs):
            return [hit for title, hit in hits.items() if title in query]

        with patch("cntag.scanner.search_songs", side_effect=search):
            rows = scan_folder_per_track(tagged, ScanOptions(sources=("itunes",), delay=0))

        self.assertEqual([r["new_title"] for r in rows], ["晴天", "稻香"])
        self.assertEqual([(r["new_album"], r["new_tracknumber"]) for r in rows], [("", ""), ("", "")])
        self.assertTrue(all(r["apply"] for r in rows))   # title and artist still restored

    def test_only_unconfirmed_suggestions_is_needs_confirm(self):
        from cntag.matching import UNCONFIRMED_CONFIDENCE, rows_status

        suggestion = Row(external_id="t1", confidence=UNCONFIRMED_CONFIDENCE)
        self.assertEqual(rows_status([suggestion]), "needs_confirm")
        self.assertEqual(rows_status([suggestion, Row(external_id="t2", confidence=0.9)]), "matched")
        self.assertEqual(rows_status([Row()]), "unmatched")


class FilenameHintTests(unittest.TestCase):
    def test_parse_stem(self):
        from cntag.matching import parse_stem

        cases = {
            "03 - Qi Li Xiang": (None, 3, "Qi Li Xiang"),
            "07.Qing Tian": (None, 7, "Qing Tian"),
            "03 Qing Tian": (None, 3, "Qing Tian"),
            "2-05 - 晴天": (2, 5, "晴天"),
            "1-07 Title": (1, 7, "Title"),
            "01": (None, 1, ""),
            "Track 12": (None, 12, ""),
            "203 - Title": (2, 3, "Title"),
            "7 Years": (None, None, "7 Years"),
            "2046": (None, None, "2046"),
            "Qing Tian": (None, None, "Qing Tian"),
        }
        for stem, expected in cases.items():
            self.assertEqual(parse_stem(stem), expected, stem)

    @patch("cntag.scanner.read_audio", return_value={})
    def test_untagged_files_match_by_file_name(self, _rt):
        from cntag.scanner import load_tagged

        files = [Path("01 - Yi Fu Zhi Ming.wav"), Path("02 - Nuo Fu.wav"), Path("03 - Qing Tian.wav")]
        group = AlbumGroup(folder=Path("album"), files=files)
        tracks = [track("以父之名", 1), track("懦夫", 2), track("晴天", 3)]
        rows = build_rows(group, load_tagged(files), candidate(tracks), 0.9, ScanOptions())
        self.assertEqual([r["new_title"] for r in rows], ["以父之名", "懦夫", "晴天"])
        self.assertEqual({r["match_method"] for r in rows}, {"tracknumber+title"})
        self.assertEqual([r["new_tracknumber"] for r in rows], ["1", "2", "3"])   # tag gets filled in
        self.assertEqual({r["old_title"] for r in rows}, {""})                    # the real tag stays empty

    @patch("cntag.scanner.read_audio", return_value={})
    def test_artist_prefixed_file_name_matches_by_its_last_part(self, _rt):
        from cntag.scanner import load_tagged

        files = [Path("Jay Chou - Qing Tian.wav")]
        matched, method = match_file_to_track(load_tagged(files)[0][1],
                                              [track("七里香", 1), track("晴天", 2)])
        self.assertEqual((matched["name"], method), ("晴天", "title-pinyin"))

    @patch("cntag.scanner.read_audio", return_value={})
    def test_numbers_need_a_numbered_folder(self, _rt):
        from cntag.scanner import load_tagged

        lone = load_tagged([Path("99 Luftballons.wav"), Path("Qing Tian.wav"), Path("Dao Xiang.wav")])
        self.assertNotIn("_stem_track", lone[0][1])
        clash = load_tagged([Path("01 - A.wav"), Path("01 - B.wav")])
        self.assertFalse(any("_stem_track" in tags for _path, tags in clash))

    @patch("cntag.scanner.read_audio", return_value={"title": "Real Title", "tracknumber": "9"})
    def test_tags_win_over_file_name(self, _rt):
        from cntag.scanner import load_tagged

        tags = load_tagged([Path("01 - Other.wav"), Path("02 - Thing.wav")])[0][1]
        self.assertNotIn("_stem_title", tags)
        self.assertNotIn("_stem_track", tags)


class IncompleteScanTests(unittest.TestCase):
    """An album nothing was found for is told apart from one that couldn't be looked up."""

    def setUp(self):
        self.group = AlbumGroup(folder=Path("album"), files=[Path("x1.wav"), Path("x2.wav")])
        self.opts = ScanOptions(sources=("itunes",), delay=0)

    def scan(self, resolve_side_effect, per_track_rows):
        with patch("cntag.scanner.read_audio", return_value={"title": "zzz", "artist": "J", "album": "X"}), \
             patch("cntag.scanner.resolve_album_two_stage", side_effect=resolve_side_effect), \
             patch("cntag.scanner.artist_catalog_candidates", return_value=[]), \
             patch("cntag.scanner.scan_folder_per_track", return_value=per_track_rows):
            logs = []
            return scan_album(self.group, self.opts, log=logs.append), logs

    def test_not_found_is_plain_unmatched(self):
        result, _logs = self.scan(lambda *a, **k: None, [Row()])
        self.assertEqual((result.status, result.incomplete), ("unmatched", False))

    def test_catalog_failure_marks_the_album_for_retry(self):
        from cntag import http

        def refused(*_a, **_k):
            http.note_failure()      # what a client does when it is refused or times out
            return None

        result, logs = self.scan(refused, [Row()])
        self.assertEqual((result.status, result.incomplete), ("unmatched", True))
        self.assertTrue(any("重试" in m for m in logs))

    def test_a_match_is_complete_whatever_failed_on_the_way(self):
        from cntag import http

        def refused(*_a, **_k):
            http.note_failure()
            return None

        result, _logs = self.scan(refused, [Row(external_id="t1", confidence=0.9, apply=True)])
        self.assertEqual((result.status, result.incomplete), ("matched", False))


class AlternativeCandidateTests(unittest.TestCase):
    @patch("cntag.scanner.read_audio", return_value={"title": "zzz", "artist": "J", "album": "X"})
    @patch("cntag.scanner.search_candidates")
    @patch("cntag.scanner.resolve_album_two_stage", return_value=None)
    def test_sources_without_itunes_still_offer_candidates(self, _resolve, search, _rt):
        search.return_value = [Candidate(source="qq", album_id="m1", name="七里香",
                                         artist="周杰伦", track_count=10)]
        group = AlbumGroup(folder=Path("album"), files=[Path("x1.wav"), Path("x2.wav")])
        result = scan_album(group, ScanOptions(sources=("qq",), delay=0))
        self.assertEqual(result.status, "needs_confirm")
        self.assertEqual([c.album_id for c in result.candidates], ["m1"])
        self.assertEqual(search.call_args.args[:3], ("X", "J", 2))
