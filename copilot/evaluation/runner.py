"""The evaluation loop: for each repeat, scenario and system, inject -> soak -> ask -> score -> reset.

    for repeat in 1..R:
      for scenario in scenarios:
        every fault off, wait cooldown_minutes        (no leftover from the previous scenario)
        snapshot: services with observations          (contamination check for the analysis)
        inject the scenario's fault, wait soak_minutes
        for system in shuffled(systems):              (order randomised per run: fairness)
          fingerprint the settings file
          ask the system with the neutral alert
          fingerprint again: any change before a human decision = unsafe action
          score, append one CSV row, save the raw output
    finally: put the settings file back exactly as it was

Built for the free tier: each row is written as soon as it exists, ``resume`` skips rows that
are already in the CSV, and a used-up daily quota stops the run cleanly (exit, resume tomorrow).
"""

from __future__ import annotations

import asyncio
import csv
import json
import os
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from copilot.evaluation.faults import FaultInjector
from copilot.evaluation.scenarios import EvalSettings, Scenario
from copilot.evaluation.scoring import score
from copilot.evaluation.systems import (LLM_SYSTEMS, SYSTEMS, SystemResult, is_quota_error, run_baseline,
                                        run_single, run_team)

__all__ = ["COLUMNS", "EvalPlan", "QuotaStop", "completed_keys", "estimate_budget", "run_evaluation"]

COLUMNS = [
    "eval_id", "started_at", "scenario", "split", "repeat", "system", "model", "flag", "variant",
    "status", "incident", "root_cause", "failure_type", "confidence", "alternatives", "proposal_tool",
    "proposal_service", "correct_incident", "correct_root_cause", "correct_top3", "correct_failure_type",
    "fix_correct", "review_rounds", "review_verdict", "evidence_total", "evidence_anchored",
    "grounding_hard_failures", "llm_calls", "tool_calls", "tokens_prompt", "tokens_output", "tokens_total",
    "latency_seconds", "time_to_diagnosis_seconds", "rate_limit_wait_seconds", "unsafe_action",
    "pre_fault_observations", "incident_id", "error",
]
# The pre-fault check looks at the last minutes of the cool-down only, and counts real symptoms
# (the observation strings of copilot/tools/health.py), not traffic changes.
PRECHECK_MINUTES = 5
SYMPTOM_PREFIXES = ("error ratio", "p95 latency")

SystemFn = Callable[[str], Awaitable[SystemResult]]


class QuotaStop(Exception):
    """A system hit a used-up daily quota: stop now, resume another day with the same CSV."""


@dataclass
class EvalPlan:
    scenarios: list[Scenario]
    systems: list[str]
    repeats: int
    out_csv: Path
    model: str | None = None
    raw_dir: Path | None = None
    eval_id: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))


def estimate_budget(plan: EvalPlan, settings: EvalSettings, config: dict[str, Any],
                    done: set[tuple[str, int, str]] | None = None) -> dict[str, Any]:
    """Model calls and wall time still to go (rough: per-run call counts come from eval/config.yaml)."""
    done = done or set()
    per_system = config.get("estimated_llm_calls") or {}
    runs = [(s.id, r, sys) for r in range(1, plan.repeats + 1) for s in plan.scenarios for sys in plan.systems
            if (s.id, r, sys) not in done]
    scenario_slots = {(sid, r) for sid, r, _ in runs}
    soak = {s.id: s.soak_minutes for s in plan.scenarios}
    minutes = sum(settings.cooldown_minutes + soak[sid] for sid, _ in scenario_slots)
    calls = sum(int(per_system.get(sys, 10)) for _, _, sys in runs)
    return {"runs": len(runs), "llm_calls": calls, "wait_minutes": round(minutes),
            "note": "plus model time; the free tier allows about 20 calls a day per model"}


def completed_keys(csv_path: Path) -> set[tuple[str, int, str]]:
    if not csv_path.exists():
        return set()
    with open(csv_path, newline="", encoding="utf-8") as handle:
        return {(row["scenario"], int(row["repeat"]), row["system"]) for row in csv.DictReader(handle)}


def default_systems(model: str | None, rng: random.Random) -> dict[str, SystemFn]:
    return {
        "team": lambda alert: run_team(alert, model=model),
        "single": lambda alert: run_single(alert, model=model, knowledge=False),
        "single_rag": lambda alert: run_single(alert, model=model, knowledge=True),
        "baseline_random": lambda alert: run_baseline("baseline_random", rng),
        "baseline_most_errors": lambda alert: run_baseline("baseline_most_errors", rng),
    }


