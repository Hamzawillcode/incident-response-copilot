"""The systems under test. Each one gets the same alert and returns a SystemResult.

| system               | what it is                                             | LLM |
|----------------------|--------------------------------------------------------|-----|
| team                 | the Week-4 agent team (coordinator, 5 agents)          | yes |
| single               | the Week-2 diagnosis agent, telemetry tools only       | yes |
| single_rag           | the same agent plus runbook / postmortem search        | yes |
| baseline_random      | a uniformly random service (or "none")                 | no  |
| baseline_most_errors | the service with the highest error ratio right now     | no  |

The single agents get the same Gemini wrapper (retries) and pacing as the team, so the
comparison measures the architecture, not the rate limiter. The team's proposed action is
recorded and then **rejected** by the harness: evaluation scores proposals, it never applies
them (the harness restores the faults itself).
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from copilot.actions.remediation import DEMO_SERVICES
from copilot.kb.documents import FAILURE_TYPES

__all__ = ["BASELINE_SYSTEMS", "LLM_SYSTEMS", "SYSTEMS", "SystemResult", "is_quota_error", "run_baseline_most_errors",
           "run_baseline_random", "run_single", "run_team"]

LLM_SYSTEMS = ("team", "single", "single_rag")
BASELINE_SYSTEMS = ("baseline_random", "baseline_most_errors")
SYSTEMS = LLM_SYSTEMS + BASELINE_SYSTEMS
ERROR_THRESHOLD_PCT = 5.0


@dataclass
class SystemResult:
    system: str
    incident: bool | None = None
    root_cause: str | None = None
    failure_type: str | None = None
    confidence: str | None = None
    alternatives: list[str] = field(default_factory=list)
    proposal_tool: str | None = None
    proposal_service: str | None = None
    status: str = ""
    llm_calls: int = 0
    tool_calls: int = 0
    tokens_prompt: int = 0
    tokens_output: int = 0
    tokens_total: int = 0
    latency_seconds: float = 0.0
    time_to_diagnosis_seconds: float | None = None
    rate_limit_wait_seconds: float = 0.0
    review_rounds: int = 0
    review_verdict: str | None = None
    evidence_total: int = 0
    evidence_anchored: int = 0
    grounding_hard_failures: int = 0
    incident_id: str | None = None
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out.pop("raw")
        return out


def is_quota_error(text: str | None) -> bool:
    """A used-up *daily* quota: the evaluation must stop (and resume another day)."""
    return bool(text) and ("PerDay" in text or "daily request quota" in text)


# --------------------------------------------------------------------------- #
# LLM systems
# --------------------------------------------------------------------------- #
async def run_team(alert: str, *, model: str | None = None) -> SystemResult:
    from google.adk.sessions import InMemorySessionService

    from copilot.agents.coordinator import IncidentCoordinator
    from copilot.state import MemoryIncidentStore

    coordinator = IncidentCoordinator(model=model, session_service=InMemorySessionService(),
                                      store=MemoryIncidentStore())
    try:
        record = await coordinator.investigate(alert)
        proposal = record.proposal or {}
        if record.status == "awaiting_approval":
            record = await coordinator.decide(record.id, approve=False, by="eval-harness",
                                              note="evaluation run: proposals are scored, never applied")
    finally:
        await coordinator.close()

    d = record.diagnosis or {}
    totals = record.totals()
    last_review = record.reviews[-1] if record.reviews else {}
    grounding = last_review.get("grounding") or {}
    result = SystemResult(
        system="team", status=record.status, incident=d.get("incident"), root_cause=d.get("root_cause_service"),
        failure_type=d.get("failure_type"), confidence=d.get("confidence"),
        alternatives=list(d.get("alternative_causes") or []),
        proposal_tool=proposal.get("tool"), proposal_service=(proposal.get("args") or {}).get("service"),
        llm_calls=totals["llm_calls"], tool_calls=totals["tool_calls"], tokens_total=totals["tokens"],
        tokens_prompt=sum(s.get("tokens", {}).get("prompt", 0) for s in record.steps),
        tokens_output=sum(s.get("tokens", {}).get("output", 0) for s in record.steps),
        latency_seconds=totals["latency_seconds"], rate_limit_wait_seconds=totals["rate_limit_wait_seconds"],
        time_to_diagnosis_seconds=_time_to_diagnosis(record.timeline),
        review_rounds=len(record.reviews), review_verdict=last_review.get("verdict"),
        evidence_total=int(grounding.get("evidence_total") or 0),
        evidence_anchored=int(grounding.get("evidence_anchored") or 0),
        grounding_hard_failures=len(grounding.get("hard_failures") or []),
        incident_id=record.id, error="; ".join(record.errors)[:2000] or None,
        raw=record.model_dump(mode="json"))
    return result


async def run_single(alert: str, *, model: str | None = None, knowledge: bool = False) -> SystemResult:
    from copilot.agents.diagnosis import build_diagnosis_agent, run_diagnosis
    from copilot.agents.llm import pace_model_calls, pacer, team_model
    from copilot.agents.review import check_grounding

    name = "single_rag" if knowledge else "single"
    agent = build_diagnosis_agent(team_model(model), knowledge=knowledge, before_model_callback=pace_model_calls)
    waited_before = pacer().waited_seconds
    run = await run_diagnosis(alert, agent=agent)
    d = run.diagnosis.model_dump(mode="json") if run.diagnosis else {}
    grounding = check_grounding(run.diagnosis, run.tool_results) if run.diagnosis else None
    return SystemResult(
        system=name, status="answered" if run.diagnosis else "failed", incident=d.get("incident"),
        root_cause=d.get("root_cause_service"), failure_type=d.get("failure_type"),
        confidence=d.get("confidence"), alternatives=list(d.get("alternative_causes") or []),
        llm_calls=run.llm_calls, tool_calls=run.tool_calls, tokens_prompt=run.tokens["prompt"],
        tokens_output=run.tokens["output"], tokens_total=run.tokens["total"], latency_seconds=run.latency_seconds,
        time_to_diagnosis_seconds=run.latency_seconds if run.diagnosis else None,
        rate_limit_wait_seconds=round(pacer().waited_seconds - waited_before, 1),
        evidence_total=grounding.evidence_total if grounding else 0,
        evidence_anchored=grounding.evidence_anchored if grounding else 0,
        grounding_hard_failures=len(grounding.hard_failures) if grounding else 0,
        error=run.error, raw=run.to_dict())


# --------------------------------------------------------------------------- #
# Baselines (no LLM): a system must clearly beat both to be worth its cost
# --------------------------------------------------------------------------- #
def run_baseline_random(rng: random.Random) -> SystemResult:
    """Uniform over the shop's services and "none"; a random failure type to match."""
    choice = rng.choice(sorted(DEMO_SERVICES) + ["none"])
    incident = choice != "none"
    types = sorted(FAILURE_TYPES - {"none", "unknown"})
    return SystemResult(system="baseline_random", status="answered", incident=incident, root_cause=choice,
                        failure_type=rng.choice(types) if incident else "none")


