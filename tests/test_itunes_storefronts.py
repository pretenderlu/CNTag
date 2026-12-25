import _isolate  # noqa: F401
import unittest
from unittest.mock import patch

from cntag import cache, catalog_itunes
from cntag.models import ScanOptions


class FakeResponse:
    def __init__(self, results):
        self._results = results

    def raise_for_status(self):
        return None

    def json(self):
        return {"results": self._results}


def patched_get(get_mock, fake_get):
    get_mock.return_value.get.side_effect = fake_get


class ITunesStorefrontTests(unittest.TestCase):
    def setUp(self):
        cache.clear()
        catalog_itunes._cooldown.reset()
        catalog_itunes._limiter.reset()
    def test_artist_name_match_rejects_partial_artist_names(self):
        self.assertTrue(catalog_itunes._itunes_artist_name_matches("Gareth.T", "Gareth.T"))
        self.assertFalse(catalog_itunes._itunes_artist_name_matches("Gareth.T", "Gareth"))

    def test_storefronts_add_us_as_secondary_once(self):
        self.assertEqual(catalog_itunes._itunes_storefronts(ScanOptions(country="tw")), ("tw", "us"))
        self.assertEqual(catalog_itunes._itunes_storefronts(ScanOptions(country="us")), ("us", "tw"))

    @patch("cntag.catalog_itunes.http_session")
    def test_album_search_queries_current_country_then_us_and_dedupes(self, session):
        responses = {
            "tw": [
                {"wrapperType": "collection", "collectionId": 10, "collectionName": "台湾结果"},
                {"wrapperType": "collection", "collectionId": 20, "collectionName": "重复结果"},
            ],
            "us": [
                {"wrapperType": "collection", "collectionId": 20, "collectionName": "重复结果 US"},
                {"wrapperType": "collection", "collectionId": 30, "collectionName": "美国结果"},
            ],
        }

        session.return_value.get.side_effect = \
            lambda url, params=None, **kwargs: FakeResponse(responses[params["country"]])
        get = session.return_value.get

        albums = catalog_itunes.itunes_search_albums("周杰伦 七里香", ScanOptions(country="tw", limit=5))

        self.assertEqual([call.kwargs["params"]["country"] for call in get.mock_calls], ["tw", "us"])
        self.assertEqual([a["collectionId"] for a in albums], [10, 20, 30])

    @patch("cntag.catalog_itunes.http_session")
    def test_album_detail_falls_back_to_us_when_primary_has_no_collection(self, session):
        responses = {
            "tw": [],
            "us": [
                {"wrapperType": "collection", "collectionId": 99, "collectionName": "七里香",
                 "artistName": "Jay Chou", "trackCount": 1},
                {"wrapperType": "track", "trackId": 100, "trackName": "我的地盘",
                 "artistName": "Jay Chou", "collectionId": 99,
                 "collectionName": "七里香", "trackNumber": 1, "discNumber": 1},
            ],
        }

        session.return_value.get.side_effect = \
            lambda url, params=None, **kwargs: FakeResponse(responses[params["country"]])
        get = session.return_value.get

        album, tracks = catalog_itunes.itunes_album_detail("99", ScanOptions(country="tw"))

        self.assertEqual([call.kwargs["params"]["country"] for call in get.mock_calls], ["tw", "us"])
        self.assertEqual(album["id"], "99")
        self.assertEqual(album["name"], "七里香")
        self.assertEqual([t["id"] for t in tracks], ["100"])

    @patch("cntag.catalog_itunes.http_session")
    def test_album_detail_continues_when_storefront_has_collection_but_no_tracks(self, session):
        responses = {
            "us": [
                {"wrapperType": "collection", "collectionId": 1883630666,
                 "collectionName": "THE PROTEGE", "artistName": "Gareth.T", "trackCount": 12},
            ],
            "tw": [
                {"wrapperType": "collection", "collectionId": 1883630666,
                 "collectionName": "THE PROTEGE", "artistName": "Gareth.T", "trackCount": 12},
                {"wrapperType": "track", "trackId": 1883630669, "trackName": "国际孤独等级",
                 "artistName": "Gareth.T", "collectionId": 1883630666,
                 "collectionName": "THE PROTEGE", "trackNumber": 1, "discNumber": 1},
            ],
        }

        session.return_value.get.side_effect = \
            lambda url, params=None, **kwargs: FakeResponse(responses[params["country"]])
        get = session.return_value.get

        album, tracks = catalog_itunes.itunes_album_detail("1883630666", ScanOptions(country="us"))

        self.assertEqual([call.kwargs["params"]["country"] for call in get.mock_calls], ["us", "tw"])
        self.assertEqual(album["storefront"], "tw")
        self.assertEqual([t["name"] for t in tracks], ["国际孤独等级"])

    @patch("cntag.catalog_itunes.http_session")
    def test_artist_album_lookup_merges_song_search_collections(self, session):
        def fake_get(url, params=None, **kwargs):
            if params.get("entity") == "musicArtist":
                return FakeResponse([
                    {"wrapperType": "artist", "artistId": 1, "artistName": "Gareth.T"},
                ])
            if params.get("entity") == "album":
                return FakeResponse([
                    {"wrapperType": "artist", "artistId": 1, "artistName": "Gareth.T"},
                    {"wrapperType": "collection", "collectionId": 10,
                     "collectionName": "to be honest", "artistName": "Gareth.T", "trackCount": 9},
                ])
            if params.get("entity") == "song" and params.get("attribute") == "artistTerm":
                return FakeResponse([
                    {"wrapperType": "track", "trackId": 6769327013, "trackName": "玻璃",
                     "artistName": "Gareth.T", "collectionId": 6769327003,
                     "collectionName": "玻璃 - Single", "trackCount": 1},
                ])
            return FakeResponse([])

        session.return_value.get.side_effect = fake_get

        albums = catalog_itunes._itunes_lookup_artist_albums("Gareth.T", ScanOptions(country="us"))

        self.assertEqual([a["collectionId"] for a in albums], [10, 6769327003])
        self.assertEqual(albums[1]["collectionName"], "玻璃 - Single")
        self.assertEqual(albums[1]["trackCount"], 1)

    @patch("cntag.catalog_itunes.http_session")
    def test_artist_album_lookup_merges_generic_song_collections_across_catalog_storefronts(self, session):
        def fake_get(url, params=None, **kwargs):
            if params.get("entity") == "musicArtist":
                return FakeResponse([
                    {"wrapperType": "artist", "artistId": 1, "artistName": "Gareth.T"},
                ])
            if params.get("entity") == "album":
                return FakeResponse([
                    {"wrapperType": "artist", "artistId": 1, "artistName": "Gareth.T"},
                ])
            if params.get("entity") == "song" and params.get("attribute") == "artistTerm":
                return FakeResponse([])
            if params.get("entity") == "song" and params.get("country") == "cn":
                return FakeResponse([
                    {"wrapperType": "track", "trackId": 6769327013, "trackName": "玻璃",
                     "artistName": "Gareth.T", "collectionId": 6769327003,
                     "collectionName": "玻璃 - Single", "trackCount": 1},
                ])
            return FakeResponse([])

        session.return_value.get.side_effect = fake_get
        get = session.return_value.get

        albums = catalog_itunes._itunes_lookup_artist_albums("Gareth.T", ScanOptions(country="us"))

        self.assertEqual([a["collectionId"] for a in albums], [6769327003])
        song_calls = [
            call.kwargs["params"]
            for call in get.mock_calls
            if call.kwargs["params"].get("entity") == "song"
        ]
        self.assertIn("cn", [params["country"] for params in song_calls])

    @patch("cntag.catalog_itunes.http_session")
    def test_artist_song_album_candidates_preserve_apple_relevance_order(self, session):
        first_response = [
            {"wrapperType": "track", "trackId": 1, "trackName": "B Song",
             "artistName": "Gareth.T", "collectionId": 20,
             "collectionName": "B Song - Single", "trackCount": 1},
            {"wrapperType": "track", "trackId": 2, "trackName": "A Song",
             "artistName": "Gareth.T", "collectionId": 10,
             "collectionName": "A Song - Single", "trackCount": 1},
        ]
        seen_song_call = False

        def fake_get(url, params=None, **kwargs):
            nonlocal seen_song_call
            if params.get("entity") == "song" and not seen_song_call:
                seen_song_call = True
                return FakeResponse(first_response)
            return FakeResponse([])

        session.return_value.get.side_effect = fake_get

        candidates = catalog_itunes._itunes_artist_song_album_candidates("Gareth.T", ScanOptions(country="us"))

        self.assertEqual([album["id"] for album, _tracks in candidates], ["20", "10"])

    @patch("cntag.catalog_itunes.http_session")
    def test_itunes_results_are_cached_and_clearable(self, session):
        session.return_value.get.return_value = FakeResponse([
            {"wrapperType": "collection", "collectionId": 55, "collectionName": "范特西"},
        ])
        opts = ScanOptions(country="tw", limit=5)
        first = catalog_itunes.itunes_search_albums("周杰伦 范特西", opts)
        calls_after_first = session.return_value.get.call_count
        second = catalog_itunes.itunes_search_albums("周杰伦 范特西", opts)
        self.assertEqual(session.return_value.get.call_count, calls_after_first)
        self.assertEqual([a["collectionId"] for a in first], [55])
        self.assertEqual([a["collectionId"] for a in second], [55])

        self.assertGreater(cache.stats()["total"], 0)
        cache.clear()
        self.assertEqual(cache.stats()["total"], 0)
        catalog_itunes.itunes_search_albums("周杰伦 范特西", opts)
        self.assertGreater(session.return_value.get.call_count, calls_after_first)

    @patch("cntag.catalog_itunes.cancellable_sleep", return_value=False)
    @patch("cntag.catalog_itunes.http_session")
    def test_itunes_retries_rate_limit_and_normalizes_genre_and_albumartist(self, session, _sleep):
        class RateLimited:
            status_code = 429

            def raise_for_status(self):
                raise AssertionError("should retry before raise_for_status")

        payload = FakeResponse([
            {"wrapperType": "collection", "collectionId": 88, "collectionName": "葉惠美",
             "artistName": "周杰倫", "trackCount": 1, "primaryGenreName": "華語流行樂"},
            {"wrapperType": "track", "trackId": 89, "trackName": "晴天",
             "artistName": "周杰倫", "collectionArtistName": "周杰倫",
             "collectionId": 88, "collectionName": "葉惠美",
             "primaryGenreName": "華語流行樂", "trackNumber": 3, "discNumber": 1},
        ])
        session.return_value.get.side_effect = [RateLimited(), payload]

        album, tracks = catalog_itunes.itunes_album_detail("88", ScanOptions(country="tw"))
        self.assertEqual(album["name"], "叶惠美")
        self.assertEqual(tracks[0]["genre"], "华语流行乐")
        self.assertEqual(tracks[0]["album_artist_name"], "周杰伦")

    @patch("cntag.catalog_itunes.http_session")
    def test_cancel_prevents_http_calls(self, session):
        import threading
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(
            catalog_itunes.itunes_search_albums("周杰伦", ScanOptions(), cancel=cancel),
            [],
        )
        session.return_value.get.assert_not_called()

    @patch("cntag.catalog_itunes.cancellable_sleep", return_value=False)
    @patch("cntag.catalog_itunes.http_session")
    def test_rate_limit_trips_cooldown_for_extra_storefronts(self, session, _sleep):
        class Forbidden:
            status_code = 403

            def raise_for_status(self):
                raise AssertionError("should circuit-break on 403")

        session.return_value.get.return_value = Forbidden()
        res = catalog_itunes._itunes_get_results(
            catalog_itunes.ITUNES_SEARCH_URL, {"term": "x", "country": "tw"},
        )
        self.assertIsNone(res)
        self.assertTrue(catalog_itunes._cooldown.active())
        calls_before = session.return_value.get.call_count
        # Cooldown-respecting extra probes immediately short-circuit with 0 HTTP calls.
        extra = catalog_itunes._itunes_get_results(
            catalog_itunes.ITUNES_SEARCH_URL, {"term": "y", "country": "jp"},
            respect_cooldown=True,
        )
        self.assertIsNone(extra)
        self.assertEqual(session.return_value.get.call_count, calls_before)

    @patch("cntag.catalog_itunes.http_session")
    def test_artist_song_candidates_stop_early_when_primary_storefront_is_rich(self, session):
        rich = [
            {"wrapperType": "track", "trackId": i, "trackName": f"歌{i}",
             "artistName": "周杰伦", "collectionId": 100 + i,
             "collectionName": f"专辑{i}", "trackCount": 10}
            for i in range(1, 10)
        ]
        session.return_value.get.side_effect = lambda url, params=None, **kw: (
            FakeResponse(rich) if params.get("country") == "tw" else FakeResponse([])
        )
        cands = catalog_itunes._itunes_artist_song_album_candidates("周杰伦", ScanOptions(country="tw"))
        self.assertEqual(len(cands), 9)
        queried_countries = {c.kwargs["params"]["country"] for c in session.return_value.get.mock_calls}
        self.assertNotIn("jp", queried_countries)
        self.assertNotIn("hk", queried_countries)


