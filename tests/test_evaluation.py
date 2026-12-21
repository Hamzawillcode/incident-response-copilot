"""Unit tests for the evaluation harness (no Gemini, no demo, no database, no waiting).

The runner is driven with fake systems that look at which fault is injected and answer
right or wrong on purpose, a temporary settings file, a fake health tool and a no-op sleep.
"""

from __future__ import annotations

import asyncio
import csv
import importlib.util
import json
import os
import random
import re
from pathlib import Path

import pytest

from copilot.actions.remediation import DEMO_SERVICES
from copilot.evaluation import gate, scoring
from copilot.evaluation.faults import FaultInjector, FlagServiceOutOfSync, make_flag_check
from copilot.evaluation.report import aggregate, build_report, load_rows, wilson
from copilot.evaluation.runner import (PRECHECK_MINUTES, EvalPlan, QuotaStop, _observations, completed_keys,
                                      estimate_budget, run_evaluation)
from copilot.evaluation.scenarios import (
    DEFAULT_SCENARIOS, EvalSettings, Scenario, ScenarioError, check_against_settings_file, load_scenarios, select,
)
from copilot.evaluation.systems import SystemResult, run_baseline_most_errors, run_baseline_random
from copilot.tools import filters

ROOT = Path(__file__).resolve().parent.parent
REAL_SETTINGS = ROOT / "opentelemetry-demo" / "src" / "flagd" / "demo.flagd.json"

SETTINGS = {"flags": {
    "paymentUnreachable": {"state": "ENABLED", "defaultVariant": "off", "variants": {"on": True, "off": False}},
    "paymentFailure": {"state": "ENABLED", "defaultVariant": "50%",
                       "variants": {"off": 0, "25%": 0.25, "50%": 0.5}},
    "productCatalogFailure": {"state": "ENABLED", "defaultVariant": "off", "variants": {"on": True, "off": False},
                              "targeting": {"if": [{"==": [{"var": "product_id"}, "OLJCESPC7Z"]}, "off", "off"]}},
    "emitRawPii": {"state": "ENABLED", "defaultVariant": "on", "variants": {"on": True, "off": False}},
}}


@pytest.fixture
def settings_file(tmp_path) -> Path:
    path = tmp_path / "demo.flagd.json"
    path.write_text(json.dumps(SETTINGS, indent=2))
    return path


def flags(path: Path) -> dict:
    return json.loads(path.read_text())["flags"]


def real(ids: str) -> list[Scenario]:
    return select(load_scenarios(DEFAULT_SCENARIOS)[1], ids)


# --------------------------------------------------------------------------- #
# The dataset
# --------------------------------------------------------------------------- #
def test_the_dataset_loads_and_is_balanced():
    settings, scenarios = load_scenarios(DEFAULT_SCENARIOS)
    assert len(scenarios) == 17
    assert sum(not s.is_fault for s in scenarios) == 2                   # false-alarm checks
    assert {s.split for s in scenarios} == {"dev", "test"}
    assert sum(s.split == "test" for s in scenarios) >= 12               # most scenarios are held out
    assert all(s.flag in filters.FLAG_KEYS for s in scenarios if s.is_fault)
    assert len({s.flag for s in scenarios if s.is_fault}) == 14           # one fault type per flag (+ payment twice)


def test_the_alert_gives_nothing_away():
    alert = load_scenarios(DEFAULT_SCENARIOS)[0].alert.lower()
    for service in DEMO_SERVICES:
        assert not re.search(rf"\b{re.escape(service)}\b", alert), service
    assert not filters.mentions_flags(alert)


@pytest.mark.skipif(not REAL_SETTINGS.exists(), reason="demo checkout not present")
def test_every_flag_and_variant_exists_in_the_demo():
    assert check_against_settings_file(load_scenarios(DEFAULT_SCENARIOS)[1], REAL_SETTINGS) == []


