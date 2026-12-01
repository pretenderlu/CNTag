import _isolate  # noqa: F401
import unittest

from cntag.models import ScanOptions, normalize_sources


class SearchSourceTests(unittest.TestCase):
    def test_default_sources_prefer_musicbrainz_then_itunes(self):
        self.assertEqual(ScanOptions().sources, ("musicbrainz", "itunes"))
        self.assertEqual(normalize_sources(None), ("musicbrainz", "itunes"))

    def test_sources_are_cleaned_deduped_and_legacy_ignored(self):
        self.assertEqual(
            normalize_sources(" qq, kugou, discogs, musicbrainz, itunes, QQ "),
            ("qq", "kugou", "discogs", "musicbrainz", "itunes"),
        )
        self.assertEqual(
            normalize_sources(["NetEase", "itunes"]),
            ("itunes",),
        )
        self.assertEqual(
            normalize_sources(["netease"]),
            ("musicbrainz", "itunes"),
        )

    def test_empty_or_unknown_sources_are_rejected(self):
        with self.assertRaises(ValueError):
            normalize_sources([])
        with self.assertRaises(ValueError):
            normalize_sources(["spotify"])


class CatalogRegistryTests(unittest.TestCase):
    def test_every_known_source_is_registered(self):
        from cntag.models import KNOWN_SOURCES
        from cntag.resolve import SOURCES
        from cntag.ui.options import SOURCE_PRESETS

        self.assertEqual(set(SOURCES), set(KNOWN_SOURCES))
        for key, source in SOURCES.items():
            self.assertIsNotNone(source.resolve, key)
            self.assertIsNotNone(source.detail, key)
            self.assertIsNotNone(source.candidates, key)
        for preset in SOURCE_PRESETS:
            self.assertLessEqual(set(preset), set(SOURCES))

    def test_dispatch_goes_through_the_registry(self):
        from unittest.mock import patch

        from cntag import resolve
        from cntag.models import ScanOptions

        opts = ScanOptions(sources=("discogs", "musicbrainz"))
        with patch("cntag.resolve.qq_album_detail", return_value=({"id": "m"}, [{"id": "t"}])) as detail:
            self.assertEqual(resolve.album_detail("qq", "m", opts), ({"id": "m"}, [{"id": "t"}]))
            detail.assert_called_once_with("m", opts, cancel=None)
        self.assertEqual(resolve.album_detail("spotify", "x", opts), ({}, []))
        self.assertEqual(resolve.search_songs("discogs", "q", opts), [])   # Discogs has no song search

        # Identifier lookups follow the user's source order and stop at the first hit.
        with patch("cntag.resolve.discogs_resolve_by_barcode", return_value=None) as discogs, \
             patch("cntag.resolve.mb_resolve_by_identifiers",
                   return_value=({"id": "r"}, [{"id": "t"}], "mb-isrc")) as mb:
            hit = resolve.identify_album([], opts)
        self.assertEqual(hit, ("musicbrainz", {"id": "r"}, [{"id": "t"}], "mb-isrc"))
        discogs.assert_called_once()
        mb.assert_called_once()


if __name__ == "__main__":
    unittest.main()
