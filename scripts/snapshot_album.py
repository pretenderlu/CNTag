"""Turn a real album folder into a regression-corpus case (see tests/corpus/README.md).

    python scripts/snapshot_album.py FOLDER [--source musicbrainz --id RELEASE_ID] [-o CASE.json]

Reads tags and durations from the audio files in FOLDER. With --source/--id the
album's tracklist is fetched from that catalog (network) and `expect` is
pre-filled from the matcher's current assignment; review every `expect` by hand.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cntag.matching import build_rows  # noqa: E402
from cntag.models import KNOWN_SOURCES, AlbumGroup, Candidate, ScanOptions  # noqa: E402
from cntag.resolve import album_detail  # noqa: E402
from cntag.scanner import load_tagged  # noqa: E402
from cntag.tags import MUSIC_EXTS, NUMBER_FIELDS, TAG_FIELDS  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--source", choices=KNOWN_SOURCES)
    parser.add_argument("--id", dest="album_id")
    parser.add_argument("-o", "--output", type=Path)
    args = parser.parse_args()

    files = sorted(p for p in args.folder.iterdir() if p.suffix.lower() in MUSIC_EXTS)
    if not files:
        parser.error(f"no audio files in {args.folder}")
    tagged = load_tagged(files)
    case = {
        "note": "TODO: what this case guards against",
        "album": {"name": "", "artist": "", "source": "", "tracks": []},
        "files": [
            {"name": path.name,
             "tags": {f: tags[f] for f in TAG_FIELDS + NUMBER_FIELDS if tags.get(f)},
             "duration": tags.get("_duration"),
             "expect": None}
            for path, tags in tagged
        ],
    }

    if args.source and args.album_id:
        opts = ScanOptions(sources=(args.source,), delay=0)
        album, tracks = album_detail(args.source, args.album_id, opts)
        if not tracks:
            parser.error(f"could not fetch {args.source} album {args.album_id}")
        case["album"] = {
            "name": album.get("name", ""), "artist": album.get("artist_name", ""),
            "source": f"{args.source} {args.album_id}",
            "tracks": [{"cd": t.get("cd") or 1, "no": t.get("no"), "name": t.get("name", ""),
                        "duration": t.get("duration"), "aliases": t.get("aliases") or []}
                       for t in tracks],
        }
        by_id = {str(t.get("id")): [t.get("cd") or 1, t.get("no")] for t in tracks}
        candidate = Candidate(source=args.source, album_id=args.album_id, name=album.get("name", ""),
                              artist=album.get("artist_name", ""), track_count=len(tracks), tracks=tracks)
        rows = build_rows(AlbumGroup(folder=args.folder, files=files), tagged, candidate, 0.95, opts)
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
