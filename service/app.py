r"""The copilot as a web service, made for Cloud Run.

    uvicorn --factory service.app:create_app --port 8000        # locally: http://localhost:8000

    POST /alerts                    {"alert": "..."}: the detector's door. Runs the agent team, returns the result
    GET  /                          recent incidents, and a form to start an investigation
    GET  /incidents/<id>            one incident, with Approve / Reject when a fix waits for a person
    GET  /incidents/<id>/postmortem the draft, written from the record
    GET  /status                    can this service reach metrics, logs, traces, database and fix service?
    GET  /health                    is the process up?

Three rules shape it:

* **Work happens inside the request.** Cloud Run gives a container CPU only while it answers a request,
  so an investigation is not pushed to the background. State lives in Postgres: the container can stop
  between the proposal and the decision, and any later container resumes the paused action.
* **Google checks who you are.** The service is deployed without public access, so Cloud Run rejects a
  caller without a valid Google identity before this code runs. The code only reads the name.
* **Only a person decides.** The detector's service account may raise alerts, but a decision from a
  service account is refused, and so is a form that another website submitted.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import threading
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field

from copilot.agents.console import print_team_step
from copilot.agents.coordinator import IncidentCoordinator
from copilot.agents.verify import verify_recovery
from copilot.kb.store import StoreError
from copilot.postmortem import draft_postmortem
from copilot.state import IncidentRecord, IncidentStore, StateError
from copilot.tools import get_service_health, get_traces, search_logs
from service import pages, remote_fixes

__all__ = ["create_app"]

DEFAULT_ALERT = "Users report failures at checkout in the last few minutes. Investigate and find the root cause."
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin", "Cache-Control": "no-store",
}


class AlertRequest(BaseModel):
    alert: str = Field(min_length=1, max_length=2000)


class Refused(Exception):
    def __init__(self, status_code: int, title: str, text: str):
        super().__init__(text)
        self.status_code, self.title, self.text = status_code, title, text


def create_app(*, coordinator_factory: Callable[[], IncidentCoordinator] | None = None, store=None) -> FastAPI:
    fix_url = os.environ.get("COPILOT_FIX_URL", "").strip().rstrip("/")
    fix_token = os.environ.get("COPILOT_FIX_TOKEN", "").strip()
    if fix_url:
        remote_fixes.install(fix_url, fix_token)
    elif on_cloud_run():
        raise RuntimeError("COPILOT_FIX_URL is not set: approved fixes would have nowhere to go.")
    from copilot.telemetry import setup_tracing
    setup_tracing()

    store = store if store is not None else IncidentStore()
    make_coordinator = coordinator_factory or (lambda: IncidentCoordinator(on_step=print_team_step, store=store))
    investigating = threading.Lock()         # one at a time: the model quota is the bottleneck
    app = FastAPI(title="Incident copilot", docs_url=None, redoc_url=None, openapi_url=None)

    def with_coordinator(work: Callable[[IncidentCoordinator], Awaitable[IncidentRecord]]) -> IncidentRecord:
        async def main() -> IncidentRecord:
            coordinator = make_coordinator()
            try:
                return await work(coordinator)
            finally:
                await coordinator.close()
        try:
            return asyncio.run(main())       # this thread's own event loop: pages stay responsive
        finally:
            _flush_traces()

    def investigate(alert: str) -> IncidentRecord:
        if not investigating.acquire(blocking=False):
            raise Refused(409, "Busy", "Another investigation is running. Try again when it has finished.")
        try:
            return with_coordinator(lambda c: c.investigate(alert))
        finally:
            investigating.release()

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @app.exception_handler(Refused)
    async def refused(request: Request, exc: Refused):
        return _problem(request, exc.status_code, exc.title, exc.text)

    @app.exception_handler(StateError)
    async def state_error(request: Request, exc: StateError):
        return _problem(request, 404 if "not found" in str(exc) else 409, "Not possible", str(exc))

    @app.exception_handler(StoreError)
    async def store_error(request: Request, exc: StoreError):
        return _problem(request, 503, "Database problem", exc.message)

    # ------------------------------------------------------------------ #
    # Machines
    # ------------------------------------------------------------------ #
    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/status")
    def status():
        checks = {name: _check(check) for name, check in {
            "metrics": lambda: _tool_status(get_service_health(5)),
            "logs": lambda: _tool_status(search_logs(minutes=5, limit=1)),
            "traces": lambda: _tool_status(get_traces(service="frontend", minutes=15, limit=1)),
            "database": lambda: "ok" if store.list(1) is not None else "error",
            "fix_service": lambda: _fix_service_status(fix_url, fix_token),
        }.items()}
        good = all(v.startswith("ok") for v in checks.values())
        return JSONResponse({"status": "ok" if good else "error", "model": os.environ.get("COPILOT_MODEL", "(default)"),
                             "checks": checks}, status_code=200 if good else 503)

    @app.post("/alerts")                      # JSON only, so a form on another website cannot reach it
    def alerts(body: AlertRequest) -> dict[str, Any]:
        record = investigate(body.alert)
        d = record.diagnosis or {}
        return {"incident_id": record.id, "status": record.status, "root_cause": d.get("root_cause_service"),
                "failure_type": d.get("failure_type"), "errors": record.errors}

    # ------------------------------------------------------------------ #
    # People
    # ------------------------------------------------------------------ #
    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> str:
        return pages.list_page(store.list(30), user=caller(request) or "unknown", default_alert=DEFAULT_ALERT)

    @app.get("/incidents/{incident_id}", response_class=HTMLResponse)
    def show(incident_id: str) -> str:
        return pages.incident_page(store.get(incident_id))

    @app.get("/incidents/{incident_id}/postmortem", response_class=PlainTextResponse)
    def postmortem(incident_id: str) -> str:
        return draft_postmortem(store.get(incident_id))

    @app.post("/investigate")
    def investigate_form(request: Request, alert: str = Form(min_length=1, max_length=2000)):
        _person(request)
        return _see(investigate(alert).id)

    @app.post("/incidents/{incident_id}/decision")
    def decide(request: Request, incident_id: str, decision: str = Form(pattern="^(approve|reject)$"),
               note: str = Form("", max_length=500)):
        by = _person(request)
        remote_fixes.current_incident.set(incident_id)      # this request's context only
        with_coordinator(lambda c: c.decide(incident_id, approve=decision == "approve", by=by, note=note.strip()))
        return _see(incident_id)

    @app.post("/incidents/{incident_id}/verify")
    def verify(request: Request, incident_id: str):
        _person(request)
        record = store.get(incident_id)
        if record.status != "fix_applied":
            raise StateError(f"Incident {incident_id} is '{record.status}': there is no applied fix to check.")
        d = record.diagnosis or {}
        result = asyncio.run(verify_recovery(checkable_services(d), failure_type=d.get("failure_type", ""), minutes=1,
                                             poll_seconds=20))
        if result.get("recovered"):
            record = store.transition(incident_id, "fix_applied", "resolved")
        record.verification = result
        record.note("verification", result.get("message", ""))
        store.save(record)
        return _see(incident_id)

    return app


def checkable_services(diagnosis: dict[str, Any]) -> list[str]:
    """The services the recovery check should judge.

    The root cause always: if it has no data, the check must fail, because a service that is down has none either.
    An affected service only if the health overview measures it at all. Diagnoses also name clients such as the
    load generator, which has no error ratio, so the check could never pass (found in a practice incident, D-704).
    """
    root = diagnosis.get("root_cause_service", "")
    affected = [s for s in diagnosis.get("affected_services") or [] if s != root]
    health = get_service_health(5)
    if health.get("status") != "ok":
        return [root, *affected]          # cannot tell; the check itself will then read the health and fail safely
    measured = {row.get("service") for row in health.get("services", [])}
    return [root, *(s for s in affected if s in measured)]


# --------------------------------------------------------------------------- #
# Who is calling?
# --------------------------------------------------------------------------- #
def on_cloud_run() -> bool:
    return bool(os.environ.get("K_SERVICE"))


def caller(request: Request) -> str | None:
    """The caller's email address, or None when it is not known.

    Cloud Run has already verified the identity token and removed its signature, so reading the claims
    is enough. It checks X-Serverless-Authorization when both headers are present, and then leaves
    Authorization unchecked, so this function must look at them in the same order.
    """
    if not on_cloud_run():
        return os.environ.get("COPILOT_LOCAL_USER", "").strip() or "local user"
    header = request.headers.get("x-serverless-authorization") or request.headers.get("authorization") or ""
    try:
        payload = header.split(" ", 1)[1].split(".")[1]
        email = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("email")
    except (IndexError, ValueError, AttributeError):
        return None
    return email if isinstance(email, str) and email else None


def _person(request: Request) -> str:
    """The person behind a form, or Refused. Service accounts and other websites cannot decide."""
    if request.headers.get("sec-fetch-site") != "same-origin":
        raise Refused(403, "Not allowed", "This form was not sent from the copilot's own page.")
    who = caller(request)
    if who is None or who.endswith(".gserviceaccount.com"):
        raise Refused(403, "Not allowed", "Only a signed-in person can do this.")
    return who


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _see(incident_id: str) -> RedirectResponse:
    return RedirectResponse(f"/incidents/{incident_id}", status_code=303)


def _problem(request: Request, status_code: int, title: str, text: str):
    if "text/html" in request.headers.get("accept", ""):
        return HTMLResponse(pages.message_page(title, text), status_code=status_code)
    return JSONResponse({"status": "error", "message": text}, status_code=status_code)


def _check(check: Callable[[], str]) -> str:
    try:
        return check()
    except Exception as exc:                    # a status page reports problems, it does not have them
        return f"error: {getattr(exc, 'message', type(exc).__name__)}"


def _tool_status(result: dict[str, Any]) -> str:
    if result.get("status") == "error":
        return f"error: {(result.get('error') or {}).get('message', 'unknown')}"
    return "ok" if result.get("status") == "ok" else "ok (no data yet)"


def _fix_service_status(url: str, token: str) -> str:
    if not url:
        return "ok (fixes run on this machine)"
    with remote_fixes.make_client(url, token) as client:
        response = client.get("/health", timeout=10)
    if response.status_code != 200:
        return f"error: HTTP {response.status_code}"
    return "ok" if response.json().get("settings_found") else "error: the shop's settings file was not found"


def _flush_traces() -> None:
    """Send buffered spans now: after the response, Cloud Run may take the CPU away."""
    from opentelemetry import trace
    flush = getattr(trace.get_tracer_provider(), "force_flush", None)
    if callable(flush):
        flush(5000)
