import _isolate  # noqa: F401
import unittest
from pathlib import Path
from unittest.mock import patch

from cntag import cache, catalog_discogs, catalog_kugou, catalog_qq
from cntag.models import AlbumGroup, ScanOptions
from cntag.resolve import artist_catalog_tracks, resolve_album_two_stage, search_candidates
from cntag.scanner import scan_album


class FakeResp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class QQCatalogTests(unittest.TestCase):
    def setUp(self):
        cache.clear()
        catalog_qq._reset_cooldown()

    @patch("cntag.catalog_qq.http_session")
    def test_qq_album_search_detail_cd_indexing_and_cache(self, session):
        search_payload = {
            "req": {
                "code": 0,
                "data": {
                    "body": {
                        "album": {
                            "list": [{
                                "albumMID": "003DFRzD192KKD",
                                "albumName": "七里香",
                                "singerName": "周杰倫",
                                "song_count": 2,
                                "publicTime": "2004-08-03",
                                "albumPic": "http://y.gtimg.cn/music/photo_new/T002R180x180M000003DFRzD192KKD.jpg",
                            }]
                        }
                    }
                },
            }
        }
        detail_payload = {
            "req": {
                "code": 0,
                "data": {
                    "songList": [
                        {"songInfo": {
                            "id": 1, "mid": "s1", "name": "我的地盤", "interval": 244,
                            "index_album": 1, "index_cd": 0,
                            "album": {"mid": "003DFRzD192KKD", "name": "七里香", "time_public": "2004-08-03"},
                            "singer": [{"name": "周杰倫"}],
                        }},
                        {"songInfo": {
                            "id": 2, "mid": "s2", "name": "七里香", "interval": 299,
                            "index_album": 2, "index_cd": 1,
                            "album": {"mid": "003DFRzD192KKD", "name": "七里香", "time_public": "2004-08-03"},
                            "singer": [{"name": "周杰倫"}],
                        }},
                    ]
                },
            }
        }
        session.return_value.post.side_effect = [FakeResp(search_payload), FakeResp(detail_payload)]
        opts = ScanOptions(sources=("qq",), simplified=True, delay=0)

        albums = catalog_qq.qq_search_albums("周杰伦 七里香", opts)
        self.assertEqual(len(albums), 1)
        self.assertEqual(albums[0]["artist_name"], "周杰伦")
        self.assertIn("https://", albums[0]["artwork_url"])
        self.assertIn("T002R500x500", albums[0]["artwork_url"])

        alb, tracks = catalog_qq.qq_album_detail("003DFRzD192KKD", opts, album_hint=albums[0])
        self.assertEqual(alb["name"], "七里香")
        self.assertEqual([t["name"] for t in tracks], ["我的地盘", "七里香"])
        self.assertEqual([t["cd"] for t in tracks], [1, 2])
        self.assertEqual([t["duration"] for t in tracks], [244.0, 299.0])

        # Second call hits SQLite cache with 0 extra HTTP requests.
        calls = session.return_value.post.call_count
        catalog_qq.qq_album_detail("003DFRzD192KKD", opts)
        self.assertEqual(session.return_value.post.call_count, calls)

    @patch("cntag.catalog_qq.http_session")
    def test_qq_cooldown_on_error_code(self, session):
        session.return_value.post.return_value = FakeResp({"req": {"code": 2001}})
        self.assertEqual(catalog_qq.qq_search_albums("周杰伦", ScanOptions(sources=("qq",))), [])
        self.assertTrue(catalog_qq._cooldown.active())
        calls = session.return_value.post.call_count
        self.assertEqual(catalog_qq.qq_search_albums("陈奕迅", ScanOptions(sources=("qq",))), [])
        self.assertEqual(session.return_value.post.call_count, calls)

    @patch("cntag.resolve.qq_resolve_album", return_value=("003DFRzD192KKD", 0.92, "周杰伦"))
    def test_resolve_two_stage_uses_qq_when_primary(self, qq_res):
        tagged = [(Path("01.flac"), {"album": "七里香", "artist": "周杰伦"})]
        res = resolve_album_two_stage(tagged, ScanOptions(sources=("qq",), delay=0))
        self.assertEqual(res[:4], ("qq", "003DFRzD192KKD", 0.92, "周杰伦"))
        qq_res.assert_called_once()


