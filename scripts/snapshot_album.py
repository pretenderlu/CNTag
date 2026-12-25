"""Turn a real album folder into a regression-corpus case (see tests/corpus/README.md).

    python scripts/snapshot_album.py FOLDER [--source musicbrainz --id RELEASE_ID] [-o CASE.json]

Reads tags, durations and embedded identifiers from the audio files in FOLDER,
including disc subfolders (CD1, Disc 2…) the way a scan merges them. With
--source/--id the album's tracklist is fetched from that catalog (network) and
`expect` is pre-filled from the matcher's current assignment; review every
`expect` by hand.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cntag.library import group_albums  # noqa: E402
from cntag.matching import build_rows  # noqa: E402
from cntag.models import KNOWN_SOURCES, AlbumGroup, Candidate, ScanOptions  # noqa: E402
from cntag.resolve import album_detail  # noqa: E402
from cntag.scanner import load_tagged  # noqa: E402
from cntag.tags import NUMBER_FIELDS, TAG_FIELDS  # noqa: E402


def _file_entry(folder: Path, group: AlbumGroup, path: Path, tags: dict) -> dict:
    entry = {"name": path.relative_to(folder).as_posix(),
             "tags": {f: tags[f] for f in TAG_FIELDS + NUMBER_FIELDS if tags.get(f)},
             "duration": tags.get("_duration")}
    if tags.get("_ids"):
        entry["ids"] = tags["_ids"]
    if path in group.disc_of:
        entry["disc_folder"] = group.disc_of[path]
    entry["expect"] = None
    return entry


def _track_entry(track) -> dict:
    entry = {"cd": track.get("cd") or 1, "no": track.get("no"), "name": track.get("name", ""),
             "duration": track.get("duration"), "aliases": track.get("aliases") or []}
    if track.get("isrcs"):
        entry["isrcs"] = track["isrcs"]
    return entry


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--source", choices=KNOWN_SOURCES)
    parser.add_argument("--id", dest="album_id")
    parser.add_argument("--confidence", type=float, default=0.9,
                        help="the album resolution's score, as the scan gave it (default 0.9)")
    parser.add_argument("-o", "--output", type=Path)
    args = parser.parse_args()

    folder = args.folder.resolve()
    group = next((g for g in group_albums(folder) if g.folder == folder), None)
    if group is None:
        parser.error(f"no audio files in {args.folder}")
    tagged = load_tagged(group.files)
    case = {
        "note": "TODO: what this case guards against",
        "base_confidence": args.confidence,
        "album": {"name": "", "artist": "", "source": "", "tracks": []},
        "files": [_file_entry(folder, group, path, tags) for path, tags in tagged],
    }

    if args.source and args.album_id:
        opts = ScanOptions(sources=(args.source,), delay=0)
        album, tracks = album_detail(args.source, args.album_id, opts)
        if not tracks:
            parser.error(f"could not fetch {args.source} album {args.album_id}")
        case["album"] = {
            "name": album.get("name", ""), "artist": album.get("artist_name", ""),
            "source": f"{args.source} {args.album_id}",
            "tracks": [_track_entry(t) for t in tracks],
        }
        by_id = {str(t.get("id")): [t.get("cd") or 1, t.get("no")] for t in tracks}
        candidate = Candidate(source=args.source, album_id=args.album_id, name=album.get("name", ""),
                              artist=album.get("artist_name", ""), track_count=len(tracks), tracks=tracks)
        rows = build_rows(group, tagged, candidate, args.confidence, opts)
        for entry, row in zip(case["files"], rows, strict=True):
            entry["expect"] = by_id.get(str(row.external_id))

    text = json.dumps(case, ensure_ascii=False, indent=1) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"wrote {args.output}; check every \"expect\" by hand")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
