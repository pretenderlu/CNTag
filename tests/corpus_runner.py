"""Replay the regression corpus through the matcher and score what it auto-checks.

A case is a JSON file in tests/corpus (format in tests/corpus/README.md). Each
local file says which track it really is, or null when nothing in the album /
hit list is right. A row counts as

  auto_correct  checked, and it is the expected track
  auto_wrong    checked, but the wrong track or a file that has no match
  missed        has a match, but was left unchecked
  held          has no match and was left unchecked

precision = auto_correct / (auto_correct + auto_wrong) measures wrong writes;
recall = auto_correct / (auto_correct + missed) measures manual work left.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from cntag.matching import build_rows, find_top_song
from cntag.models import AlbumGroup, Candidate, ScanOptions
from cntag.scanner import add_filename_hints, album_match_is_weak

CORPUS_DIR = Path(__file__).parent / "corpus"


@dataclass
class CaseResult:
    name: str
    auto_correct: int = 0
    auto_wrong: int = 0
    missed: int = 0
    held: int = 0
    wrong: list[str] = field(default_factory=list)       # descriptions of auto_wrong rows
    unchecked: list[str] = field(default_factory=list)   # descriptions of missed rows

    @property
    def precision(self) -> float:
        total = self.auto_correct + self.auto_wrong
        return self.auto_correct / total if total else 1.0

    @property
    def recall(self) -> float:
        total = self.auto_correct + self.missed
        return self.auto_correct / total if total else 1.0

    def tally(self, label: str, checked: bool, got, expect) -> None:
        if checked and expect is not None and got == expect:
            self.auto_correct += 1
        elif checked:
            self.auto_wrong += 1
            self.wrong.append(f"{label}: got {got}, expected {expect}")
        elif expect is not None:
            self.missed += 1
            self.unchecked.append(f"{label}: expected {expect}, got {got}")
        else:
            self.held += 1


def load_cases(folder: Path = CORPUS_DIR) -> list[dict]:
    cases = []
    for path in sorted(Path(folder).glob("*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        case.setdefault("name", path.stem)
        cases.append(case)
    return cases


def _options(case: dict) -> ScanOptions:
    return ScanOptions(threshold=case.get("threshold", 0.6), delay=0)


def _run_album(case: dict) -> CaseResult:
    result = CaseResult(case["name"])
    folder = Path(case.get("folder", "album"))
    tracks = []
    for t in case["album"]["tracks"]:
        cd, no = t.get("cd", 1), t["no"]
        tracks.append({"source": "corpus", "id": f"{cd}-{no}", "cd": cd, "aliases": [],
                       "artist_name": case["album"].get("artist", ""), **t})
    tagged, disc_of, expect = [], {}, {}
    for f in case["files"]:
        path = folder / f["name"]
        tags = dict(f.get("tags") or {})
        if f.get("duration") is not None:
            tags["_duration"] = f["duration"]
        if f.get("ids"):
            tags["_ids"] = f["ids"]
        if f.get("disc_folder"):
            disc_of[path] = f["disc_folder"]
        tagged.append((path, tags))
        expect[str(path)] = f"{f['expect'][0]}-{f['expect'][1]}" if f.get("expect") else None
    add_filename_hints(tagged)

    group = AlbumGroup(folder=folder, files=[p for p, _ in tagged], disc_of=disc_of)
    candidate = Candidate(source="corpus", album_id="corpus", name=case["album"]["name"],
                          artist=case["album"].get("artist", ""), track_count=len(tracks), tracks=tracks)
    opts = _options(case)
    confidence = case.get("base_confidence", 0.9)
    rows = build_rows(group, tagged, candidate, confidence, opts)
    weak = album_match_is_weak(rows, tagged, tracks, confidence, opts)
    for row in rows:
        result.tally(Path(row.file).name, bool(row.apply) and not weak,
                     row.external_id or None, expect[row.file])
    return result


def _run_songs(case: dict) -> CaseResult:
    result = CaseResult(case["name"])
    opts = _options(case)
    for f in case["files"]:
        hits = [{"source": "corpus", "id": str(i), **hit} for i, hit in enumerate(f["hits"])]
        tags = f.get("tags") or {}
        best, score = find_top_song(
            hits,
            expected_title=tags.get("title", ""),
            expected_artist=tags.get("albumartist") or tags.get("artist", ""),
            expected_duration=f.get("duration"),
        )
        expect = str(f["expect"]) if f.get("expect") is not None else None
        result.tally(f["name"], bool(best) and score >= opts.threshold,
                     best["id"] if best else None, expect)
    return result


def run_case(case: dict) -> CaseResult:
    return _run_songs(case) if case.get("kind") == "songs" else _run_album(case)