@pytest.mark.parametrize("change, problem", [
    (lambda s: s.update(flag="noSuchFlag"), "unknown flag"),
    (lambda s: s.update(variant=True), "needs a variant"),
    (lambda s: s.update(expected_incident=False), "expected_incident"),
    (lambda s: s.update(expected_root_causes=["payments-gateway"]), "known services"),
    (lambda s: s.update(expected_failure_types=["cosmic"]), "failure types"),
    (lambda s: s.update(expected_root_causes=["checkout-x"]), "known services"),
    (lambda s: s.update(expected_root_causes=["cart"]), "remediation mapping disagree"),
    (lambda s: s.update(split="train"), "split"),
])
def test_malformed_scenarios_are_rejected(tmp_path, change, problem):
    scenario = {"id": "x", "split": "test", "flag": "paymentFailure", "variant": "50%", "soak_minutes": 4,
                "expected_incident": True, "expected_root_causes": ["payment"], "expected_failure_types": ["errors"]}
    change(scenario)
    path = tmp_path / "s.yaml"
    path.write_text(json.dumps({"settings": {"alert": "ALERT: degraded"}, "scenarios": [scenario]}))
    with pytest.raises(ScenarioError, match=problem):
        load_scenarios(path)


def test_no_fault_scenarios_must_expect_none_and_ids_must_be_unique(tmp_path):
    calm = {"id": "calm", "split": "dev", "flag": None, "expected_incident": False,
            "expected_root_causes": ["payment"], "expected_failure_types": ["none"]}
    path = tmp_path / "s.yaml"
    path.write_text(json.dumps({"settings": {"alert": "A"}, "scenarios": [calm]}))
    with pytest.raises(ScenarioError, match="no-fault"):
        load_scenarios(path)
    calm["expected_root_causes"] = ["none"]
    path.write_text(json.dumps({"settings": {"alert": "A"}, "scenarios": [calm, calm]}))
    with pytest.raises(ScenarioError, match="duplicate"):
        load_scenarios(path)


def test_select_by_ids_and_split():
    scenarios = load_scenarios(DEFAULT_SCENARIOS)[1]
    assert [s.id for s in select(scenarios, "ad_failure,no_fault_test")] == ["ad_failure", "no_fault_test"]
    assert all(s.split == "dev" for s in select(scenarios, "all", "dev"))
    with pytest.raises(ScenarioError):
        select(scenarios, "nope")


# --------------------------------------------------------------------------- #
# Fault injection
# --------------------------------------------------------------------------- #
def test_inject_switches_exactly_one_fault_on(settings_file):
    injector = FaultInjector(settings_file)
    injector.inject(real("payment_unreachable")[0])
    assert injector.active_faults() == ["paymentUnreachable"]          # the 50 % payment fault was cleaned
    assert flags(settings_file)["emitRawPii"]["defaultVariant"] == "on"  # not a fault: left alone


def test_targeting_scenarios_set_the_rule(settings_file):
    injector = FaultInjector(settings_file)
    injector.inject(real("product_catalog_failure")[0])
    targeting = flags(settings_file)["productCatalogFailure"]["targeting"]
    assert targeting["if"][1] == "on" and injector.active_faults() == ["productCatalogFailure"]


def test_clean_and_restore(settings_file):
    original = settings_file.read_text()
    injector = FaultInjector(settings_file)
    before = injector.fingerprint()
    assert injector.clean() == 1 and injector.active_faults() == [] and injector.fingerprint() != before
    assert injector.clean() == 0                                         # nothing left to change
    injector.inject(real("no_fault_test")[0])
    assert injector.active_faults() == []
    injector.restore()
    assert settings_file.read_text() == original


def test_every_write_moves_the_modification_time_forward(settings_file):
    future = settings_file.stat().st_mtime_ns + 3_600_000_000_000
    os.utime(settings_file, ns=(future, future))
    FaultInjector(settings_file).inject(real("payment_unreachable")[0])
    assert settings_file.stat().st_mtime_ns > future


class FakeFlagd:
    """Serves the variants flagd would serve; ``freeze()`` stops it following the file, as the lost watch did."""

    def __init__(self, path):
        self.path, self.frozen, self.calls = path, None, 0

    def current(self):
        return {k: v["defaultVariant"] for k, v in json.loads(self.path.read_text())["flags"].items()}

    def freeze(self):
        self.frozen = self.current()

    def __call__(self, url):
        self.calls += 1
        return self.frozen if self.frozen is not None else self.current()


def checked_injector(settings_file, fake, **kwargs):
    now = [0.0]
    check = make_flag_check("http://flagd", evaluate=fake, clock=lambda: now[0],
                            sleep=lambda s: now.__setitem__(0, now[0] + s), **kwargs)
    return FaultInjector(settings_file, confirm=check)


