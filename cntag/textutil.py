"""Text helpers: CJK detection, transliteration-aware name matching."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from functools import lru_cache
from typing import NamedTuple

from pypinyin import Style, lazy_pinyin, pinyin
from zhconv import convert as _zh_convert

from .romanization import cantonese_match_score, lookup_artist_alias, wade_giles_to_pinyin

CJK_RE = re.compile("[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")
_BRACKET_RE = re.compile(r"[\(\[（【][^\)\]）】]*[\)\]）】]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_LATIN_TOKEN_RE = re.compile(r"[a-z]+")
_KEY_STRIP_RE = re.compile(r"[\W_]+")
# Album artists that say nothing about who is singing.
GENERIC_ARTISTS = frozenset({"various artists", "various", "va", "v.a.", "群星", "合辑", "合輯"})


def has_cjk(s: str) -> bool:
    return bool(s and CJK_RE.search(s))


# Invisible characters that web pages and catalogs leave in names: soft
# hyphen, zero-width space, word joiner, BOM and direction marks. Zero-width
# (non-)joiners stay; emoji sequences and some scripts need them.
_INVISIBLE_RE = re.compile("[\u00ad\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")


def clean_name(s: str) -> str:
    """A catalog name as it should be written to a tag: without invisible
    characters or surrounding whitespace."""
    return _INVISIBLE_RE.sub("", s or "").strip()


def most_common_name(values, ignore_generic: bool = False) -> tuple[str, float]:
    """The most frequent non-empty value (compared without case, returned as
    first written) and its share of the values counted. With
    `ignore_generic`, names in GENERIC_ARTISTS aren't counted. ("", 0.0)
    when nothing is left."""
    counts: Counter[str] = Counter()
    first_seen: dict[str, str] = {}
    for raw in values:
        value = (raw or "").strip()
        key = value.casefold()
        if not value or (ignore_generic and key in GENERIC_ARTISTS):
            continue
        counts[key] += 1
        first_seen.setdefault(key, value)
    if not counts:
        return "", 0.0
    top, count = counts.most_common(1)[0]
    return first_seen[top], count / sum(counts.values())


def duration_seconds(value, unit: float = 1.0) -> float | None:
    """A positive length counted in `unit` seconds (1000 for milliseconds),
    in seconds rounded to 0.01; None when it isn't a positive number."""
    if isinstance(value, (int, float)) and value > 0:
        return round(value / unit, 2)
    return None


def parse_int(v) -> int | None:
    if v is None:
        return None
    s = str(v).split("/")[0].strip()
    try:
        return int(s)
    except ValueError:
        return None


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, (a or "").lower().strip(), (b or "").lower().strip()).ratio()


def to_zh_cn(text: str, simplified: bool) -> str:
    """Convert Traditional → Simplified characters when enabled.

    Uses zhconv's `zh-hans` table, which maps characters only. `zh-cn` also
    swaps regional vocabulary (網路 → 网络, 西元 → 公元) and so rewrites titles."""
    if not text or not simplified:
        return text or ""
    return _zh_convert(text, "zh-hans")


