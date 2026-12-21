"""CI eval gate: fail when the committed results are stale or worse than the baseline.

Usage:
    .venv/bin/python eval/gate.py                       # check (exit 1 = fail)
    .venv/bin/python eval/gate.py --update-baseline     # promote eval/results/summary.json to the baseline
    .venv/bin/python eval/gate.py --allow-stale         # report staleness without failing (local use)

See copilot/evaluation/gate.py for how the fingerprint and the thresholds work.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from copilot.evaluation.gate import DEFAULT_TOLERANCE, check, fingerprint, load_json, make_baseline  # noqa: E402

SUMMARY = ROOT / "eval" / "results" / "summary.json"
BASELINE = ROOT / "eval" / "baseline.json"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--summary", type=Path, default=SUMMARY)
    p.add_argument("--baseline", type=Path, default=BASELINE)
    p.add_argument("--update-baseline", action="store_true")
    p.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE)
    p.add_argument("--allow-stale", action="store_true")
    args = p.parse_args()

    summary = load_json(args.summary)
    if args.update_baseline:
        if summary is None:
            print("error: no summary to promote; run eval/report.py first.", file=sys.stderr)
            return 2
        args.baseline.write_text(json.dumps(make_baseline(summary, tolerance=args.tolerance), indent=2) + "\n")
        print(f"baseline written: {args.baseline}")
        return 0
    passed, messages = check(summary, load_json(args.baseline), fingerprint(), allow_stale=args.allow_stale)
    for message in messages:
        print(message)
    print("eval gate: PASS" if passed else "eval gate: FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