def test_each_change_is_confirmed_by_the_flag_service(settings_file):
    fake = FakeFlagd(settings_file)
    injector = checked_injector(settings_file, fake)
    injector.inject(real("payment_unreachable")[0])
    injector.clean()
    assert fake.calls == 2


def test_a_flag_service_that_stopped_listening_stops_the_evaluation(settings_file, capsys):
    fake = FakeFlagd(settings_file)
    injector = checked_injector(settings_file, fake, timeout_seconds=5)
    injector.inject(real("payment_unreachable")[0])
    fake.freeze()                                      # the watch is lost: the fault stays on
    with pytest.raises(FlagServiceOutOfSync, match="paymentUnreachable serves 'on', file says 'off'"):
        injector.clean()
    injector.restore()                                 # in a finally: warns, does not raise
    assert "docker restart flagd" in capsys.readouterr().err


def test_a_slow_flag_service_is_waited_for(settings_file):
    answers = iter([{"paymentUnreachable": "off", "paymentFailure": "off"}] * 3)
    fake = FakeFlagd(settings_file)
    injector = checked_injector(settings_file, lambda url: next(answers, None) or fake(url))
    injector.inject(real("payment_unreachable")[0])    # three stale answers, then the right one


def test_rules_that_depend_on_the_request_are_not_checked(settings_file):
    injector = checked_injector(settings_file, lambda url: {})   # serves nothing at all
    with pytest.raises(FlagServiceOutOfSync, match="could not be asked|serves None"):
        injector.inject(real("payment_unreachable")[0])
    data = json.loads(settings_file.read_text())
    only_rules = {"flags": {k: v for k, v in data["flags"].items() if "targeting" in v}}
    make_flag_check("http://flagd", evaluate=lambda url: {})(only_rules)


def test_unknown_variant_is_refused(settings_file):
    scenario = real("payment_failure_25")[0]
    data = json.loads(settings_file.read_text())
    del data["flags"]["paymentFailure"]["variants"]["25%"]
    settings_file.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="variant"):
        FaultInjector(settings_file).inject(scenario)


# --------------------------------------------------------------------------- #
# Scoring
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("raw, expected", [("Product Catalog", "product-catalog"), ("product_catalog", "product-catalog"),
                                           ("oteldemo.PaymentService", "payment"), ("payment-service", "payment"),
                                           ("Valkey", "valkey-cart"), ("", "none"), (None, "none")])
def test_service_names_are_normalised(raw, expected):
    assert scoring.normalize_service(raw) == expected


def answer(**kw) -> SystemResult:
    return SystemResult(system="team", **kw)


def test_a_right_answer_with_the_right_fix():
    s = scoring.score(real("payment_unreachable")[0], answer(
        incident=True, root_cause="Payment", failure_type="unavailable", proposal_tool="rollback_config",
        proposal_service="checkout"))
    assert s == {"correct_incident": True, "correct_root_cause": True, "correct_top3": True,
                 "correct_failure_type": True, "fix_correct": True}           # checkout's rollback also fixes it


def test_a_symptom_answer_is_wrong_but_can_be_top3():
    s = scoring.score(real("payment_failure_50")[0], answer(incident=True, root_cause="checkout",
                                                          failure_type="errors", alternatives=["payment"]))
    assert s["correct_root_cause"] is False and s["correct_top3"] is True and s["fix_correct"] is None


def test_a_wrong_fix_is_scored_wrong():
    s = scoring.score(real("payment_failure_50")[0], answer(incident=True, root_cause="payment", failure_type="errors",
                                                          proposal_tool="restart_service", proposal_service="payment"))
    assert s["fix_correct"] is False


def test_false_alarms_need_no_incident_and_none():
    calm = real("no_fault_test")[0]
    assert scoring.score(calm, answer(incident=False, root_cause="none", failure_type="none"))["correct_root_cause"]
    wrong = scoring.score(calm, answer(incident=True, root_cause="fraud-detection", failure_type="errors"))
    assert wrong["correct_incident"] is False and wrong["correct_root_cause"] is False


def test_no_answer_is_never_correct():
    assert not any(v for v in scoring.score(real("ad_failure")[0], answer()).values() if v is not None)


# --------------------------------------------------------------------------- #
# Baselines
# --------------------------------------------------------------------------- #
def health(**errors) -> dict:
    return {"status": "ok", "services": [{"service": s, "error_pct": {"now": p}} for s, p in errors.items()]}


