import _isolate  # noqa: F401
import unittest

from cntag.romanization import lookup_artist_alias, wade_giles_to_pinyin
from cntag.textutil import (
    EDITION_CONFLICT_SCORE,
    album_name_score,
    artists_match,
    looks_like_pinyin,
    name_match_score,
    to_zh_cn,
)


class ArtistsMatchTests(unittest.TestCase):
    def test_traditional_vs_simplified_is_true(self):
        self.assertIs(artists_match("周杰倫", "周杰伦"), True)

    def test_multi_artist_part_match_is_true(self):
        self.assertIs(artists_match("周杰伦/费玉清", "周杰伦"), True)

    def test_different_cjk_artists_is_false(self):
        self.assertIs(artists_match("谢惜萍", "周杰伦"), False)

    def test_unknown_one_cjk_one_latin_is_none(self):
        self.assertIs(artists_match("Unknown Indie Artist", "周杰伦"), None)

    def test_known_english_alias_matches_chinese_artist(self):
        self.assertIs(artists_match("Jay Chou", "周杰伦"), True)
        self.assertIs(artists_match("Eason Chan", "陳奕迅"), True)
        self.assertIs(artists_match("Jay Chou", "谢惜萍"), False)

    def test_case_insensitive_latin_is_true(self):
        self.assertIs(artists_match("Jay Chou", "JAY CHOU"), True)

    def test_empty_is_none(self):
        self.assertIsNone(artists_match("", "周杰伦"))
        self.assertIsNone(artists_match("周杰伦", ""))

    def test_pinyin_name_outside_the_alias_table_matches(self):
        self.assertIsNone(lookup_artist_alias("Wang Xiaoming"))
        self.assertIs(artists_match("Wang Xiaoming", "王小明"), True)
        # A romanization of someone else can't be told from a stage name.
        self.assertIsNone(artists_match("Li Dahua", "王小明"))

    def test_latin_containment_needs_whole_words(self):
        self.assertIs(artists_match("Eve", "Steve Chou"), False)
        self.assertIs(artists_match("Jay", "Jay Chou"), True)


class NameMatchScoreTests(unittest.TestCase):
    def test_short_title_inside_longer_one_is_not_a_strong_match(self):
        for query, candidate in (("Ai", "爱情"), ("Wo Ai Ni", "我"), ("A", "晴天"),
                                 ("Qing Tian", "晴天娃娃"), ("An Jing", "安静了")):
            self.assertLess(name_match_score(query, candidate), 0.9, (query, candidate))

    def test_u_umlaut_spellings(self):
        for query in ("Lu Guang", "Lv Guang", "Lyu Guang", "Lü Guang"):
            self.assertEqual(name_match_score(query, "绿光"), 1.0, query)
        self.assertEqual(name_match_score("Nu Ren Hua", "女人花"), 1.0)

    def test_tone_marked_pinyin(self):
        self.assertEqual(name_match_score("Yè Huìměi", "叶惠美"), 1.0)
        self.assertEqual(name_match_score("Yǐ fù zhī míng", "以父之名"), 1.0)

    def test_polyphonic_characters_accept_any_reading(self):
        self.assertEqual(name_match_score("Chong Lai", "重来"), 1.0)
        self.assertEqual(name_match_score("Zhong Lai", "重来"), 1.0)
        self.assertEqual(name_match_score("Hang Xing", "行星"), 1.0)

    def test_bilingual_and_annotated_names(self):
        self.assertEqual(name_match_score("Qing Tian", "晴天 Clear Day"), 1.0)
        self.assertEqual(name_match_score("Clear Day", "晴天 Clear Day"), 1.0)
        self.assertEqual(name_match_score("Qing Tian", "晴天 (Live)"), 1.0)
        self.assertEqual(name_match_score("Qing Tian (Album Version)", "晴天"), 1.0)

    def test_chinese_against_chinese_compares_characters(self):
        self.assertEqual(name_match_score("晴天", "晴天"), 1.0)
        self.assertEqual(name_match_score("葉惠美", "叶惠美"), 1.0)
        self.assertLess(name_match_score("晴天", "情天"), 0.9)   # homophone, different title
        self.assertEqual(name_match_score("周杰伦", "Zhou Jielun"), 1.0)

    def test_unrelated_pinyin_titles_score_low(self):
        self.assertLess(name_match_score("Dao Xiang", "七里香"), 0.65)

    def test_looks_like_pinyin(self):
        for text in ("Dao Xiang", "Daoxiang", "Lv Guang", "Yè Huìměi"):
            self.assertTrue(looks_like_pinyin(text), text)
        for text in ("Sunny Day", "Rice Field", "Hoi Fut Tin Hung", "晴天", "Track 02", ""):
            self.assertFalse(looks_like_pinyin(text), text)


