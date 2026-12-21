"""Send approved fixes to the fix service instead of changing this machine.

On a laptop the fix tools edit the shop's settings file and call ``docker restart`` directly.
On Cloud Run there is no such file and no Docker, so ``install()`` replaces only the last step
of the two write tools with an HTTP call to ``service.fixes``. Everything before that step stays
as it is in ``copilot.actions.remediation``: ADK's confirmation, the tool's own approval check,
the input validation, the audit line and the output filter. The text the agent reads does not
change either, so evaluation results stay valid.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

import httpx

from copilot.actions import remediation

__all__ = ["current_incident", "install", "make_client"]

#: The incident whose approved action is running. Set by service.app before it resumes the action agent.
current_incident: ContextVar[str] = ContextVar("current_incident", default="")

TIMEOUT_SECONDS = 150.0          # docker restart may take up to 120 s on the other side


def make_client(url: str, token: str) -> httpx.Client:
    """Tests replace this function."""
    return httpx.Client(base_url=url, timeout=httpx.Timeout(TIMEOUT_SECONDS, connect=10.0), trust_env=False,
                        headers={"Authorization": f"Bearer {token}"})


def install(url: str, token: str) -> None:
    """From now on, approved rollbacks and restarts go to the fix service at ``url``."""
    for name in ("_do_rollback", "_do_restart"):
        if not callable(getattr(remediation, name, None)):      # a refactoring must not silently disable this
            raise RuntimeError(f"copilot.actions.remediation.{name} no longer exists")
    remediation._do_rollback = lambda service: _send(url, token, "rollback_config", service)
    remediation._do_restart = lambda service: _send(url, token, "restart_service", service)


def _send(url: str, token: str, tool: str, service: str) -> dict[str, Any]:
    try:
        with make_client(url, token) as client:
            response = client.post("/actions", json={"incident_id": current_incident.get(), "tool": tool,
                                                     "service": service})
        result = response.json()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _error("The fix service could not be reached. Nothing was changed.")
    except (httpx.HTTPError, ValueError) as exc:
        return _error(f"The fix service gave no valid answer ({type(exc).__name__}). The change may or may not have "
                      "been made: check the service before trying again.")
    if not isinstance(result, dict) or result.get("status") not in ("ok", "error"):
        return _error(f"The fix service gave no valid answer (HTTP {response.status_code}). Check the service before "
                      "trying again.")
    return {k: v for k, v in result.items() if k not in ("action", "service")}


def _error(message: str) -> dict[str, Any]:
    return {"status": "error", "error": {"type": "fix_service", "message": message}}