class KugouCatalogTests(unittest.TestCase):
    def setUp(self):
        cache.clear()
        catalog_kugou._reset_cooldown()

    @patch("cntag.catalog_kugou.http_session")
    def test_kugou_album_detail_splits_filename_and_caches(self, session):
        alb_search = {
            "status": 1,
            "data": {
                "info": [{
                    "albumid": 971783,
                    "albumname": "七里香",
                    "singername": "周杰倫",
                    "songcount": 2,
                    "publishtime": "2004-08-03 00:00:00",
                    "imgurl": "http://imge.kugou.com/stdmusic/{size}/cover.jpg",
                }]
            },
        }
        alb_songs = {
            "status": 1,
            "data": {
                "info": [
                    {"audio_id": 11, "filename": "周杰倫 - 我的地盤", "duration": 244, "remark": ""},
                    {"audio_id": 12, "filename": "周杰倫 - 七里香", "duration": 299, "remark": "主打"},
                ]
            },
        }
        session.return_value.get.side_effect = [FakeResp(alb_search), FakeResp(alb_songs)]
        opts = ScanOptions(sources=("kugou",), simplified=True, delay=0)

        albs = catalog_kugou.kugou_search_albums("周杰伦 七里香", opts)
        self.assertEqual(albs[0]["artwork_url"], "https://imge.kugou.com/stdmusic/400/cover.jpg")
        alb, tracks = catalog_kugou.kugou_album_detail("971783", opts, album_hint=albs[0])
        self.assertEqual(alb["artist_name"], "周杰伦")
        self.assertEqual([t["name"] for t in tracks], ["我的地盘", "七里香"])
        self.assertEqual([t["no"] for t in tracks], [1, 2])
        self.assertEqual([t["duration"] for t in tracks], [244.0, 299.0])

        calls = session.return_value.get.call_count
        catalog_kugou.kugou_album_detail("971783", opts, album_hint=albs[0])
        self.assertEqual(session.return_value.get.call_count, calls)

    @patch("cntag.catalog_kugou.http_session")
    def test_kugou_artist_catalog_tracks(self, session):
        session.return_value.get.return_value = FakeResp({
            "status": 1,
            "data": {
                "info": [{
                    "audio_id": 99,
                    "songname": "晴天",
                    "singername": "周杰伦",
                    "album_name": "叶惠美",
                    "album_id": "966846",
                    "duration": 269,
                }]
            },
        })
        tracks = artist_catalog_tracks(["周杰伦"], ScanOptions(sources=("kugou",), delay=0))
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["source"], "kugou")
        self.assertEqual(tracks[0]["name"], "晴天")


