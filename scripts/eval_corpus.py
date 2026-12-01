"""Score the matcher against the regression corpus in tests/corpus.

    python scripts/eval_corpus.py            # summary table
    python scripts/eval_corpus.py -v         # also list every wrong / missed row

Run it before and after changing a scoring rule or threshold: precision is the
share of auto-checked rows that are right (wrong writes), recall the share of
matchable files that were auto-checked (manual work left).
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.environ.setdefault("CNTAG_CONFIG_DIR", tempfile.mkdtemp(prefix="cntag-corpus-"))

from corpus_runner import load_cases, run_case  # noqa: E402


def main(argv: list[str]) -> int:
    verbose = "-v" in argv
    results = [run_case(case) for case in load_cases()]
    width = max(len(r.name) for r in results)
    print(f"{'case':<{width}}  right  wrong  missed  held  precision  recall")
    for r in results:
        print(f"{r.name:<{width}}  {r.auto_correct:>5}  {r.auto_wrong:>5}  {r.missed:>6}  {r.held:>4}"
              f"  {r.precision:>9.2f}  {r.recall:>6.2f}")
        if verbose:
            for line in r.wrong:
                print(f"    WRONG   {line}")
            for line in r.unchecked:
                print(f"    missed  {line}")
    right = sum(r.auto_correct for r in results)
    wrong = sum(r.auto_wrong for r in results)
    missed = sum(r.missed for r in results)
    held = sum(r.held for r in results)
    precision = right / (right + wrong) if right + wrong else 1.0
    recall = right / (right + missed) if right + missed else 1.0
    print(f"{'TOTAL':<{width}}  {right:>5}  {wrong:>5}  {missed:>6}  {held:>4}  {precision:>9.2f}  {recall:>6.2f}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
