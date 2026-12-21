"""Turn evaluation CSVs into report.md, summary.json and charts.

Usage:
    .venv/bin/python eval/report.py                                  # the newest CSV in eval/results/
    .venv/bin/python eval/report.py eval/results/A.csv eval/results/B.csv   # several runs together

Writes eval/results/<first csv name>/{report.md, summary.json, charts/} and copies summary.json
to eval/results/summary.json, which the CI gate reads. No model calls: rows are re-scored from
their stored predictions with the current labels in eval/scenarios.yaml.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from copilot.evaluation.report import RESULTS_DIR, build_report  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("results", nargs="*", type=Path, help="result CSVs (default: the newest one)")
    args = p.parse_args()
    paths = args.results or sorted(RESULTS_DIR.glob("*.csv"))[-1:]
    if not paths:
        print("error: no result CSVs in eval/results/. Run eval/run.py first.", file=sys.stderr)
        return 2
    out = build_report(paths)
    print(f"report:  {out / 'report.md'}\nsummary: {out / 'summary.json'} (copied to eval/results/summary.json)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