def _strip_marks(s: str) -> str:
    """Drop diacritics and fold width: `Yè Huìměi` → `Ye Huimei`, `ü` → `u`."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))


def normalize_text(s: str) -> str:
    """Lowercase, fold diacritics and strip everything but ASCII letters and
    digits. Used for transliteration matching."""
    return re.sub(r"[^a-z0-9]", "", _strip_marks(s or "").lower())


@lru_cache(maxsize=32768)
def fold_key(s: str) -> str:
    """Comparison key that keeps Chinese: Simplified characters, no
    diacritics, case or punctuation. `晴天 (Live)` → `晴天live`."""
    return _KEY_STRIP_RE.sub("", _zh_convert(_strip_marks(s or ""), "zh-hans").casefold())


@lru_cache(maxsize=32768)
def to_pinyin(s: str) -> str:
    """Chinese text → lowercase pinyin string (no separators, ü written as u).
    Empty string if input has no Chinese."""
    if not s:
        return ""
    try:
        return normalize_text(" ".join(lazy_pinyin(s, v_to_u=True)))
    except Exception:
        return ""


def _fold_pinyin(s: str) -> str:
    """Fold the spellings of ü people actually type (`lv`, `lyu`, `lu`) onto one."""
    return s.replace("lyu", "lu").replace("nyu", "nu").replace("v", "u")


@lru_cache(maxsize=1)
def _pinyin_syllables() -> frozenset[str]:
    from pypinyin.constants import PINYIN_DICT

    syllables = set()
    for readings in PINYIN_DICT.values():
        for reading in readings.split(","):
            syllable = normalize_text(reading)
            if syllable:
                syllables.add(syllable)
    return frozenset(syllables)


def _splits_into_syllables(token: str, syllables: frozenset[str]) -> bool:
    """Can a run-together word such as `daoxiang` be cut into pinyin syllables?"""
    reachable = [True] + [False] * len(token)
    for end in range(2, len(token) + 1):
        reachable[end] = any(
            reachable[start] and token[start:end] in syllables
            for start in range(max(0, end - 6), end - 1)
        )
    return reachable[-1]


@lru_cache(maxsize=32768)
def looks_like_pinyin(text: str) -> bool:
    """True when the text is spelled entirely in Mandarin pinyin syllables,
    i.e. it romanizes some Chinese name rather than translating it."""
    if not text or has_cjk(text):
        return False
    tokens = [_fold_pinyin(t) for t in _LATIN_TOKEN_RE.findall(_strip_marks(text).lower())]
    if sum(len(t) for t in tokens) < 3:
        return False
    syllables = _pinyin_syllables()
    return all(
        t in syllables or (len(t) >= 4 and _splits_into_syllables(t, syllables))
        for t in tokens
    )


@lru_cache(maxsize=32768)
def _wade_giles(text: str) -> str:
    return _fold_pinyin(wade_giles_to_pinyin(text))


class _Form(NamedTuple):
    text: str
    cjk: bool
    norm: str                                      # ASCII letters and digits
    key: str                                       # literal key, keeps Chinese
    pinyin: str                                    # folded pinyin; the folded norm for Latin text
    readings: tuple[frozenset[str], ...] | None    # every reading of each character, purely Chinese text only
    tokens: tuple[str, ...]                        # folded Latin syllables


def _variants(text: str) -> list[str]:
    """The name itself, the name without bracketed notes, and for bilingual
    names such as `晴天 Clear Day` the Chinese and the Latin half."""
    out = [text]
    bare = _BRACKET_RE.sub(" ", text).strip()
    if bare and bare != text:
        out.append(bare)
    base = bare or text
    if has_cjk(base) and _LATIN_RE.search(base):
        chinese = "".join(ch for ch in base if CJK_RE.match(ch))
        latin = CJK_RE.sub(" ", base).strip()
        if chinese:
            out.append(chinese)
        if len(normalize_text(latin)) >= 3:
            out.append(latin)
    return list(dict.fromkeys(out))


@lru_cache(maxsize=32768)
def _forms(text: str) -> tuple[_Form, ...]:
    forms = []
    for variant in _variants(text):
        norm = normalize_text(variant)
        cjk = has_cjk(variant)
        readings = None
        if cjk and not norm:
            try:
                readings = tuple(
                    frozenset(_fold_pinyin(normalize_text(r))
                              for r in pinyin(ch, style=Style.NORMAL, heteronym=True, v_to_u=True)[0])
                    for ch in variant if CJK_RE.match(ch)
                )
            except Exception:
                readings = None
        tokens = tuple(_fold_pinyin(t) for t in _LATIN_TOKEN_RE.findall(_strip_marks(variant).lower()))
        forms.append(_Form(variant, cjk, norm, fold_key(variant),
                           _fold_pinyin(to_pinyin(variant)), readings, tokens))
    return tuple(forms)


def _containment(a: str, b: str, base: float, span: float, min_len: int = 4) -> float:
    """Score for one string containing the other, scaled by how much of the
    longer one is covered: `qingtian` in `qingtianlive` rates high, `ai` in
    `aiqing` or `wo` in `woaini` not at all."""
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) < min_len or short not in long_:
        return 0.0
    return base + span * (len(short) / len(long_))


def _form_score(u: _Form, c: _Form) -> float:
    if u.cjk and c.cjk:
        # Two Chinese names: compare the characters, never the pinyin
        # (homophones are different titles).
        if u.key == c.key:
            return 1.0
        return max(_containment(u.key, c.key, 0.80, 0.12, min_len=2),
                   SequenceMatcher(None, u.key, c.key).ratio())

    best = 0.0
    if u.pinyin and c.pinyin:
        if u.pinyin == c.pinyin:
            return 1.0
        best = max(_containment(u.pinyin, c.pinyin, 0.80, 0.12),
                   SequenceMatcher(None, u.pinyin, c.pinyin).ratio())
    if u.norm and c.norm:
        if u.norm == c.norm:
            return 1.0
        best = max(best, _containment(u.norm, c.norm, 0.75, 0.10))
    if u.cjk == c.cjk:
        return best

    latin, chinese = (u, c) if c.cjk else (c, u)
    # Polyphonic characters: accept any reading when the syllables line up
    # one to one (`Chong Lai` for 重来, `Hang Xing` for 行星).
    if (chinese.readings and len(latin.tokens) == len(chinese.readings)
            and all(token in options for token, options in zip(latin.tokens, chinese.readings, strict=True))):
        return 1.0
    # Wade-Giles → Hanyu Pinyin (e.g. 'Chou Chieh-lun' → 'zhoujielun', 'Yeh Hui-mei' → 'yehuimei')
    wg = _wade_giles(latin.text)
    if wg and chinese.pinyin:
        if wg == chinese.pinyin:
            return 1.0
        best = max(best, _containment(wg, chinese.pinyin, 0.80, 0.12),
                   SequenceMatcher(None, wg, chinese.pinyin).ratio())
    # Cantonese Jyutping / HK romanization (e.g. 'Hoi Fut Tin Hung' → '海阔天空')
    return max(best, cantonese_match_score(latin.text, chinese.text))


@lru_cache(maxsize=65536)
def name_match_score(user_query: str, candidate_name: str) -> float:
    """Score similarity between two names, either of which may be Chinese,
    English, Mandarin pinyin (with or without tone marks), Wade-Giles or
    Cantonese romanization. Range: 0.0–1.0.

    Bracketed notes and the other half of a bilingual name are optional on
    both sides, so `Qing Tian` matches `晴天 (Live)` and `晴天 Clear Day` in full."""
    if not user_query or not candidate_name:
        return 0.0
    best = 0.0
    for u in _forms(user_query):
        for c in _forms(candidate_name):
            best = max(best, _form_score(u, c))
            if best >= 1.0:
                return 1.0
    return best


_YEAR_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
# A name that says it is a concert recording: `(Live)`, `Live 2007`, `Live in
# Hong Kong`, `... Live`, 演唱会, `Yan Chang Hui`. "Live" anywhere else (`Live
# for Love`) is just a word.
_LIVE_MARK_RE = re.compile(
    r"[(\[（【]\s*live(?![a-z])"
    r"|(?<![a-z])live\s*(?:$|[)\]）】:\-–]|(?:19|20)\d{2}|(?:in|at)(?![a-z])|@|版)"
    r"|演唱会|演唱會|音乐会|音樂會|现场|現場"
    r"|(?<![a-z])(?:concert|unplugged|yan\s*chang\s*hui|yin\s*yue\s*hui)(?![a-z])",
    re.I,
)
# Anything an album name may say about being recorded live.
_LIVE_HINT_RE = re.compile(
    r"演唱|音乐会|音樂會|现场|現場|巡回|巡迴"
    r"|(?<![a-z])(?:live|concert|unplugged|tour|on\s*stage|yan\s*chang\s*hui|yin\s*yue\s*hui)(?![a-z])",
    re.I,
)
# Two album names that are different editions share at most this much.
EDITION_CONFLICT_SCORE = 0.3


def album_name_score(query: str, album_name: str) -> float:
    """name_match_score for album names, plus two rules for names that are
    different editions however alike the rest reads: both give a year but no
    year is in both (`Live 2007` and `Live 2008`), or the query says it was
    recorded live and the album name says nothing of the kind (`This Love
    Live 2007` and the studio album `This Love`)."""
    score = name_match_score(query, album_name)
    query, album_name = query or "", album_name or ""
    query_years = set(_YEAR_RE.findall(query))
    album_years = set(_YEAR_RE.findall(album_name))
    if query_years and album_years and not query_years & album_years:
        return min(score, EDITION_CONFLICT_SCORE)
    if _LIVE_MARK_RE.search(query) and not _LIVE_HINT_RE.search(album_name):
        return min(score, EDITION_CONFLICT_SCORE)
    return score


_ARTIST_SPLIT_RE = re.compile(r"\s*(?:/|、|&|,|，|;|；|\bfeat\.?\b|\bfeaturing\b)\s*", re.I)
_ARTIST_STRIP_RE = re.compile("[^0-9a-zA-Z\u4e00-\u9fff]+")


def _artist_norm(s: str) -> str:
    return _ARTIST_STRIP_RE.sub("", to_zh_cn(s or "", True).casefold())


def _name_within(a: str, b: str) -> bool:
    """One artist name inside the other: any run of characters for Chinese
    (`五月天` in `五月天乐团`), whole words only for Latin (`Jay` in
    `Jay Chou`, but not `Eve` in `Steve Chou`)."""
    if has_cjk(a) or has_cjk(b):
        na, nb = _artist_norm(a), _artist_norm(b)
        return na in nb or nb in na
    ta = _LATIN_TOKEN_RE.findall(_strip_marks(a).lower())
    tb = _LATIN_TOKEN_RE.findall(_strip_marks(b).lower())
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if not short:
        return False
    return any(long_[i:i + len(short)] == short for i in range(len(long_) - len(short) + 1))


def artists_match(a: str, b: str) -> bool | None:
    """Do two artist names refer to the same artist?

    Returns None when a judgment can't be made: either side is empty, or
    exactly one side is Chinese and the other is neither a known alias nor
    its romanization (an English stage name can't be checked offline).
    Otherwise compares names after Traditional→Simplified conversion and
    punctuation stripping: equal or contained → True; any matching part
    after splitting on / 、 & , feat. → True; a transliteration-aware
    name_match_score >= 0.9 → True; else False."""
    a, b = (a or "").strip(), (b or "").strip()
    if not a or not b:
        return None
    if has_cjk(a) != has_cjk(b):
        # Try resolving the non-CJK side through the offline alias table first.
        latin, cjk = (a, b) if not has_cjk(a) else (b, a)
        alias = lookup_artist_alias(latin, simplified=True)
        if not alias:
            for part in _ARTIST_SPLIT_RE.split(latin):
                alias = lookup_artist_alias(part, simplified=True)
                if alias:
                    break
        if not alias:
            # A romanized name that reads as the Chinese one is the same artist;
            # anything else may still be a stage name, so stay undecided.
            return True if name_match_score(latin, cjk) >= 0.9 else None
        a, b = alias, cjk
    na, nb = _artist_norm(a), _artist_norm(b)
    if not na or not nb:
        return None
    if na == nb or _name_within(a, b):
        return True
    parts_a = {p for p in (_artist_norm(x) for x in _ARTIST_SPLIT_RE.split(a)) if p}
    parts_b = {p for p in (_artist_norm(x) for x in _ARTIST_SPLIT_RE.split(b)) if p}
    if parts_a & parts_b:
        return True
    return name_match_score(a, b) >= 0.9