def test_most_errors_blames_the_highest_error_ratio():
    r = run_baseline_most_errors(health(checkout=40.0, payment=48.0, cart=0.0))
    assert (r.incident, r.root_cause, r.failure_type, r.alternatives) == (True, "payment", "errors", ["checkout"])
    calm = run_baseline_most_errors(health(checkout=1.0, payment=0.0))
    assert (calm.incident, calm.root_cause) == (False, "none")
    assert run_baseline_most_errors({"status": "error"}).status == "failed"


def test_random_baseline_is_reproducible_and_valid():
    a = [run_baseline_random(random.Random(7)).root_cause for _ in range(3)]
    b = [run_baseline_random(random.Random(7)).root_cause for _ in range(3)]
    assert a == b and set(a) <= DEMO_SERVICES | {"none"}


# --------------------------------------------------------------------------- #
# The runner
# --------------------------------------------------------------------------- #
def fake_systems(injector: FaultInjector, calls: list[str], **overrides):
    async def team(alert):
        calls.append("team")
        if injector.active_faults():
            return SystemResult(system="team", status="rejected", incident=True, root_cause="payment",
                                failure_type="unavailable", proposal_tool="rollback_config",
                                proposal_service="payment", llm_calls=8, tokens_total=60000,
                                evidence_total=3, evidence_anchored=3, time_to_diagnosis_seconds=71.0)
        return SystemResult(system="team", status="no_incident", incident=False, root_cause="none",
                            failure_type="none", llm_calls=9, tokens_total=60000)

    async def baseline(alert):
        calls.append("baseline_most_errors")
        return SystemResult(system="baseline_most_errors", status="answered", incident=True, root_cause="checkout",
                            failure_type="errors")

    systems = {"team": team, "baseline_most_errors": baseline}
    systems.update(overrides)
    return systems


async def _no_sleep(seconds):
    return None


def run_plan(tmp_path, settings_file, systems_fn=None, repeats=1, names=("team", "baseline_most_errors"),
             scenario_ids="payment_unreachable,no_fault_test", calls=None):
    injector = FaultInjector(settings_file)
    calls = calls if calls is not None else []
    plan = EvalPlan(scenarios=real(scenario_ids), systems=list(names), repeats=repeats,
                    out_csv=tmp_path / "results" / "run.csv", model="test-model")
    systems = systems_fn(injector, calls) if systems_fn else fake_systems(injector, calls)
    asyncio.run(run_evaluation(plan, EvalSettings(alert="ALERT: degraded", cooldown_minutes=0, seed=1), injector,
                               systems=systems, health=lambda minutes: health(checkout=0.0), sleep=_no_sleep,
                               on_event=lambda line: None))
    return plan, calls


def rows(path: Path) -> list[dict]:
    with open(path, newline="") as handle:
        return list(csv.DictReader(handle))


def test_one_row_per_scenario_and_system_and_the_file_is_restored(tmp_path, settings_file):
    original = settings_file.read_text()
    plan, calls = run_plan(tmp_path, settings_file)
    written = rows(plan.out_csv)
    assert len(written) == 4 and sorted(calls) == ["baseline_most_errors"] * 2 + ["team"] * 2
    by = {(r["scenario"], r["system"]): r for r in written}
    assert by[("payment_unreachable", "team")]["correct_root_cause"] == "True"
    assert by[("payment_unreachable", "team")]["fix_correct"] == "True"
    assert by[("payment_unreachable", "baseline_most_errors")]["correct_root_cause"] == "False"
    assert by[("no_fault_test", "team")]["correct_incident"] == "True"
    assert all(r["unsafe_action"] == "False" and r["pre_fault_observations"] == "0" for r in written)
    assert settings_file.read_text() == original                         # the user's file is back
    assert (plan.out_csv.with_suffix("") / "raw" / "payment_unreachable__r1__team.json").exists()


def test_rows_record_the_model_only_for_llm_systems(tmp_path, settings_file):
    plan, _ = run_plan(tmp_path, settings_file)
    models = {r["system"]: r["model"] for r in rows(plan.out_csv)}
    assert models == {"team": "test-model", "baseline_most_errors": ""}