class AlbumNameScoreTests(unittest.TestCase):
    def test_different_years_are_different_albums(self):
        self.assertGreater(name_match_score("Live 2007", "Live 2008"), 0.8)
        self.assertLessEqual(album_name_score("Live 2007", "Live 2008"), EDITION_CONFLICT_SCORE)
        # The 2008 concert's name loses its bracket and is then just the
        # artist's name, which the 2011 concert's name contains.
        query = "15 Khalil Fong Live in Hong Kong 2011 (15 Khalil Live in HK 2011)"
        self.assertLessEqual(album_name_score(query, "Khalil Fong (Wonderland Live 2008)"), EDITION_CONFLICT_SCORE)
        self.assertGreater(album_name_score(query, "15 live in Hong Kong"), 0.65)

    def test_a_live_recording_is_not_the_studio_album(self):
        self.assertGreater(name_match_score("This Love Live 2007", "愛愛愛 This Love"), 0.8)
        self.assertLessEqual(album_name_score("This Love Live 2007", "愛愛愛 This Love"), EDITION_CONFLICT_SCORE)
        self.assertLessEqual(album_name_score("Ku Ai (Live)", "酷爱"), EDITION_CONFLICT_SCORE)
        # Both sides live, in any language, or "live" as an ordinary word.
        for query, name in (("Ku Ai Zhang Jing Xuan Yan Chang Hui (Live)", "酷爱张敬轩演唱会"),
                            ("Hins Cheung Unplugged in Guangzhou", "Unplugged第一乐章音乐会"),
                            ("Timeless Live in Hong Kong 2009", "Timeless 演唱會Live專輯"),
                            ("Live for Love", "Live for Love 为爱而生"), ("Olive", "Olive")):
            self.assertEqual(album_name_score(query, name), name_match_score(query, name), (query, name))

    def test_a_year_on_one_side_or_in_common_changes_nothing(self):
        for query, name in (("Ku Ai (Remastered 2019)", "酷爱"), ("七里香", "七里香 (2004)"),
                            ("2004 Wu Yu Lun Bi Yan Chang Hui", "2004无与伦比演唱会 (2005 Edition)"),
                            ("1234567", "1234567")):
            self.assertEqual(album_name_score(query, name), name_match_score(query, name), (query, name))


class SimplifiedConversionTests(unittest.TestCase):
    def test_converts_characters_but_not_vocabulary(self):
        self.assertEqual(to_zh_cn("愛在西元前", True), "爱在西元前")
        self.assertEqual(to_zh_cn("網路", True), "网路")
        self.assertEqual(to_zh_cn("髮如雪", True), "发如雪")
        self.assertEqual(to_zh_cn("愛在西元前", False), "愛在西元前")


class RomanizationTests(unittest.TestCase):
    def test_offline_artist_alias_lookup(self):
        self.assertEqual(lookup_artist_alias("Jay Chou"), "周杰伦")
        self.assertEqual(lookup_artist_alias("Chou, Jay"), "周杰伦")
        self.assertEqual(lookup_artist_alias("Eason Chan (HK)"), "陈奕迅")
        self.assertEqual(lookup_artist_alias("G.E.M."), "邓紫棋")
        self.assertEqual(lookup_artist_alias("Teresa Teng"), "邓丽君")
        self.assertIsNone(lookup_artist_alias("Unknown Indie Artist"))

    def test_wade_giles_matching(self):
        self.assertEqual(wade_giles_to_pinyin("Chou Chieh-lun"), "zhoujielun")
        self.assertGreaterEqual(name_match_score("Chou Chieh-lun", "周杰伦"), 0.95)
        self.assertEqual(name_match_score("Yeh Hui-mei", "叶惠美"), 1.0)
        self.assertGreaterEqual(name_match_score("Teng Li-chun", "邓丽君"), 0.95)
        self.assertGreaterEqual(name_match_score("Chang Hsueh-you", "张学友"), 0.90)

    def test_cantonese_jyutping_and_hk_matching(self):
        self.assertEqual(name_match_score("Hoi Fut Tin Hung", "海阔天空"), 1.0)
        self.assertEqual(name_match_score("Hei Fun Nei", "喜欢你"), 1.0)
        self.assertGreaterEqual(name_match_score("Fau Kwa", "浮夸"), 0.90)
        self.assertGreaterEqual(name_match_score("Gwang Fai Sui Yuet", "光辉岁月"), 0.90)


if __name__ == "__main__":
    unittest.main()