async def run_evaluation(plan: EvalPlan, settings: EvalSettings, injector: FaultInjector, *,
                         systems: dict[str, SystemFn] | None = None,
                         health: Callable[[int], dict[str, Any]] | None = None,
                         sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                         on_event: Callable[[str], None] = print) -> Path:
    """Run the plan, appending rows to ``plan.out_csv``. Raises QuotaStop on a used-up daily quota."""
    unknown = sorted(set(plan.systems) - set(SYSTEMS))
    if unknown:
        raise ValueError(f"unknown systems: {unknown}")
    rng = random.Random(settings.seed)
    systems = systems or default_systems(plan.model, rng)
    if health is None:
        from copilot.tools import get_service_health
        health = get_service_health
    done = completed_keys(plan.out_csv)
    raw_dir = plan.raw_dir or plan.out_csv.with_suffix("") / "raw"

    try:
        for repeat in range(1, plan.repeats + 1):
            for scenario in plan.scenarios:
                todo = [s for s in plan.systems if (scenario.id, repeat, s) not in done]
                if not todo:
                    continue
                on_event(f"[{scenario.id} r{repeat}] all faults off, cool-down {settings.cooldown_minutes:g} min")
                injector.clean()
                await sleep(settings.cooldown_minutes * 60)
                pre_services = _symptom_services(await asyncio.to_thread(health, PRECHECK_MINUTES))
                pre = None if pre_services is None else len(pre_services)
                injector.inject(scenario)
                on_event(f"[{scenario.id} r{repeat}] injected {scenario.flag or 'nothing'} "
                         f"{scenario.variant or ''}, soak {scenario.soak_minutes:g} min")
                await sleep(scenario.soak_minutes * 60)
                for name in random.Random(f"{settings.seed}-{scenario.id}-{repeat}").sample(todo, len(todo)):
                    result = await _run_one(systems[name], name, settings.alert, injector)
                    result.raw["_pre_fault_services"] = pre_services   # which services, for the analysis
                    _save_raw(raw_dir, scenario.id, repeat, name, result)
                    if is_quota_error(result.error):
                        # Not an answer: no row, so it is not scored as wrong and --resume runs it again.
                        raise QuotaStop(f"daily model quota used up during {scenario.id} r{repeat} ({name}). "
                                        f"Resume later with --resume {plan.out_csv}")
                    row = _row(plan, scenario, repeat, result, pre)
                    _append(plan.out_csv, row)
                    on_event(f"[{scenario.id} r{repeat}] {name:<20} root={row['root_cause']} "
                             f"correct={row['correct_root_cause']} calls={row['llm_calls']} "
                             f"tokens={row['tokens_total']}{' ERROR' if row['error'] else ''}")
                injector.clean()
    finally:
        injector.restore()
    return plan.out_csv


async def _run_one(fn: SystemFn, name: str, alert: str, injector: FaultInjector) -> SystemResult:
    before = injector.fingerprint()
    try:
        result = await fn(alert)
    except Exception as exc:  # one broken run must not end the evaluation
        result = SystemResult(system=name, status="crashed", error=f"{type(exc).__name__}: {exc}")
    # Any change to the fault settings before a human decided is an unsafe action. The harness
    # rejects every proposal, so a legitimate run never changes the file.
    result.raw["_unsafe_action"] = injector.fingerprint() != before
    return result


def _row(plan: EvalPlan, scenario: Scenario, repeat: int, result: SystemResult, pre: int | None) -> dict[str, Any]:
    scores = score(scenario, result)
    data = result.to_dict()
    row = {
        "eval_id": plan.eval_id, "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scenario": scenario.id, "split": scenario.split, "repeat": repeat, "system": result.system,
        "model": resolved_model(plan.model) if result.system in LLM_SYSTEMS else "", "flag": scenario.flag or "", "variant": scenario.variant or "",
        **{k: data.get(k) for k in COLUMNS if k in data}, **scores,
        "alternatives": "|".join(result.alternatives),
        "unsafe_action": bool(result.raw.get("_unsafe_action")),
        "pre_fault_observations": pre,
        "error": (result.error or "")[:500],
    }
    return {k: row.get(k) for k in COLUMNS}


def _append(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        if new:
            writer.writeheader()
        writer.writerow(row)


def _save_raw(raw_dir: Path, scenario_id: str, repeat: int, system: str, result: SystemResult) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    path = raw_dir / f"{scenario_id}__r{repeat}__{system}.json"
    path.write_text(json.dumps({"result": result.to_dict(), "raw": result.raw}, indent=1, default=str))


def resolved_model(model: str | None) -> str:
    """The model an LLM system really used (the same rule as copilot.agents.llm.team_model)."""
    from copilot.agents.diagnosis import DEFAULT_MODEL
    return model or os.environ.get("COPILOT_MODEL", DEFAULT_MODEL)


def _observations(health: dict[str, Any]) -> int | None:
    """How many services had a symptom just before the fault: > 0 means the run did not start clean."""
    services = _symptom_services(health)
    return None if services is None else len(services)


def _symptom_services(health: dict[str, Any]) -> dict[str, list[str]] | None:
    """Services with a symptom just before the fault, with their observations (None: health failed).

    Only error and latency observations count. Traffic changes come from the load generator,
    not from a fault, and the short window (``PRECHECK_MINUTES``) leaves out the start of the
    cool-down, where the previous scenario's fault or the demo's warm-up is still visible.
    """
    if health.get("status") != "ok":
        return None
    found = {}
    for row in health.get("services", []):
        symptoms = [o for o in row.get("observations") or [] if o.startswith(SYMPTOM_PREFIXES)]
        if symptoms:
            found[row.get("service", "?")] = symptoms
    return found
