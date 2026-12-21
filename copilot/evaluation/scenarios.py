"""The evaluation dataset: scenarios (an injected fault, or none) and their labels.

The labels are ground truth by construction: the harness itself switches the fault on, so the
root cause is known. See eval/scenarios.yaml for the format and the reasons behind each label.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from copilot.actions.remediation import DEMO_SERVICES, settings_for_service
from copilot.kb.documents import FAILURE_TYPES
from copilot.tools import filters

__all__ = ["DEFAULT_CONFIG", "DEFAULT_SCENARIOS", "EvalSettings", "KNOWN_SERVICES", "SPLITS", "Scenario",
           "ScenarioError", "check_against_settings_file", "load_config", "load_scenarios", "select"]

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCENARIOS = ROOT / "eval" / "scenarios.yaml"
DEFAULT_CONFIG = ROOT / "eval" / "config.yaml"
SPLITS = ("dev", "test")
KNOWN_SERVICES = frozenset(DEMO_SERVICES | {"astronomy-db", "none"})


class ScenarioError(ValueError):
    """The dataset file is malformed. The message names the scenario."""


@dataclass(frozen=True)
class Scenario:
    id: str
    description: str
    split: str
    flag: str | None
    variant: str | None
    targeting: dict[str, Any] | None
    soak_minutes: float
    expected_incident: bool
    expected_root_causes: tuple[str, ...]
    expected_failure_types: tuple[str, ...]

    @property
    def is_fault(self) -> bool:
        return self.flag is not None


@dataclass(frozen=True)
class EvalSettings:
    alert: str
    cooldown_minutes: float
    seed: int


def load_scenarios(path: str | Path = DEFAULT_SCENARIOS) -> tuple[EvalSettings, list[Scenario]]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    raw_settings = data.get("settings") or {}
    alert = " ".join(str(raw_settings.get("alert", "")).split())
    if not alert:
        raise ScenarioError("settings.alert is required.")
    if filters.mentions_flags(alert):
        raise ScenarioError("settings.alert must not mention the fault-injection mechanism.")
    settings = EvalSettings(alert=alert, cooldown_minutes=float(raw_settings.get("cooldown_minutes", 15)),
                            seed=int(raw_settings.get("seed", 42)))
    scenarios = [_scenario(item) for item in data.get("scenarios") or []]
    if not scenarios:
        raise ScenarioError("no scenarios defined.")
    ids = [s.id for s in scenarios]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ScenarioError(f"duplicate scenario ids: {duplicates}")
    return settings, scenarios


def _scenario(item: dict[str, Any]) -> Scenario:
    sid = str(item.get("id", "")).strip()
    if not sid:
        raise ScenarioError("every scenario needs an id.")

    def fail(message: str):
        raise ScenarioError(f"{sid}: {message}")

    split = item.get("split")
    if split not in SPLITS:
        fail(f"split must be one of {SPLITS}.")
    flag = item.get("flag")
    if flag is not None and flag not in filters.FLAG_KEYS:
        fail(f"unknown flag {flag!r}.")
    variant = item.get("variant")
    if flag is not None and not isinstance(variant, str):
        fail("a fault needs a variant (quote it in YAML: on/off are booleans otherwise).")
    targeting = item.get("targeting")
    if targeting is not None and not isinstance(targeting, dict):
        fail("targeting must be a mapping.")
    expected_incident = item.get("expected_incident")
    if expected_incident is not (flag is not None):
        fail("expected_incident must be true for a fault and false for no fault.")
    roots = tuple(str(r).strip().lower() for r in item.get("expected_root_causes") or [])
    types = tuple(str(t).strip() for t in item.get("expected_failure_types") or [])
    if not roots or not set(roots) <= KNOWN_SERVICES:
        fail(f"expected_root_causes must be a non-empty subset of the known services: {roots}")
    if not types or not set(types) <= FAILURE_TYPES:
        fail(f"expected_failure_types must be failure types: {types}")
    if flag is None and (roots != ("none",) or types != ("none",)):
        fail("a no-fault scenario expects root cause 'none' and failure type 'none'.")
    if flag is not None:
        if "none" in roots or "none" in types:
            fail("a fault cannot expect 'none'.")
        if not any(flag in settings_for_service(r) for r in roots):
            fail("no expected root cause's rollback would switch this fault off; the labels and the "
                 "remediation mapping disagree.")
    soak = float(item.get("soak_minutes", 5))
    if soak <= 0:
        fail("soak_minutes must be positive.")
    return Scenario(id=sid, description=str(item.get("description", "")), split=split, flag=flag,
                    variant=variant, targeting=targeting, soak_minutes=soak, expected_incident=expected_incident,
                    expected_root_causes=roots, expected_failure_types=types)


def check_against_settings_file(scenarios: list[Scenario], settings_file: str | Path) -> list[str]:
    """Problems that only the real demo can reveal: a flag or variant that does not exist there."""
    flags = json.loads(Path(settings_file).read_text(encoding="utf-8")).get("flags", {})
    problems = []
    for s in scenarios:
        if s.flag is None:
            continue
        if s.flag not in flags:
            problems.append(f"{s.id}: flag {s.flag} not in the settings file")
        elif s.variant not in (flags[s.flag].get("variants") or {}):
            problems.append(f"{s.id}: variant {s.variant!r} not defined for {s.flag}")
    return problems


def select(scenarios: list[Scenario], ids: str | None = None, split: str = "all") -> list[Scenario]:
    """Filter by comma-separated ids ("all" or None = every scenario) and by split (dev, test, all)."""
    chosen = scenarios
    if ids and ids != "all":
        wanted = [i.strip() for i in ids.split(",") if i.strip()]
        unknown = sorted(set(wanted) - {s.id for s in scenarios})
        if unknown:
            raise ScenarioError(f"unknown scenario ids: {unknown}")
        chosen = [s for s in scenarios if s.id in wanted]
    if split != "all":
        if split not in SPLITS:
            raise ScenarioError(f"split must be dev, test or all, not {split!r}")
        chosen = [s for s in chosen if s.split == split]
    return chosen


def load_config(path: str | Path = DEFAULT_CONFIG) -> dict[str, Any]:
    path = Path(path)
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}