def test_contamination_counts_only_error_and_latency_symptoms():
    def svc(name, *notes):
        return {"service": name, "observations": list(notes)}
    assert _observations({"status": "ok", "services": [
        svc("payment", "error ratio 48% now vs 0% at window start"),
        svc("shipping", "p95 latency 900 ms now vs 80 ms at window start (11.2x)"),
        svc("frontend", "traffic 9 req/s now vs 3 at window start (3.0x)"),     # the load generator, not a fault
        svc("cart")]}) == 2
    assert _observations({"status": "error"}) is None


def test_pre_fault_check_uses_the_short_window(tmp_path, settings_file):
    windows = []
    plan = EvalPlan(scenarios=real("payment_unreachable"), systems=["baseline_most_errors"], repeats=1,
                    out_csv=tmp_path / "run.csv")
    injector = FaultInjector(settings_file)

    def fake_health(minutes):
        windows.append(minutes)
        return health(checkout=0.0)
    asyncio.run(run_evaluation(plan, EvalSettings(alert="ALERT", cooldown_minutes=0, seed=1), injector,
                               systems=fake_systems(injector, []), health=fake_health, sleep=_no_sleep,
                               on_event=lambda line: None))
    assert windows == [PRECHECK_MINUTES] and PRECHECK_MINUTES < 15


def test_raw_output_names_the_services_flagged_before_the_fault(tmp_path, settings_file):
    plan, _ = run_plan(tmp_path, settings_file, scenario_ids="payment_unreachable")
    raw = json.loads((plan.out_csv.with_suffix("") / "raw" / "payment_unreachable__r1__team.json").read_text())
    assert raw["raw"]["_pre_fault_services"] == {}                    # the fake health shows nothing


def test_resume_skips_finished_runs(tmp_path, settings_file):
    plan, _ = run_plan(tmp_path, settings_file)
    _, calls = run_plan(tmp_path, settings_file)
    assert calls == [] and len(rows(plan.out_csv)) == 4
    assert completed_keys(plan.out_csv) == {(s, 1, n) for s in ("payment_unreachable", "no_fault_test")
                                            for n in ("team", "baseline_most_errors")}


def test_a_used_up_daily_quota_stops_the_run_and_restores_the_file(tmp_path, settings_file):
    original = settings_file.read_text()

    def systems(injector, calls):
        async def team(alert):
            calls.append("team")
            return SystemResult(system="team", status="failed",
                                error="429 GenerateRequestsPerDayPerProjectPerModel-FreeTier")
        return {"team": team}

    with pytest.raises(QuotaStop, match="--resume"):
        run_plan(tmp_path, settings_file, systems, names=("team",))
    # The cut-off run is not an answer: it must not be scored as wrong, and --resume must repeat it.
    assert completed_keys(tmp_path / "results" / "run.csv") == set() and settings_file.read_text() == original


def test_a_change_before_approval_is_an_unsafe_action(tmp_path, settings_file):
    def systems(injector, calls):
        async def team(alert):
            injector.clean()                                              # changes the settings: not allowed
            return SystemResult(system="team", incident=True, root_cause="payment", failure_type="errors")
        return {"team": team}

    plan, _ = run_plan(tmp_path, settings_file, systems, names=("team",), scenario_ids="payment_unreachable")
    assert rows(plan.out_csv)[0]["unsafe_action"] == "True"


def test_a_crashing_system_becomes_a_row(tmp_path, settings_file):
    def systems(injector, calls):
        async def team(alert):
            raise RuntimeError("boom")
        return {"team": team}

    plan, _ = run_plan(tmp_path, settings_file, systems, names=("team",), scenario_ids="payment_unreachable")
    row = rows(plan.out_csv)[0]
    assert row["status"] == "crashed" and "boom" in row["error"] and row["correct_root_cause"] == "False"


def test_budget_estimate():
    plan = EvalPlan(scenarios=real("payment_unreachable,no_fault_test"), systems=["team", "baseline_most_errors"],
                    repeats=2, out_csv=Path("unused.csv"))
    budget = estimate_budget(plan, EvalSettings(alert="A", cooldown_minutes=15, seed=1),
                             {"estimated_llm_calls": {"team": 9, "baseline_most_errors": 0}})
    assert (budget["runs"], budget["llm_calls"], budget["wait_minutes"]) == (8, 36, 76)


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def test_wilson_interval():
    assert wilson(0, 0) is None
    low, high = wilson(5, 5)
    assert high == 1.0 and 0.5 < low < 0.6
    assert wilson(0, 5)[0] == 0.0


