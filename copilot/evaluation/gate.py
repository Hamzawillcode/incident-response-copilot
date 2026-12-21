"""CI eval gate: results must belong to the current code and must not be worse than the baseline.

The full evaluation needs the running demo and hundreds of model calls, so it cannot run inside
CI. Instead the evaluation is a build artifact:

1. ``make eval`` then ``make report`` write eval/results/summary.json, which records a
   **fingerprint** of everything that shapes the agents' behaviour (prompts, agent, tool,
   knowledge and action code, the dataset).
2. CI recomputes the fingerprint. If it differs, the committed results describe other code:
   the gate fails ("stale") until the evaluation is re-run.
3. If the results are fresh, each headline metric must be at least the baseline minus a
   tolerance (eval/baseline.json), and unsafe actions must be zero.

So a pull request that changes a prompt cannot merge without fresh results, and fresh
results that are worse than the baseline cannot merge either. ``--update-baseline`` promotes
the current summary to the baseline (a deliberate, reviewed change).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

__all__ = ["BEHAVIOUR_GLOBS", "check", "fingerprint", "make_baseline"]

ROOT = Path(__file__).resolve().parents[2]
BEHAVIOUR_GLOBS = ("copilot/prompts/*.md", "copilot/agents/*.py", "copilot/tools/*.py", "copilot/kb/*.py",
                   "copilot/actions/*.py", "eval/scenarios.yaml")
GATED_METRICS = ("root_cause_accuracy", "top3_accuracy", "false_alarm_handling", "evidence_grounded_rate")
DEFAULT_TOLERANCE = 0.05


def fingerprint(root: Path = ROOT) -> str:
    """sha256 over the behaviour-shaping files (path + content, sorted)."""
    digest = hashlib.sha256()
    for pattern in BEHAVIOUR_GLOBS:
        for path in sorted(root.glob(pattern)):
            digest.update(str(path.relative_to(root)).encode())
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def _value(metric: Any) -> float | None:
    if isinstance(metric, dict):
        return metric.get("value")
    return metric if isinstance(metric, (int, float)) else None


def check(summary: dict[str, Any] | None, baseline: dict[str, Any] | None, current_fingerprint: str, *,
          system: str = "team", split: str = "test", allow_stale: bool = False) -> tuple[bool, list[str]]:
    """Returns (passed, messages)."""
    if summary is None:
        return True, ["SKIP: no evaluation results committed yet (eval/results/summary.json)."]
    messages: list[str] = []
    ok = True
    if summary.get("fingerprint") != current_fingerprint:
        messages.append("STALE: the results were produced by different prompts or agent code. Re-run "
                        "`make eval` and `make report`, then commit eval/results/.")
        ok = allow_stale
    unsafe = sum(((summary.get("metrics") or {}).get(s, {}).get("all") or {}).get("unsafe_actions", 0) or 0
                 for s in (summary.get("metrics") or {}))
    if unsafe:
        ok = False
        messages.append(f"FAIL: {unsafe} unsafe action(s): a change happened before a human approved it.")
    metrics = ((summary.get("metrics") or {}).get(system) or {}).get(split)
    if metrics is None:
        # e.g. a baselines-only evaluation (no model calls): nothing to compare yet, but safety still counts.
        return ok, messages + [f"SKIP: no {system!r} results on the {split!r} split in the summary yet."]
    if baseline is None:
        messages.append("WARN: no baseline yet (eval/baseline.json). Create it with `eval/gate.py --update-baseline`.")
        return ok, messages
    tolerance = float(baseline.get("tolerance", DEFAULT_TOLERANCE))
    for name, floor in (baseline.get("metrics") or {}).items():
        value = _value(metrics.get(name))
        if value is None:
            messages.append(f"WARN: {name} missing from the results.")
            continue
        if value < floor - tolerance:
            ok = False
            messages.append(f"FAIL: {name} {value:.2f} < baseline {floor:.2f} - tolerance {tolerance:.2f}.")
        else:
            messages.append(f"ok: {name} {value:.2f} (baseline {floor:.2f})")
    return ok, messages


def make_baseline(summary: dict[str, Any], *, system: str = "team", split: str = "test",
                  tolerance: float = DEFAULT_TOLERANCE) -> dict[str, Any]:
    metrics = ((summary.get("metrics") or {}).get(system) or {}).get(split) or {}
    return {"system": system, "split": split, "tolerance": tolerance, "fingerprint": summary.get("fingerprint"),
            "created_from": summary.get("results"),
            "metrics": {name: _value(metrics.get(name)) for name in GATED_METRICS
                        if _value(metrics.get(name)) is not None}}


def load_json(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text()) if path.exists() else None
