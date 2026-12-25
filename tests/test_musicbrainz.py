import _isolate  # noqa: F401
import unittest
from pathlib import Path
from unittest.mock import patch

from cntag import cache, catalog_musicbrainz as mb
from cntag.matching import build_rows, match_file_to_track
from cntag.models import AlbumGroup, Candidate, ScanOptions
from cntag.scanner import scan_album


def _mb_release(rid, title, country, tracks, artist_name="Jay Chou", artist_aliases=None, rg_id="rg-1"):
    return {
        "id": rid,
        "title": title,
        "country": country,
        "status": "Official",
        "date": "2004-08-03",
        "release-group": {"id": rg_id},
        "artist-credit": [
            {
                "name": artist_name,
                "artist": {
                    "id": "art-1",
                    "name": artist_name,
                    "aliases": artist_aliases or [{"name": "周杰倫", "locale": "zh_TW", "primary": True}],
                },
            }
        ],
        "media": [
            {
                "position": 1,
                "tracks": [
                    {
                        "position": idx,
                        "title": t["title"],
                        "length": int(t.get("duration", 240) * 1000),
                        "recording": {
                            "id": t["id"],
                            "title": t["title"],
                            "length": int(t.get("duration", 240) * 1000),
                            "aliases": t.get("aliases", []),
                            "isrcs": t.get("isrcs", []),
                        },
                    }
                    for idx, t in enumerate(tracks, start=1)
                ],
            }
        ],
    }