if __name__ == "__main__":
    unittest.main()


class TranslateAlbumArtistTests(unittest.TestCase):
    """Phase A must not let a wrong artist win on name/track-count alone."""

    @patch("cntag.catalog_itunes.itunes_search_albums")
    def test_wrong_artist_single_loses_to_correct_artist(self, search):
        search.return_value = [
            {"collectionId": 999, "collectionName": "幽幽七里香 - Single",
             "artistName": "谢惜萍", "trackCount": 3},
            {"collectionId": 111, "collectionName": "七里香",
             "artistName": "周杰伦", "trackCount": 10},
        ]
        with patch("cntag.catalog_itunes._itunes_lookup_artist_albums",
                   return_value=[]):
            result = catalog_itunes.itunes_translate_album(
                "七里香", "周杰伦", 3, ScanOptions())
        self.assertIsNotNone(result)
        self.assertEqual(result["album_id"], "111")
        self.assertEqual(result["artist_name"], "周杰伦")

    @patch("cntag.catalog_itunes.itunes_search_albums")
    def test_wrong_artist_can_never_early_return(self, search):
        search.return_value = [
            {"collectionId": 999, "collectionName": "幽幽七里香 - Single",
             "artistName": "谢惜萍", "trackCount": 3},
        ]
        with patch("cntag.catalog_itunes._itunes_lookup_artist_albums",
                   return_value=[]):
            result = catalog_itunes.itunes_translate_album(
                "七里香", "周杰伦", 3, ScanOptions())
        self.assertIsNotNone(result)
        self.assertLess(result["score"], 0.85)