class DiscogsCatalogTests(unittest.TestCase):
    def setUp(self):
        cache.clear()
        catalog_discogs._reset_state()

    @patch("cntag.catalog_discogs._throttle", return_value=False)
    @patch("cntag.catalog_discogs.http_session")
    def test_discogs_release_normalizes_chinese_anv_multidisc_and_duration(self, session, _thr):
        release_payload = {
            "id": 13574868,
            "title": "七里香",
            "released": "2004-08-03",
            "country": "Taiwan",
            "artists": [
                {"name": "Jay Chou", "anv": "周杰倫"},
                {"name": "Jay Chou", "anv": "Jay"},
            ],
            "images": [{"type": "primary", "uri": "https://img.discogs.com/cover.jpg"}],
            "tracklist": [
                {"type_": "heading", "title": "CD 1"},
                {"type_": "track", "position": "1", "title": "我的地盤", "duration": "4:04"},
                {"type_": "heading", "title": "CD 2"},
                {"type_": "track", "position": "2-01", "title": "七里香", "duration": "4:59"},
            ],
        }
        session.return_value.get.return_value = FakeResp(release_payload)
        alb, tracks = catalog_discogs.discogs_album_detail("13574868", ScanOptions(sources=("discogs",), simplified=True))
        self.assertEqual(alb["artist_name"], "周杰伦")
        self.assertEqual(alb["artwork_url"], "https://img.discogs.com/cover.jpg")
        self.assertEqual([(t["cd"], t["no"], t["name"], t["duration"]) for t in tracks], [
            (1, 1, "我的地盘", 244.0),
            (2, 1, "七里香", 299.0),
        ])

    @patch("cntag.resolve.discogs_resolve_by_barcode")
    @patch("cntag.scanner.resolve_album_two_stage")
    @patch("cntag.scanner.read_audio")
    def test_scan_album_resolves_barcode_via_discogs(self, read_tags, resolve_two_stage, resolve_bc):
        read_tags.return_value = {"title": "Common Jasmin Orange", "tracknumber": "2",
                                  "_ids": {"barcode": "4710000000012"}}
        resolve_bc.return_value = (
            {"source": "discogs", "id": "13574868", "name": "七里香", "artist_name": "周杰伦", "track_count": 1},
            [{"source": "discogs", "id": "discogs-13574868-1-2", "name": "七里香",
              "artist_name": "周杰伦", "no": 2, "cd": 1, "aliases": []}],
            "discogs-barcode",
        )
        group = AlbumGroup(folder=Path("album"), files=[Path("02.flac")])
        result = scan_album(group, ScanOptions(sources=("discogs",), delay=0))
        self.assertEqual(result.status, "matched")
        self.assertEqual(result.chosen.source, "discogs")
        self.assertEqual(result.chosen.via, "discogs-barcode")
        self.assertEqual(result.rows[0]["new_title"], "七里香")
        resolve_two_stage.assert_not_called()

    @patch("cntag.resolve.itunes_search_albums")
    @patch("cntag.resolve.discogs_search_candidates")
    def test_search_candidates_respects_discogs_only(self, dc_search, itunes_search):
        from cntag.models import Candidate

        dc_search.return_value = [
            Candidate(source="discogs", album_id="13574868", name="七里香", artist="周杰伦", track_count=10)
        ]
        cands = search_candidates("七里香", "周杰伦", 10, ScanOptions(sources=("discogs",)))
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].source, "discogs")
        itunes_search.assert_not_called()

    @patch("cntag.catalog_discogs.http_session")
    def test_refusal_while_waiting_its_turn_counts_as_not_asked(self, session):
        from cntag import http

        # Another lookup is refused while this one waits for its slot.
        def wait_then_refused(cancel=None):
            catalog_discogs._cooldown.trip()
            return False

        before = http.failures_noted()
        with patch("cntag.catalog_discogs._throttle", side_effect=wait_then_refused):
            self.assertIsNone(catalog_discogs._discogs_get("database/search", {"q": "七里香"}))
        session.return_value.get.assert_not_called()
        self.assertEqual(http.failures_noted(), before + 2)   # the refusal, and this lookup

    @patch("cntag.catalog_discogs._throttle", return_value=False)
    @patch("cntag.catalog_discogs.http_session")
    def test_unreadable_answer_is_a_failure_and_not_cached(self, session, _thr):
        from cntag import http

        session.return_value.get.return_value = FakeResp(["not", "a", "dict"])
        before = http.failures_noted()
        self.assertIsNone(catalog_discogs._discogs_get("releases/1"))
        self.assertEqual(http.failures_noted(), before + 1)
        session.return_value.get.return_value = FakeResp({"id": 1})
        self.assertEqual(catalog_discogs._discogs_get("releases/1"), {"id": 1})


if __name__ == "__main__":
    unittest.main()
