import _isolate  # noqa: F401
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cntag import cache, catalog_itunes, http
from cntag.matching import scan_folder_per_track
from cntag.models import ScanOptions


class RateLimiterTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(http, "pacing_enabled", True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = 0.0

    def limiter(self, calls=3, period=60.0):
        return http.RateLimiter("Test", calls, period, clock=lambda: self.now)

    def test_allows_the_quota_then_refuses_without_waiting(self):
        limiter = self.limiter()
        for moment in (0.0, 10.0, 20.0):
            self.now = moment
            self.assertTrue(limiter.acquire(wait=False))
        self.assertFalse(limiter.acquire(wait=False))
        self.now = 59.0
        self.assertFalse(limiter.acquire(wait=False))
        self.now = 60.0                      # the first call has left the window
        self.assertTrue(limiter.acquire(wait=False))
        self.assertFalse(limiter.acquire(wait=False))

    def test_waits_until_a_slot_frees_up_and_says_so(self):
        limiter = self.limiter(calls=1, period=10.0)
        self.assertTrue(limiter.acquire())
        waits, notices = [], []

        def fake_sleep(seconds, _cancel=None):
            waits.append(seconds)
            self.now += seconds
            return False

        with patch.object(http, "cancellable_sleep", side_effect=fake_sleep), \
             patch.object(http, "pacing_listener", lambda name, seconds: notices.append((name, seconds))):
            self.assertTrue(limiter.acquire())
        self.assertEqual(waits, [10.0])
        self.assertEqual(notices, [("Test", 10.0)])

    def test_cancel_ends_the_wait(self):
        limiter = self.limiter(calls=1, period=3600.0)
        limiter.acquire()
        cancel = threading.Event()
        cancel.set()
        started = time.monotonic()
        self.assertFalse(limiter.acquire(cancel))
        self.assertLess(time.monotonic() - started, 1.0)

    def test_itunes_skips_optional_lookups_when_the_minute_is_used_up(self):
        cache.clear()
        catalog_itunes._reset_rate_limit()
        self.addCleanup(catalog_itunes._reset_rate_limit)
        with patch.object(catalog_itunes, "http_session") as session:
            session.return_value.get.return_value.status_code = 200
            session.return_value.get.return_value.json.return_value = {"results": [{"x": 1}]}
            for i in range(catalog_itunes.ITUNES_CALLS_PER_MINUTE):
                self.assertIsNotNone(catalog_itunes._itunes_get_results(
                    catalog_itunes.ITUNES_SEARCH_URL, {"term": f"q{i}"}))
            calls = session.return_value.get.call_count
            # An extra-storefront lookup is dropped rather than queued...
            self.assertIsNone(catalog_itunes._itunes_get_results(
                catalog_itunes.ITUNES_SEARCH_URL, {"term": "extra"}, respect_cooldown=True))
            self.assertEqual(session.return_value.get.call_count, calls)
            # ...while anything already cached is still answered.
            self.assertIsNotNone(catalog_itunes._itunes_get_results(
                catalog_itunes.ITUNES_SEARCH_URL, {"term": "q0"}, respect_cooldown=True))


class FailureTrackingTests(unittest.TestCase):
    def test_refusals_and_cooldown_skips_count_as_failures_but_empty_answers_do_not(self):
        from cntag import catalog_qq

        cache.clear()
        catalog_qq._reset_cooldown()
        self.addCleanup(catalog_qq._reset_cooldown)
        with patch.object(catalog_qq, "http_session") as session:
            post = session.return_value.post
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"req": {"code": 0, "data": {"body": {}}}}
            before = http.failures_noted()
            self.assertEqual(catalog_qq.qq_search_songs("nothing here", ScanOptions()), [])
            self.assertEqual(http.failures_noted(), before)          # asked and answered: not a failure

            post.return_value.status_code = 403
            catalog_qq.qq_search_songs("refused", ScanOptions())
            self.assertEqual(http.failures_noted(), before + 1)
            self.assertTrue(catalog_qq._cooldown.active())
            calls = post.call_count
            catalog_qq.qq_search_songs("while cooling down", ScanOptions())
            self.assertEqual(post.call_count, calls)                  # not sent...
            self.assertEqual(http.failures_noted(), before + 2)      # ...and not mistaken for "not found"

    def test_musicbrainz_retries_busy_answers_but_not_a_dead_network(self):
        import requests

        from cntag import encyclopedia

        busy = type("R", (), {"status_code": 503})()
        fine = type("R", (), {"status_code": 200, "json": lambda self: {"ok": True}})()
        with patch.object(encyclopedia, "_mb_throttle", return_value=False), \
             patch.object(encyclopedia, "cancellable_sleep", return_value=False) as sleep, \
             patch.object(encyclopedia, "http_session") as session:
            session.return_value.get.side_effect = [busy, busy, busy, fine]
            self.assertEqual(encyclopedia._mb_get("artist", {}), {"ok": True})
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [1.5, 3.0, 4.5])

            before = http.failures_noted()
            session.return_value.get.side_effect = [busy] * 4
            self.assertIsNone(encyclopedia._mb_get("artist", {}))
            self.assertEqual(http.failures_noted(), before + 1)

            session.return_value.get.reset_mock()
            session.return_value.get.side_effect = requests.exceptions.ConnectionError("offline")
            self.assertIsNone(encyclopedia._mb_get("artist", {}))
            self.assertEqual(session.return_value.get.call_count, 2)   # one retry, then give up

    def test_cache_lookup_keeps_empty_answers_for_the_short_ttl_only(self):
        cache.set("qq_api", "full", {"a": 1})
        cache.set("qq_api", "empty", {})
        self.assertEqual(cache.lookup("qq_api", "full", 100, 10), (True, {"a": 1}))
        self.assertEqual(cache.lookup("qq_api", "empty", 100, 10), (True, {}))
        with cache._LOCK:
            cache._conn().execute("UPDATE cache SET ts = ts - 50 WHERE ns = 'qq_api'")
        self.assertEqual(cache.lookup("qq_api", "full", 100, 10), (True, {"a": 1}))
        self.assertEqual(cache.lookup("qq_api", "empty", 100, 10), (False, None))
        self.assertEqual(cache.lookup("qq_api", "missing", 100, 10), (False, None))