class MusicBrainzCatalogTests(unittest.TestCase):
    def setUp(self):
        cache.clear()

    @patch("cntag.encyclopedia._mb_get")
    def test_best_release_prefers_chinese_tracks_and_caches_release(self, mb_get):
        en_rel = _mb_release(
            "rel-en", "Common Jasmin Orange", "US",
            [{"id": "rec-1", "title": "My Territory"}, {"id": "rec-2", "title": "Common Jasmin Orange"}],
        )
        tw_rel = _mb_release(
            "rel-tw", "七里香", "TW",
            [
                {"id": "rec-1", "title": "我的地盤", "duration": 241, "isrcs": ["TWK970400101"],
                 "aliases": [{"name": "My Territory"}]},
                {"id": "rec-2", "title": "七里香", "duration": 299, "isrcs": ["TWK970400102"],
                 "aliases": [{"name": "Common Jasmin Orange"}]},
            ],
        )
        mb_get.return_value = {"releases": [en_rel, tw_rel]}

        album, tracks = mb.mb_release_group_best_release("rg-1", 2, ScanOptions(simplified=True))
        self.assertEqual(album["id"], "rel-tw")
        self.assertEqual(album["name"], "七里香")
        self.assertEqual(album["artist_name"], "周杰伦")
        self.assertIn("coverartarchive.org/release-group/rg-1/front-500", album["artwork_url"])
        self.assertEqual([t["name"] for t in tracks], ["我的地盘", "七里香"])
        self.assertEqual(tracks[0]["isrcs"], ["TWK970400101"])
        self.assertEqual(tracks[0]["duration"], 241.0)
        self.assertIn("My Territory", tracks[0]["aliases"])

        # Subsequent mb_album_detail must hit single-release cache with 0 extra HTTP calls.
        calls_before = mb_get.call_count
        cached_alb, cached_tracks = mb.mb_album_detail("rel-tw", ScanOptions(simplified=True))
        self.assertEqual(mb_get.call_count, calls_before)
        self.assertEqual(cached_alb["name"], "七里香")
        self.assertEqual(len(cached_tracks), 2)

    @patch("cntag.encyclopedia._mb_get")
    def test_titles_from_sibling_releases_become_aliases(self, mb_get):
        """Translated and transliterated editions share the original's recordings."""
        official = _mb_release("rel-tw", "葉惠美", "TW", [
            {"id": "rec-1", "title": "以父之名", "duration": 342},
            {"id": "rec-2", "title": "晴天", "duration": 269},
        ])
        english = _mb_release("rel-xw", "Yeh, Hwei-Mei", "XW", [
            {"id": "rec-1", "title": "In the Name of Father"},
            {"id": "rec-2", "title": "Sunny Day"},
        ])
        pinyin = _mb_release("rel-py", "Yè Huìměi", "TW", [
            {"id": "rec-1", "title": "Yǐ fù zhī míng"},
            {"id": "rec-2", "title": "Qíngtiān"},
        ])
        pinyin["status"] = "Pseudo-Release"
        mb_get.return_value = {"releases": [english, pinyin, official]}

        album, tracks = mb.mb_release_group_best_release("rg-1", 2, ScanOptions(simplified=True))
        self.assertEqual(album["id"], "rel-tw")
        self.assertEqual([t["name"] for t in tracks], ["以父之名", "晴天"])
        self.assertIn("Sunny Day", tracks[1]["aliases"])
        self.assertIn("Qíngtiān", tracks[1]["aliases"])

        # English-titled files with no track numbers now match by title, not by luck.
        matched, method = match_file_to_track({"title": "Sunny Day", "tracknumber": ""}, tracks)
        self.assertEqual(matched["name"], "晴天")
        self.assertIn(method, ("alias-exact", "title-pinyin"))

        # The aliases survive the single-release cache used by album_detail().
        _album, cached_tracks = mb.mb_album_detail("rel-tw", ScanOptions(simplified=True))
        self.assertIn("Sunny Day", cached_tracks[1]["aliases"])

    @patch("cntag.encyclopedia._mb_get")
    def test_cached_release_group_is_slimmed(self, mb_get):
        heavy_aliases = [{"name": f"Alias {i}", "locale": "en", "sort-name": "x" * 50} for i in range(40)]
        heavy_aliases.append({"name": "周杰倫", "locale": "zh_TW", "primary": True})
        rel = _mb_release("rel-tw", "七里香", "TW",
                          [{"id": f"rec-{i}", "title": f"曲目{i}"} for i in range(10)],
                          artist_aliases=heavy_aliases)
        for trk in rel["media"][0]["tracks"]:
            trk["artist-credit"] = rel["artist-credit"]
            trk["recording"]["artist-credit"] = rel["artist-credit"]
        mb_get.return_value = {"releases": [rel]}

        album, tracks = mb.mb_release_group_best_release("rg-1", 10, ScanOptions(simplified=True))
        self.assertEqual(album["artist_name"], "周杰伦")
        self.assertEqual({t["artist_name"] for t in tracks}, {"周杰伦"})
        stored = cache.get("mb_rg_releases", "rg-1")
        import json
        self.assertLess(len(json.dumps(stored)), len(json.dumps([rel])) / 5)

    @patch("cntag.scanner.read_audio")
    @patch("cntag.resolve._encyclopedia_resolve")
    @patch("cntag.encyclopedia._mb_get")
    def test_chinese_names_found_while_resolving_reach_the_rows(self, mb_get, encyc, read_tags):
        """The release itself is romanized; the Chinese album and artist names
        known at resolve time must not be lost by fetching it again by ID."""
        romanized = _mb_release(
            "rel-1", "Ye Hui Mei", "TW",
            [{"id": "rec-1", "title": "以父之名", "duration": 342}],
            artist_name="Zhou Jielun", artist_aliases=[{"name": "Zhou Jielun"}],
        )
        mb_get.return_value = {"releases": [romanized]}
        encyc.return_value = {"cn_album": "叶惠美", "cn_artist": "周杰伦", "source": "mb",
                              "via": "mb-discography", "score": 0.95,
                              "ext_artist_id": "art-1", "ext_album_id": "rg-1"}
        read_tags.return_value = {"title": "Yi Fu Zhi Ming", "artist": "Zhou Jielun",
                                  "album": "Ye Hui Mei", "tracknumber": "1"}
        group = AlbumGroup(folder=Path("album"), files=[Path("01.flac")])
        result = scan_album(group, ScanOptions(sources=("musicbrainz",), delay=0))
        self.assertEqual(result.status, "matched")
        self.assertEqual((result.chosen.name, result.chosen.artist), ("叶惠美", "周杰伦"))
        self.assertEqual(result.chosen.catalog_name, "Ye Hui Mei")
        self.assertEqual(result.rows[0]["new_album"], "叶惠美")
        self.assertEqual(result.rows[0]["new_albumartist"], "周杰伦")

    @patch("cntag.encyclopedia._mb_get")
    def test_failed_discography_request_is_not_remembered_as_empty(self, mb_get):
        from cntag import encyclopedia

        mb_get.return_value = None   # 503 / timeout
        self.assertEqual(encyclopedia._mb_artist_albums("artist-x"), [])
        mb_get.return_value = {"release-groups": [{"id": "rg-1", "title": "葉惠美"}]}
        albums = encyclopedia._mb_artist_albums("artist-x")
        self.assertEqual([a["id"] for a in albums], ["rg-1"])
        # A successful answer, even an empty one, is cached.
        calls = mb_get.call_count
        encyclopedia._mb_artist_albums("artist-x")
        self.assertEqual(mb_get.call_count, calls)

    @patch("cntag.encyclopedia._mb_get")
    def test_artist_is_not_remembered_when_its_alias_request_failed(self, mb_get):
        from cntag import encyclopedia

        search = {"artists": [{"id": "art-cyn", "name": "Cyndi Wang", "score": 100, "aliases": []}]}
        detail = {"aliases": [{"name": "王心凌", "locale": "zh_TW", "primary": True}]}
        answers = {"artist": search, "artist/art-cyn": None}   # the alias request fails (503 / timeout)
        mb_get.side_effect = lambda path, params, cancel=None: answers[path]

        first = encyclopedia._mb_find_artist("Cyndi Wang")
        self.assertIsNone(first["cn_name"])
        answers["artist/art-cyn"] = detail
        second = encyclopedia._mb_find_artist("Cyndi Wang")
        self.assertEqual(second["cn_name"], "王心凌")
        # Once both requests went through, the record is cached.
        calls = mb_get.call_count
        encyclopedia._mb_find_artist("Cyndi Wang")
        self.assertEqual(mb_get.call_count, calls)

    @patch("cntag.encyclopedia._mb_find_artist", return_value={"id": "artist-y", "cn_name": "周杰倫"})
    @patch("cntag.encyclopedia._mb_get")
    def test_failed_recording_catalog_request_is_not_cached(self, mb_get, _find):
        mb_get.return_value = None
        self.assertEqual(mb.mb_artist_catalog_tracks(["Jay Chou"], ScanOptions()), [])
        mb_get.return_value = {"recordings": [{"id": "rec-1", "title": "晴天", "length": 269000}]}
        tracks = mb.mb_artist_catalog_tracks(["Jay Chou"], ScanOptions())
        self.assertEqual([t["name"] for t in tracks], ["晴天"])

    @patch("cntag.encyclopedia._mb_get")
    def test_resolve_by_embedded_isrc_and_english_release_id(self, mb_get):
        tw_rel = _mb_release(
            "rel-tw", "七里香", "TW",
            [{"id": "rec-2", "title": "七里香", "duration": 299, "isrcs": ["TWK970400102"]}],
        )

        def fake_mb(path, params, cancel=None):
            if path == "recording" and "TWK970400102" in params.get("query", ""):
                return {"recordings": [{"id": "rec-2", "releases": [{"id": "rel-en", "release-group": {"id": "rg-1"}}]}]}
            if path == "release" and params.get("release-group") == "rg-1":
                return {"releases": [tw_rel]}
            return None

        mb_get.side_effect = fake_mb
        tagged = [(Path("02.flac"), {"title": "???", "_ids": {"isrc": "TWK970400102"}})]
        hit = mb.mb_resolve_by_identifiers(tagged, ScanOptions(simplified=True))
        self.assertIsNotNone(hit)
        album, tracks, via = hit
        self.assertEqual(via, "mb-isrc")
        self.assertEqual(album["name"], "七里香")
        self.assertEqual(tracks[0]["name"], "七里香")

    def test_isrc_and_mb_track_id_matching_overrides_garbled_title(self):
        tracks = [
            {"source": "musicbrainz", "id": "rec-1", "name": "我的地盘", "artist_name": "周杰伦",
             "no": 1, "cd": 1, "aliases": [], "isrcs": ["TWK970400101"]},
            {"source": "musicbrainz", "id": "rec-2", "name": "七里香", "artist_name": "周杰伦",
             "no": 2, "cd": 1, "aliases": [], "isrcs": ["TWK970400102"]},
        ]
        matched, method = match_file_to_track(
            {"title": "ÎÞÃû", "tracknumber": "9", "_ids": {"isrc": "TWK970400102"}},
            tracks,
        )
        self.assertEqual(matched["name"], "七里香")
        self.assertEqual(method, "isrc")

        group = AlbumGroup(folder=Path("album"), files=[Path("x.flac")])
        cand = Candidate(source="musicbrainz", album_id="rel-tw", name="七里香", artist="周杰伦",
                         track_count=2, tracks=tracks)
        rows = build_rows(
            group,
            [(Path("x.flac"), {"title": "ÎÞÃû", "_ids": {"mb_track_id": "rec-1"}})],
            cand,
            0.95,
            ScanOptions(),
        )
        self.assertEqual(rows[0]["match_method"], "mb-track-id")
        self.assertEqual(rows[0]["confidence"], 1.0)
        self.assertEqual(rows[0]["new_title"], "我的地盘")

    @patch("cntag.resolve.mb_resolve_by_identifiers")
    @patch("cntag.scanner.resolve_album_two_stage")
    @patch("cntag.scanner.read_audio")
    def test_scan_album_uses_embedded_id_fast_path(self, read_tags, resolve_two_stage, resolve_by_id):
        read_tags.return_value = {"title": "Common Jasmin Orange", "_ids": {"isrc": "TWK970400102"}}
        resolve_by_id.return_value = (
            {"source": "musicbrainz", "id": "rel-tw", "name": "七里香", "artist_name": "周杰伦", "track_count": 1},
            [{"source": "musicbrainz", "id": "rec-2", "name": "七里香", "artist_name": "周杰伦",
              "no": 2, "cd": 1, "aliases": [], "isrcs": ["TWK970400102"]}],
            "mb-isrc",
        )
        group = AlbumGroup(folder=Path("album"), files=[Path("02.flac")])
        result = scan_album(group, ScanOptions(sources=("musicbrainz", "itunes"), delay=0))
        self.assertEqual(result.status, "matched")
        self.assertEqual(result.chosen.source, "musicbrainz")
        self.assertEqual(result.chosen.via, "mb-isrc")
        self.assertEqual(result.rows[0]["new_title"], "七里香")
        self.assertEqual(result.rows[0]["match_method"], "isrc")
        resolve_two_stage.assert_not_called()

    @patch("cntag.encyclopedia._mb_get")
    def test_mb_artist_catalog_tracks_fetches_and_caches(self, mb_get):
        def fake_mb(path, params, cancel=None):
            if path == "artist":
                return {"artists": [{"id": "art-1", "name": "Jay Chou", "score": 100, "country": "TW",
                                     "aliases": [{"name": "周杰倫", "locale": "zh_TW", "primary": True}]}]}
            if path == "artist/art-1":
                return {"id": "art-1", "aliases": [{"name": "周杰倫", "locale": "zh_TW", "primary": True}]}
            if path == "recording" and params.get("artist") == "art-1":
                return {
                    "recordings": [
                        {
                            "id": "rec-1",
                            "title": "晴天",
                            "length": 269000,
                            "isrcs": ["TWK970300103"],
                            "aliases": [{"name": "Sunny Day"}],
                            "releases": [{"id": "rel-1", "title": "葉惠美", "country": "TW", "status": "Official"}],
                        }
                    ]
                }
            return None

        mb_get.side_effect = fake_mb
        tracks = mb.mb_artist_catalog_tracks(["周杰伦"], ScanOptions(simplified=True))
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["name"], "晴天")
        self.assertEqual(tracks[0]["album_name"], "叶惠美")
        self.assertEqual(tracks[0]["artist_name"], "周杰伦")
        self.assertEqual(tracks[0]["duration"], 269.0)

        calls = mb_get.call_count
        tracks2 = mb.mb_artist_catalog_tracks(["周杰伦"], ScanOptions(simplified=True))
        self.assertEqual(mb_get.call_count, calls)
        self.assertEqual(len(tracks2), 1)


    @patch("cntag.catalog_musicbrainz.mb_release_group_best_release")
    @patch("cntag.encyclopedia._mb_artist_albums")
    @patch("cntag.encyclopedia._mb_find_artist")
    def test_discography_match_skips_a_concert_from_another_year(self, find_artist, albums, best_release):
        find_artist.return_value = {"id": "art-1", "cn_name": "方大同"}
        albums.return_value = [{"id": "rg-2008", "name": "Khalil Fong (Wonderland Live 2008)"},
                               {"id": "rg-2011", "name": "15 live in Hong Kong"}]
        best_release.return_value = ({"id": "rel-2011", "name": "15 live in Hong Kong"},
                                     [{"id": "rec-1", "name": "张永成", "no": 1, "cd": 1}])
        found = mb.mb_resolve_album("15 Khalil Fong Live in Hong Kong 2011 (15 Khalil Live in HK 2011)",
                                    "Khalil Fong", 30, ScanOptions(delay=0), cn_artist="方大同")
        self.assertIsNotNone(found)
        self.assertEqual(best_release.call_args.args[0], "rg-2011")

    @patch("cntag.catalog_musicbrainz.mb_release_group_best_release")
    @patch("cntag.catalog_musicbrainz._mb_search_release_groups")
    @patch("cntag.encyclopedia._mb_find_artist", return_value=None)
    def test_search_fallback_needs_the_name_to_match(self, _find_artist, search, best_release):
        """A search hit sharing only 香港 and 演唱会 with the album is another
        concert, however high MusicBrainz ranks it."""
        search.return_value = [{"id": "rg-x", "title": "北京-香港演唱會", "score": 100,
                                "artist-credit": [{"name": "方大同", "artist": {"name": "方大同"}}]}]
        best_release.return_value = ({"id": "rel-x", "name": "北京-香港演唱會"},
                                     [{"id": "rec-1", "name": "未来", "no": 1, "cd": 1}])
        found = mb.mb_resolve_album("15 Khalil Live in HK 2011", "Khalil Fong", 30, ScanOptions(delay=0),
                                    cn_album="15 香港演唱会2011", cn_artist="方大同")
        self.assertIsNone(found)
        best_release.assert_not_called()

if __name__ == "__main__":
    unittest.main()
