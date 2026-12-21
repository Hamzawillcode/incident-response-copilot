r"""The fix service: applies approved fixes, next to the shop.

    COPILOT_FIX_TOKEN=... KB_DATABASE_URL=... uvicorn --factory service.fixes:create_app \
        --host 10.10.0.10 --port 8090

It is the only cloud component that can change the shop, so it does not simply trust its caller.
A request must pass three checks:

1. the caller knows the shared token (and the firewall lets only the private network in);
2. the incident record in Postgres says that a person approved it;
3. the request is exactly the action that person saw: same tool, same service, and only once.

The change itself is made by the same ``copilot.actions.remediation`` tools that run on a laptop,
with their own validation, backup and audit log.
"""

from __future__ import annotations

import hmac
import os
import threading
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from copilot.actions import remediation
from copilot.kb.store import StoreError
from copilot.state import IncidentStore, StateError

__all__ = ["create_app"]

MIN_TOKEN_CHARS = 32
TOOLS = {"rollback_config": remediation.rollback_config, "restart_service": remediation.restart_service}


class ActionRequest(BaseModel):
    incident_id: str
    tool: str
    service: str


def create_app(*, token: str | None = None, store=None) -> FastAPI:
    token = token if token is not None else os.environ.get("COPILOT_FIX_TOKEN", "").strip()
    if len(token) < MIN_TOKEN_CHARS:
        raise RuntimeError(f"COPILOT_FIX_TOKEN must have at least {MIN_TOKEN_CHARS} characters.")
    store = store if store is not None else IncidentStore()
    applied: set[str] = set()
    lock = threading.Lock()
    app = FastAPI(title="Incident copilot: fix service", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def check_token(request: Request, call_next):
        sent = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(sent.encode(), token.encode()):
            return _refuse(401, "unauthorized", "Wrong or missing token.")
        return await call_next(request)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "settings_found": remediation.settings_path().is_file()}

    @app.post("/actions")
    def act(body: ActionRequest):
        tool = TOOLS.get(body.tool)
        if tool is None:
            return _refuse(400, "invalid_input", "Unknown action.")
        with lock:                                   # one change at a time
            try:
                record = store.get(body.incident_id)
            except StateError:
                return _refuse(404, "not_found", "There is no such incident.")
            except StoreError:
                return _refuse(503, "store", "The incident store could not be read. Nothing was changed.")
            proposal, decision = record.proposal or {}, record.decision or {}
            args = proposal.get("args") or {}
            if record.status != "approved" or decision.get("approved") is not True:
                return _refuse(409, "not_approved", "No person has approved this incident's action.")
            if (body.tool, body.service) != (proposal.get("tool"), str(args.get("service", "")).strip().lower()):
                return _refuse(409, "not_approved", "This is not the action that was approved.")
            if body.incident_id in applied:
                return _refuse(409, "already_applied", "This incident's action was already applied.")
            applied.add(body.incident_id)
            approval = SimpleNamespace(tool_confirmation=SimpleNamespace(
                confirmed=True, payload={"by": decision.get("by"), "incident_id": record.id}))
            return tool(body.service, str(args.get("reason", "")), tool_context=approval)

    return app


def _refuse(status_code: int, type_: str, message: str) -> JSONResponse:
    return JSONResponse({"status": "error", "error": {"type": type_, "message": message}}, status_code=status_code)