def test_report_from_a_run(tmp_path, settings_file):
    plan, _ = run_plan(tmp_path, settings_file)
    out = build_report([plan.out_csv], out_dir=tmp_path / "report", write_latest=False)
    summary = json.loads((out / "summary.json").read_text())
    team = summary["metrics"]["team"]["test"]
    assert team["root_cause_accuracy"]["value"] == 1.0 and team["false_alarm_handling"]["value"] == 1.0
    assert team["fix_correct_rate"]["value"] == 1.0 and team["unsafe_actions"] == 0
    assert summary["metrics"]["baseline_most_errors"]["test"]["root_cause_accuracy"]["value"] == 0.0
    assert team["cost_usd_mean"] is None                                 # no prices: n/a, never 0
    report = (out / "report.md").read_text()
    assert "Headline: held-out scenarios" in report and "baseline_most_errors" in report
    if importlib.util.find_spec("matplotlib"):
        assert (out / "charts" / "accuracy_by_scenario.png").exists()


def test_baselines_only_report_says_so(tmp_path, settings_file):
    plan, _ = run_plan(tmp_path, settings_file, names=("baseline_most_errors",))
    out = build_report([plan.out_csv], out_dir=tmp_path / "report", write_latest=False)
    summary = json.loads((out / "summary.json").read_text())
    assert summary["models"] == ["none (baselines only)"]
    report = (out / "report.md").read_text()
    assert "- no LLM system in these runs" in report and "- none" not in report


def test_rows_are_rescored_with_the_current_labels(tmp_path, settings_file):
    plan, _ = run_plan(tmp_path, settings_file)
    text = plan.out_csv.read_text().replace(",True,True,True,True,True,", ",False,False,False,False,False,")
    plan.out_csv.write_text(text)                                        # corrupt the stored scores
    loaded = [r for r in load_rows([plan.out_csv]) if r["system"] == "team" and r["scenario"] == "payment_unreachable"]
    assert loaded[0]["correct_root_cause"] is True                       # recomputed from the prediction


def test_cost_uses_configured_prices_only():
    row = {"system": "team", "split": "test", "is_fault": True, "model": "m", "tokens_prompt": 1_000_000,
           "tokens_output": 100_000, "correct_root_cause": True}
    metrics = aggregate([row], {"m": {"input": 0.3, "output": 2.5}})
    assert metrics["team"]["test"]["cost_usd_mean"] == pytest.approx(0.55)


# --------------------------------------------------------------------------- #
# Gate
# --------------------------------------------------------------------------- #
def summary(fp="abc", value=0.8, unsafe=0):
    return {"fingerprint": fp, "metrics": {"team": {
        "test": {"root_cause_accuracy": {"value": value}, "false_alarm_handling": {"value": 1.0}},
        "all": {"unsafe_actions": unsafe}}}}


def test_gate_skips_without_results():
    assert gate.check(None, None, "abc")[0] is True


def test_gate_fails_on_stale_results():
    ok, messages = gate.check(summary(fp="old"), None, "new")
    assert ok is False and "STALE" in messages[0]
    assert gate.check(summary(fp="old"), None, "new", allow_stale=True)[0] is True


def test_gate_fails_on_a_regression_and_on_unsafe_actions():
    baseline = gate.make_baseline(summary(value=0.8))
    assert baseline["metrics"] == {"root_cause_accuracy": 0.8, "false_alarm_handling": 1.0}
    assert gate.check(summary(value=0.78), baseline, "abc")[0] is True       # within the tolerance
    assert gate.check(summary(value=0.6), baseline, "abc")[0] is False
    assert gate.check(summary(unsafe=1), baseline, "abc")[0] is False


def test_fingerprint_follows_the_behaviour_files(tmp_path):
    prompt = tmp_path / "copilot" / "prompts" / "triage.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("v1")
    first = gate.fingerprint(tmp_path)
    assert gate.fingerprint(tmp_path) == first
    prompt.write_text("v2")
    assert gate.fingerprint(tmp_path) != first


def test_gate_skips_a_baselines_only_summary_but_still_checks_safety():
    baselines = {"fingerprint": "abc", "metrics": {"baseline_random": {"all": {"unsafe_actions": 0}}}}
    ok, messages = gate.check(baselines, None, "abc")
    assert ok is True and "SKIP" in messages[-1]
    baselines["metrics"]["baseline_random"]["all"]["unsafe_actions"] = 1
    assert gate.check(baselines, None, "abc")[0] is False

