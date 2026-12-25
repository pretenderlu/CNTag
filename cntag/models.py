"""Data shapes shared across the scanning engine."""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, TypedDict

KNOWN_SOURCES = ("musicbrainz", "itunes", "qq", "kugou", "discogs")
DEFAULT_SOURCES = ("musicbrainz", "itunes")
_LEGACY_SOURCES = frozenset({"netease"})


def normalize_sources(sources) -> tuple[str, ...]:
    if sources is None:
        return DEFAULT_SOURCES
    if isinstance(sources, str):
        raw_sources = [s.strip() for s in sources.split(",")]
    else:
        raw_sources = [str(s).strip() for s in sources]

    normalized: list[str] = []
    saw_legacy = False
    for source in raw_sources:
        key = source.lower()
        if not key:
            continue
        if key in _LEGACY_SOURCES:
            saw_legacy = True
            continue
        if key not in KNOWN_SOURCES:
            raise ValueError(f"unknown source: {source}")
        if key not in normalized:
            normalized.append(key)
    if not normalized:
        if saw_legacy:
            return DEFAULT_SOURCES
        raise ValueError("select at least one search source")
    return tuple(normalized)


@dataclass
class ScanOptions:
    country: str = "tw"
    simplified: bool = True
    sources: tuple[str, ...] = DEFAULT_SOURCES
    use_encyclopedia: bool = True
    skip_chinese: bool = False
    threshold: float = 0.6
    limit: int = 10
    delay: float = 0.3


@lru_cache(maxsize=None)
def _field_names(cls) -> frozenset[str]:
    return frozenset(f.name for f in fields(cls))


class _Record:
    """Mapping-style access (`rec["name"]`, `rec.get("name")`) on top of a
    dataclass, for the many places that pick a field by a computed name
    (`row[f"new_{field}"]`) and for data that arrives as plain dicts. Unlike
    a dict, a field that doesn't exist can be neither read nor set."""
    __slots__ = ()

    def _field(self, key: str) -> str:
        if key not in _field_names(type(self)):
            raise KeyError(key)
        return key

    def __getitem__(self, key: str):
        return getattr(self, self._field(key))

    def __setitem__(self, key: str, value) -> None:
        setattr(self, self._field(key), value)

    def __contains__(self, key) -> bool:
        return key in _field_names(type(self))

    def get(self, key: str, default=None):
        return getattr(self, key) if key in _field_names(type(self)) else default

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data):
        """Build from a dict (a saved session, a test fixture); keys that
        aren't fields are ignored."""
        if isinstance(data, cls):
            return data
        names = _field_names(cls)
        return cls(**{k: v for k, v in data.items() if k in names})


@dataclass(slots=True)
class Track(_Record):
    """A catalog track in the shape every client normalizes to. `name` and
    the artist names are already converted to the user's script setting."""
    source: str = ""                 # catalog key, e.g. "musicbrainz"
    id: str = ""                     # the catalog's track / recording ID
    name: str = ""
    artist_name: str = ""
    album_id: str = ""
    album_name: str = ""
    album_artist_name: str = ""
    genre: str = ""
    duration: float | None = None    # seconds
    no: int | None = None            # track number
    cd: int = 1                      # disc number
    aliases: list[str] = field(default_factory=list)   # translations, romanizations, sibling releases
    isrcs: list[str] = field(default_factory=list)
    storefront: str = ""             # region the entry came from


class Album(TypedDict, total=False):
    """A catalog album as returned next to its tracks by `album_detail`."""
    source: str
    id: str
    name: str
    artist_name: str
    track_count: int
    genre: str
    storefront: str
    artwork_url: str
    release_date: str
    release_group_id: str        # MusicBrainz only
    catalog_name: str            # the catalog's own title when `name` is a translation of it


@dataclass(slots=True)
class Row(_Record):
    """One line of the comparison table: a local file, its current tags
    (`old_*`), the proposed ones (`new_*`, "" = leave alone) and how the
    proposal was made. The tag fields mirror tags.TAG_FIELDS + NUMBER_FIELDS
    and are usually reached by name: `row[f"new_{field}"]`."""
    file: str = ""
    apply: bool = False
    confidence: float = 0.0
    source: str = ""
    external_id: str = ""
    match_method: str = ""
    manual: bool = False             # checked, unchecked or edited by hand: thresholds leave it alone
    old_title: str = ""
    new_title: str = ""
    old_artist: str = ""
    new_artist: str = ""
    old_album: str = ""
    new_album: str = ""
    old_albumartist: str = ""
    new_albumartist: str = ""
    old_genre: str = ""
    new_genre: str = ""
    old_tracknumber: str = ""
    new_tracknumber: str = ""
    old_discnumber: str = ""
    new_discnumber: str = ""


# A local file with what was read from it: the tag fields plus `_duration`,
# `_ids` and the `_stem_*` hints taken from its name (see scanner.load_tagged).
TaggedFile = tuple[Path, dict]


class Resolution(NamedTuple):
    """An album a catalog source resolved for a folder. Sources that reach a
    full tracklist while resolving hand it over in `album`/`tracks`; fetching
    it again by ID would lose what was known at resolve time (the Chinese
    names found for a release whose own title is romanized)."""
    source: str
    album_id: str
    confidence: float
    expected_artist: str
    album: Album | None = None
    tracks: list[Track] | None = None


@dataclass
class Candidate:
    source: str
    album_id: str
    name: str
    artist: str
    track_count: int
    tracks: list[Track] = field(default_factory=list)
    via: str = ""
    score: float = 0.0
    artwork_url: str = ""
    release_date: str = ""
    storefront: str = ""
    catalog_name: str = ""       # the catalog's own title when `name` is a translation of it

    @classmethod
    def from_album(cls, album: Album, tracks: list[Track], via: str, score: float,
                   source: str = "") -> Candidate:
        """A candidate for an album fetched together with its tracklist; the
        tracks are put in disc and track order. `source` defaults to the album's."""
        return cls(
            source=source or album.get("source", ""),
            album_id=str(album.get("id", "")),
            name=album.get("name", ""),
            artist=album.get("artist_name", ""),
            track_count=len(tracks) or (album.get("track_count") or 0),
            tracks=sorted(tracks, key=track_order),
            via=via,
            score=score,
            artwork_url=album.get("artwork_url", ""),
            release_date=album.get("release_date", ""),
            storefront=album.get("storefront", ""),
            catalog_name=album.get("catalog_name", ""),
        )


def track_order(track) -> tuple[int, int]:
    """Sort key for a tracklist: disc, then track number."""
    return (track.get("cd") or 1, track.get("no") or 0)


@dataclass
class AlbumGroup:
    folder: Path                 # album root; parent of CD1/CD2 when merged
    files: list[Path]
    disc_of: dict[Path, int] = field(default_factory=dict)  # disc inferred from subfolder name (merged groups only)
    kind: str = "album"          # "album" | "artist_singles"
    label: str = ""              # optional display tag (e.g. sub-album name when split)
    artist_hint: str = ""        # optional artist override or parent-folder artist hint


@dataclass
class AlbumResult:
    group: AlbumGroup
    status: str                  # "matched" | "needs_confirm" | "unmatched" | "error"
    rows: list[Row] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    chosen: Candidate | None = None
    error: str = ""
    applied: bool = False        # its checked rows were written to the files
    stale: bool = False          # an undo emptied its proposals; rescan to get them back
    incomplete: bool = False     # a catalog couldn't be asked while scanning; worth another try
    signature: str = ""          # fingerprint of the files as scanned (see session.py)