class CacheMaintenanceTests(unittest.TestCase):
    def setUp(self):
        with cache._LOCK:
            cache._conn().execute("DELETE FROM cache")   # including the purge bookkeeping

    def age(self, ns, key, seconds):
        with cache._LOCK:
            cache._conn().execute("UPDATE cache SET ts = ts - ? WHERE ns = ? AND k = ?", (seconds, ns, key))

    def test_purge_removes_only_entries_past_the_longest_ttl(self):
        cache.set("itunes_api", "old", [1])
        cache.set("itunes_api", "fresh", [2])
        self.age("itunes_api", "old", cache.CACHE_TTL_SECONDS + 60)
        self.assertEqual(cache.purge_expired(), 1)
        self.assertIsNone(cache.get("itunes_api", "old"))
        self.assertEqual(cache.get("itunes_api", "fresh"), [2])

    def test_purge_runs_at_most_once_per_interval(self):
        cache.set("mb_release", "old", {"a": 1})
        self.age("mb_release", "old", cache.CACHE_TTL_SECONDS + 60)
        self.assertEqual(cache.purge_if_due(), 1)
        cache.set("mb_release", "old2", {"a": 1})
        self.age("mb_release", "old2", cache.CACHE_TTL_SECONDS + 60)
        self.assertEqual(cache.purge_if_due(), 0)          # already done today
        self.assertEqual(cache.stats()["total"], 1)        # bookkeeping isn't counted as cache

    def test_clear_reports_only_cached_entries(self):
        cache.purge_if_due()
        cache.set("qq_api", "k", {"a": 1})
        self.assertEqual(cache.clear(), 1)
        self.assertEqual(cache.stats()["total"], 0)


class PerTrackPacingTests(unittest.TestCase):
    def run_fallback(self, search):
        tagged = [(Path(f"{i}.flac"), {"title": f"Song {i}", "artist": "Somebody"}) for i in range(3)]
        with patch("cntag.resolve.search_songs", side_effect=search), \
             patch("cntag.matching.cancellable_sleep", return_value=False) as sleep:
            scan_folder_per_track(tagged, ScanOptions(sources=("itunes",), delay=0.3))
        return sleep.call_count

    def test_no_delay_between_tracks_answered_from_the_cache(self):
        self.assertEqual(self.run_fallback(lambda *_a, **_k: []), 0)

    def test_delay_after_tracks_that_went_to_the_network(self):
        def search(*_a, **_k):
            http._requests_sent += 1          # what the shared session does for a real request
            return []

        self.assertEqual(self.run_fallback(search), 3)


if __name__ == "__main__":
    unittest.main()
