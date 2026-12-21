"""Run the evaluation: inject each fault, ask each system, score, write one CSV row per run.

Usage (demo running, kb-postgres ingested, GOOGLE_API_KEY in .env):
    .venv/bin/python eval/run.py --dry-run                         # plan + budget, nothing injected
    .venv/bin/python eval/run.py                                   # everything (paid key or many days)
    .venv/bin/python eval/run.py --scenarios payment_failure_50,no_fault_test --systems team,baseline_most_errors --repeats 1
    .venv/bin/python eval/run.py --split test --repeats 5          # headline numbers (held-out)
    .venv/bin/python eval/run.py --resume eval/results/20261201T080000Z.csv   # continue after a quota stop

Then: .venv/bin/python eval/report.py  (tables, charts, summary.json) and eval/gate.py.

The run edits the demo's settings file to inject faults and always restores it at the end,
also after Ctrl-C or a quota stop. Proposals of the agent team are recorded and rejected,
never applied. Exit code 3 = stopped by a used-up daily quota (resume later).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from copilot.actions.remediation import settings_path  # noqa: E402
from copilot.evaluation.faults import FaultInjector, FlagServiceOutOfSync, flag_service_check  # noqa: E402
from copilot.evaluation.runner import (EvalPlan, QuotaStop, completed_keys, estimate_budget,  # noqa: E402
                                      resolved_model, run_evaluation)
from copilot.evaluation.scenarios import (  # noqa: E402
    DEFAULT_SCENARIOS, check_against_settings_file, load_config, load_scenarios, select,
)
from copilot.evaluation.systems import BASELINE_SYSTEMS, LLM_SYSTEMS, SYSTEMS  # noqa: E402

RESULTS = ROOT / "eval" / "results"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--scenarios", default="all", help="comma-separated scenario ids (default: all)")
    p.add_argument("--split", default="all", choices=("all", "dev", "test"))
    p.add_argument("--systems", default=",".join(SYSTEMS), help=f"comma-separated, from: {', '.join(SYSTEMS)}")
    p.add_argument("--repeats", type=int, default=5, help="runs per scenario and system (LLM answers vary)")
    p.add_argument("--model", default=None, help="override $COPILOT_MODEL for every LLM system")
    p.add_argument("--cooldown-minutes", type=float, default=None, help="override the dataset's cool-down")
    p.add_argument("--resume", type=Path, default=None, help="append to this CSV and skip rows already in it")
    p.add_argument("--dry-run", action="store_true", help="print the plan and the budget, inject nothing")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.add_argument("--debug", action="store_true", help="show ADK's error tracebacks")
    args = p.parse_args()
    if not args.debug:
        logging.getLogger("google_adk").setLevel(logging.CRITICAL)
    load_dotenv(ROOT / ".env")

    settings, scenarios = load_scenarios(DEFAULT_SCENARIOS)
    if args.cooldown_minutes is not None:
        settings = type(settings)(alert=settings.alert, cooldown_minutes=args.cooldown_minutes, seed=settings.seed)
    chosen = select(scenarios, args.scenarios, args.split)
    systems = [s.strip() for s in args.systems.split(",") if s.strip()]
    unknown = sorted(set(systems) - set(SYSTEMS))
    if unknown or not chosen or not systems:
        print(f"error: unknown systems {unknown}" if unknown else "error: nothing selected", file=sys.stderr)
        return 2
    out = args.resume or RESULTS / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.csv"
    plan = EvalPlan(scenarios=chosen, systems=systems, repeats=args.repeats, out_csv=out, model=args.model)

    problems = check_against_settings_file(chosen, settings_path()) if settings_path().exists() else \
        [f"settings file not found: {settings_path()}"]
    budget = estimate_budget(plan, settings, load_config(), completed_keys(out))
    print(f"scenarios ({len(chosen)}): {', '.join(s.id for s in chosen)}")
    model = resolved_model(args.model) if set(systems) & set(LLM_SYSTEMS) else "none (baselines only)"
    print(f"systems: {', '.join(systems)}   repeats: {args.repeats}   model: {model}")
    print(f"results: {out}")
    print(f"to do: {budget['runs']} runs, about {budget['llm_calls']} model calls, about "
          f"{budget['wait_minutes']} minutes of cool-down and soak ({budget['note']})")
    if os.environ.get("COPILOT_LLM_RPM", "0") in ("", "0") and any(s in LLM_SYSTEMS for s in systems):
        print("note: COPILOT_LLM_RPM is not set; on the Gemini free tier set it to 5.")
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 2
    if args.dry_run:
        return 0
    if any(s in LLM_SYSTEMS for s in systems) and not (os.environ.get("GOOGLE_API_KEY")
                                                       or os.environ.get("GOOGLE_GENAI_USE_VERTEXAI")):
        print("error: GOOGLE_API_KEY is not set (.env). Baselines only: --systems "
              + ",".join(BASELINE_SYSTEMS), file=sys.stderr)
        return 2
    if not args.yes and input("Start? This edits the demo's fault settings (restored at the end). [y/N] ")\
            .strip().lower() not in ("y", "yes"):
        return 1

    injector = FaultInjector(confirm=flag_service_check())
    try:
        asyncio.run(run_evaluation(plan, settings, injector, on_event=lambda line: print(line, flush=True)))
    except QuotaStop as stop:
        print(f"\nstopped: {stop}", file=sys.stderr)
        return 3
    except FlagServiceOutOfSync as stop:
        print(f"\nstopped: {stop}\nResume with --resume {out}", file=sys.stderr)
        return 4
    except KeyboardInterrupt:
        print(f"\ninterrupted; settings file restored. Resume with --resume {out}", file=sys.stderr)
        return 130
    print(f"\ndone: {out}\nnext: .venv/bin/python eval/report.py {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