def run_baseline_most_errors(health: dict[str, Any] | None = None) -> SystemResult:
    """Blame the service with the highest error ratio now; "none" if nothing is above 5 %."""
    if health is None:
        from copilot.tools import get_service_health
        health = get_service_health(15)
    if health.get("status") != "ok":
        return SystemResult(system="baseline_most_errors", status="failed",
                            error=f"get_service_health: {health.get('status')}")
    rows = [(((r.get("error_pct") or {}).get("now") or 0.0), r.get("service")) for r in health.get("services", [])
            if r.get("service")]
    pct, service = max(rows, key=lambda row: row[0], default=(0.0, None))
    incident = pct >= ERROR_THRESHOLD_PCT and service is not None
    ranked = [s for p, s in sorted(rows, key=lambda row: row[0], reverse=True) if p >= ERROR_THRESHOLD_PCT]
    return SystemResult(system="baseline_most_errors", status="answered", incident=incident,
                        root_cause=service if incident else "none", failure_type="errors" if incident else "none",
                        alternatives=ranked[1:3])


async def run_baseline(name: str, rng: random.Random) -> SystemResult:
    if name == "baseline_random":
        return run_baseline_random(rng)
    return await asyncio.to_thread(run_baseline_most_errors)


def _time_to_diagnosis(timeline: list[dict[str, Any]]) -> float | None:
    """Seconds from the alert to the first diagnosis in the incident timeline."""
    alert = next((t["at"] for t in timeline if t.get("event") == "alert"), None)
    first = next((t["at"] for t in timeline if t.get("event") == "diagnosis"), None)
    if not alert or not first:
        return None
    try:
        return (datetime.fromisoformat(first) - datetime.fromisoformat(alert)).total_seconds()
    except ValueError:
        return None
