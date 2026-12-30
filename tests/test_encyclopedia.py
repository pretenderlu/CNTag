import _isolate  # noqa: F401
import unittest
from unittest.mock import MagicMock, patch

from cntag import cache, encyclopedia, http


def _response(status, payload=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload if payload is not None else {}
    return r


class EncyclopediaCacheTests(unittest.TestCase):
    def setUp(self):
        cache.clear()
        encyclopedia._wd_cooldown.reset()

    def age(self, ns, key, seconds):
        with cache._LOCK:
            cache._conn().execute("UPDATE cache SET ts = ts - ? WHERE ns = ? AND k = ?", (seconds, ns, key))

    @patch("cntag.encyclopedia._mb_get")
    def test_an_artist_not_found_is_asked_again_after_three_days(self, mb_get):
        mb_get.return_value = {"artists": []}
        self.assertIsNone(encyclopedia._mb_find_artist("Someone New"))
        self.assertIsNone(encyclopedia._mb_find_artist("Someone New"))
        self.assertEqual(mb_get.call_count, 1)          # the miss is remembered...
        self.age("mb_artist", "someone new", 4 * 24 * 3600)
        encyclopedia._mb_find_artist("Someone New")
        self.assertEqual(mb_get.call_count, 2)          # ...but not for 30 days

    @patch("cntag.encyclopedia._mb_get")
    def test_a_found_discography_is_kept_for_the_full_ttl(self, mb_get):
        mb_get.return_value = {"release-groups": [{"id": "rg-1", "title": "葉惠美"}]}
        encyclopedia._mb_artist_albums("artist-x")
        self.age("mb_albums", "artist-x", 4 * 24 * 3600)
        self.assertEqual(encyclopedia._mb_artist_albums("artist-x")[0]["name"], "葉惠美")
        self.assertEqual(mb_get.call_count, 1)

    @patch("cntag.encyclopedia.http_session")
    def test_wikidata_albums_not_found_are_asked_again_after_three_days(self, session):
        session.return_value.get.return_value = _response(200, {"results": {"bindings": []}})
        self.assertEqual(encyclopedia._wd_artist_albums("Q1"), [])
        encyclopedia._wd_artist_albums("Q1")
        self.assertEqual(session.return_value.get.call_count, 1)
        self.age("wd_albums", "Q1", 4 * 24 * 3600)
        encyclopedia._wd_artist_albums("Q1")
        self.assertEqual(session.return_value.get.call_count, 2)


class WikidataRequestTests(unittest.TestCase):
    def setUp(self):
        cache.clear()
        encyclopedia._wd_cooldown.reset()
        encyclopedia._wd_limiter.reset()

    def tearDown(self):
        encyclopedia._wd_cooldown.reset()

    @patch("cntag.encyclopedia.http_session")
    def test_a_refused_sparql_query_backs_off_and_is_not_cached(self, session):
        session.return_value.get.return_value = _response(429)
        before = http.failures_noted()
        self.assertEqual(encyclopedia._wd_artist_albums("Q1"), [])
        self.assertTrue(encyclopedia._wd_cooldown.active())
        self.assertEqual(cache.lookup("wd_albums", "Q1"), (False, None))
        # While cooling down, neither the API nor the query service is asked.
        self.assertIsNone(encyclopedia._wd_find_artist("Khalil Fong"))
        self.assertEqual(encyclopedia._wd_artist_albums("Q1"), [])
        self.assertEqual(session.return_value.get.call_count, 1)
        # The refusal and both skipped lookups count as "couldn't ask", so the
        # album is retried later instead of reported as unmatched.
        self.assertEqual(http.failures_noted(), before + 3)

    @patch("cntag.encyclopedia.http_session")
    def test_sparql_query_waits_its_turn(self, session):
        session.return_value.get.return_value = _response(200, {"results": {"bindings": []}})
        with patch.object(encyclopedia._wd_limiter, "acquire", return_value=False) as acquire:
            self.assertEqual(encyclopedia._wd_artist_albums("Q1"), [])
        acquire.assert_called_once()
        session.return_value.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
