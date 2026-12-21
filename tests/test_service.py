"""The cloud parts: web service, fix service and the detector's alert door (no cloud, no Gemini, no network).

The end-to-end tests run the real coordinator with scripted models behind the real web service, which
sends the approved fix to the real fix service, which edits a temporary settings file.
"""

from __future__ import annotations

import base64
import json
import threading

import httpx
import pytest
from fastapi.testclient import TestClient
from google.adk.sessions import InMemorySessionService

from copilot.actions import remediation
from copilot.state import IncidentRecord, MemoryIncidentStore
from detector.watcher import send_alert
from service import fixes, remote_fixes
from service.app import create_app
from tests.test_coordinator import coordinator, payment_failure, settings  # noqa: F401 (settings is a fixture)

TOKEN = "t" * 40
BROWSER = {"sec-fetch-site": "same-origin", "accept": "text/html"}
PERSON, ROBOT = "oncall@example.com", "copilot-vm@demo.iam.gserviceaccount.com"


@pytest.fixture(autouse=True)
def _offline(failing, kb_offline, monkeypatch):
    failing(httpx.ConnectError("no backend in unit tests"))
    for var in ("K_SERVICE", "COPILOT_FIX_URL", "COPILOT_FIX_TOKEN", "COPILOT_LOCAL_USER"):
        monkeypatch.delenv(var, raising=False)
    # install() replaces these two; monkeypatch puts the originals back after each test.
    monkeypatch.setattr(remediation, "_do_rollback", remediation._do_rollback)
    monkeypatch.setattr(remediation, "_do_restart", remediation._do_restart)


def google_token(email: str | None) -> str:
    """What Cloud Run hands to the container: a verified token whose signature was removed."""
    claims = {"email": email} if email else {"sub": "123"}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"Bearer e30.{body}.SIGNATURE_REMOVED_BY_GOOGLE"


def web(store, **scripts) -> TestClient:
    sessions = InMemorySessionService()
    app = create_app(store=store, coordinator_factory=lambda: coordinator(store=store, session_service=sessions,
                                                                          **scripts)[0])
    return TestClient(app, follow_redirects=False)


def waiting_incident(**changes) -> IncidentRecord:
    return IncidentRecord(**{"id": "inc-1", "alert": "a", "status": "approved",
                             "proposal": {"tool": "rollback_config", "args": {"service": "payment", "reason": "why"}},
                             "decision": {"approved": True, "by": PERSON, "at": "now"}, **changes})


def fix_client(record: IncidentRecord | None = None, token: str = TOKEN) -> TestClient:
    store = MemoryIncidentStore()
    if record:
        store.create(record)
    return TestClient(fixes.create_app(token=TOKEN, store=store), headers={"Authorization": f"Bearer {token}"})


ROLLBACK = {"incident_id": "inc-1", "tool": "rollback_config", "service": "payment"}


# --------------------------------------------------------------------------- #
# End to end
# --------------------------------------------------------------------------- #
@pytest.fixture
def cloud(monkeypatch, settings):  # noqa: F811
    """Both services wired together as on Google Cloud. Returns (web client, store, settings file)."""
    store = MemoryIncidentStore()
    fix_app = fixes.create_app(token=TOKEN, store=store)
    monkeypatch.setattr(remote_fixes, "make_client", lambda url, token: TestClient(
        fix_app, base_url=url, headers={"Authorization": f"Bearer {token}"}))
    local_rollback = remediation._do_rollback
    monkeypatch.setenv("K_SERVICE", "copilot")
    monkeypatch.setenv("COPILOT_FIX_URL", "http://10.10.0.10:8090")
    monkeypatch.setenv("COPILOT_FIX_TOKEN", TOKEN)
    client = web(store)
    # One process plays both machines here: on the VM, the fix service has the original function.
    remote = remediation._do_rollback

    def rollback_on_the_vm(service):
        return local_rollback(service)

    def guarded(service, reason, tool_context=None):
        monkeypatch.setattr(remediation, "_do_rollback", rollback_on_the_vm)
        try:
            return remediation.rollback_config(service, reason, tool_context)
        finally:
            monkeypatch.setattr(remediation, "_do_rollback", remote)

    monkeypatch.setitem(fixes.TOOLS, "rollback_config", guarded)
    return client, store, settings


def test_alert_to_approval_to_fix(cloud):
    client, store, path = cloud
    alert = client.post("/alerts", json={"alert": "checkout errors"}, headers={"authorization": google_token(ROBOT)})
    assert alert.status_code == 200 and alert.json()["status"] == "awaiting_approval"
    assert alert.json()["root_cause"] == "payment" and payment_failure(path) == "50%"
    url = f"/incidents/{alert.json()['incident_id']}"

    page = client.get(url, headers=BROWSER).text
    assert "Waiting for your decision" in page and "Roll back the configuration of payment" in page

    done = client.post(f"{url}/decision", data={"decision": "approve", "note": "ok"},
                       headers={**BROWSER, "authorization": google_token(PERSON)})
    assert done.status_code == 303 and done.headers["location"] == url
    record = store.get(alert.json()["incident_id"])
    assert record.status == "fix_applied" and record.decision["by"] == PERSON
    assert payment_failure(path) == "off"
    audit = [json.loads(x) for x in (remediation.actions_dir() / "audit.jsonl").read_text().splitlines()]
    assert {a["approved_by"] for a in audit} == {PERSON} and {a["incident_id"] for a in audit} == {record.id}
    assert "Postmortem (draft): payment errors" in client.get(f"{url}/postmortem").text

    again = client.post(f"{url}/decision", data={"decision": "approve"},
                        headers={**BROWSER, "authorization": google_token(PERSON)})
    assert again.status_code == 409


def test_reject_changes_nothing(cloud):
    client, store, path = cloud
    incident = client.post("/alerts", json={"alert": "x"}).json()["incident_id"]
    client.post(f"/incidents/{incident}/decision", data={"decision": "reject", "note": "wrong service"},
                headers={**BROWSER, "authorization": google_token(PERSON)})
    assert store.get(incident).status == "rejected" and payment_failure(path) == "50%"


def test_an_unreachable_fix_service_is_reported_and_changes_nothing(cloud, monkeypatch):
    client, store, path = cloud

    def refuse(request):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(remote_fixes, "make_client",
                        lambda url, token: httpx.Client(base_url=url, transport=httpx.MockTransport(refuse)))
    incident = client.post("/alerts", json={"alert": "x"}).json()["incident_id"]
    client.post(f"/incidents/{incident}/decision", data={"decision": "approve"},
                headers={**BROWSER, "authorization": google_token(PERSON)})
    record = store.get(incident)
    assert record.status == "failed" and "Nothing was changed" in record.action_result["error"]["message"]
    assert payment_failure(path) == "50%"


def test_recovery_check(monkeypatch):
    store = MemoryIncidentStore()
    store.create(waiting_incident(status="fix_applied", diagnosis={"root_cause_service": "payment",
                                                                   "failure_type": "errors"}))

    async def recovered(services, **kwargs):
        assert services == ["payment"] and kwargs["failure_type"] == "errors"
        return {"supported": True, "recovered": True, "message": "below 5%"}
    monkeypatch.setattr("service.app.verify_recovery", recovered)
    client = web(store)
    assert client.post("/incidents/inc-1/verify", headers=BROWSER).status_code == 303
    assert store.get("inc-1").status == "resolved" and store.get("inc-1").verification["recovered"]
    assert client.post("/incidents/inc-1/verify", headers=BROWSER).status_code == 409


def test_the_recovery_check_skips_clients_but_never_the_root_cause(monkeypatch):
    """A practice incident named the load generator as affected: it has no error ratio, so it blocked recovery."""
    store = MemoryIncidentStore()
    store.create(waiting_incident(status="fix_applied", diagnosis={
        "root_cause_service": "payment", "failure_type": "errors",
        "affected_services": ["payment", "checkout", "load-generator"]}))
    checked = []

    async def recovered(services, **kwargs):
        checked.append(services)
        return {"supported": True, "recovered": False, "message": "not yet"}
    monkeypatch.setattr("service.app.verify_recovery", recovered)
    health = {"status": "ok", "services": [{"service": "checkout"}, {"service": "frontend"}]}  # payment: no data
    monkeypatch.setattr("service.app.get_service_health", lambda minutes: health)
    client = web(store)
    client.post("/incidents/inc-1/verify", headers=BROWSER)
    assert checked[-1] == ["payment", "checkout"]           # payment stays although unmeasured: it must fail then
    monkeypatch.setattr("service.app.get_service_health", lambda minutes: {"status": "error"})
    client.post("/incidents/inc-1/verify", headers=BROWSER)
    assert checked[-1] == ["payment", "checkout", "load-generator"]   # unknown: check everything, fail safe
    assert store.get("inc-1").status == "fix_applied"


# --------------------------------------------------------------------------- #
# Who may decide
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("headers", [
    {**BROWSER, "authorization": google_token(ROBOT)},                        # the detector's account
    {**BROWSER, "authorization": google_token(None)},                         # no email in the token
    {**BROWSER, "authorization": "Bearer nonsense"}, BROWSER,
    {"sec-fetch-site": "cross-site", "authorization": google_token(PERSON)},  # another website's form
    {"authorization": google_token(PERSON)},                                  # not a browser
    {**BROWSER, "x-serverless-authorization": google_token(ROBOT), "authorization": google_token(PERSON)},
], ids=["robot", "no-email", "bad-token", "no-token", "cross-site", "no-browser", "forged-second-header"])
@pytest.mark.parametrize("path, data", [("/incidents/inc-1/decision", {"decision": "approve"}),
                                        ("/incidents/inc-1/verify", {}), ("/investigate", {"alert": "x"})])
def test_only_a_signed_in_person_can_use_the_forms(monkeypatch, headers, path, data):
    store = MemoryIncidentStore()
    store.create(waiting_incident(status="awaiting_approval"))
    monkeypatch.setenv("COPILOT_FIX_URL", "http://fix")
    monkeypatch.setenv("COPILOT_FIX_TOKEN", TOKEN)
    monkeypatch.setenv("K_SERVICE", "copilot")
    assert web(store).post(path, data=data, headers=headers).status_code == 403
    assert store.get("inc-1").status == "awaiting_approval" and len(store.list()) == 1


def test_alerts_need_json_so_a_foreign_form_cannot_send_one():
    store = MemoryIncidentStore()
    client = web(store)
    for kwargs in ({"data": {"alert": "x"}}, {"content": b'{"alert": "x"}', "headers": {"content-type": "text/plain"}},
                   {"json": {"alert": ""}}, {"json": {"alert": "x" * 2001}}):
        assert client.post("/alerts", **kwargs).status_code == 422
    assert store.list() == []


def test_cloud_run_without_a_fix_service_does_not_start(monkeypatch):
    monkeypatch.setenv("K_SERVICE", "copilot")
    with pytest.raises(RuntimeError, match="COPILOT_FIX_URL"):
        create_app(store=MemoryIncidentStore())


def test_one_investigation_at_a_time():
    started, finish = threading.Event(), threading.Event()

    class Slow:
        async def investigate(self, alert):
            started.set()
            assert finish.wait(10)
            return IncidentRecord(id="inc-slow", alert=alert, status="no_incident")

        async def close(self):
            pass

    client = TestClient(create_app(store=MemoryIncidentStore(), coordinator_factory=Slow))
    results = []
    first = threading.Thread(target=lambda: results.append(client.post("/alerts", json={"alert": "one"}).status_code))
    first.start()
    assert started.wait(10)
    assert client.post("/alerts", json={"alert": "two"}).status_code == 409
    assert client.get("/health").status_code == 200              # pages stay available meanwhile
    finish.set()
    first.join(10)
    assert results == [200] and client.post("/alerts", json={"alert": "three"}).status_code == 200


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #
def test_text_from_logs_and_models_cannot_inject_html():
    evil = '<script>alert(1)</script>"\'>'
    store = MemoryIncidentStore()
    store.create(waiting_incident(
        status="awaiting_approval", alert=evil, errors=[evil], triage={"summary": evil},
        timeline=[{"at": "2026-12-21T00:00:00", "event": evil, "detail": evil}],
        diagnosis={"summary": evil, "root_cause_service": evil, "failure_type": evil, "affected_services": [evil],
                   "evidence": [{"kind": evil, "detail": evil}], "alternative_causes": [evil]},
        reviews=[{"round": 1, "verdict": evil, "grounding": {"hard_failures": [evil]}}],
        proposal={"tool": evil, "args": {"service": evil, "reason": evil}}))
    client = web(store)
    for url in ("/", "/incidents/inc-1"):
        response = client.get(url)
        assert response.status_code == 200 and "<script" not in response.text and "&lt;script&gt;" in response.text
        assert "default-src 'none'" in response.headers["content-security-policy"]


def test_unknown_incident_is_a_friendly_404():
    response = web(MemoryIncidentStore()).get("/incidents/inc-nope", headers=BROWSER)
    assert response.status_code == 404 and "not found" in response.text and "<h1>" in response.text


def test_status_names_what_is_broken():
    body = web(MemoryIncidentStore()).get("/status")
    assert body.status_code == 503                                # backends are offline in unit tests
    checks = body.json()["checks"]
    assert checks["metrics"].startswith("error") and checks["logs"].startswith("error")
    assert checks["database"] == "ok" and checks["fix_service"].startswith("ok")


# --------------------------------------------------------------------------- #
# The fix service
# --------------------------------------------------------------------------- #
def test_the_fix_service_applies_an_approved_fix_once(settings):  # noqa: F811
    client = fix_client(waiting_incident())
    first = client.post("/actions", json=ROLLBACK)
    assert first.json()["status"] == "ok" and payment_failure(settings) == "off"
    assert client.post("/actions", json=ROLLBACK).json()["error"]["type"] == "already_applied"


@pytest.mark.parametrize("record, body, code", [
    (None, ROLLBACK, 404),
    (waiting_incident(status="awaiting_approval", decision=None), ROLLBACK, 409),     # nobody approved
    (waiting_incident(status="rejected", decision={"approved": False}), ROLLBACK, 409),
    (waiting_incident(status="fix_applied"), ROLLBACK, 409),                          # over: no replay
    (waiting_incident(), {**ROLLBACK, "service": "cart"}, 409),                       # not what was approved
    (waiting_incident(), {**ROLLBACK, "tool": "restart_service"}, 409),
    (waiting_incident(), {**ROLLBACK, "tool": "rm -rf"}, 400),
    (waiting_incident(), {"incident_id": "inc-1"}, 422),
])
def test_the_fix_service_refuses_everything_else(settings, record, body, code):  # noqa: F811
    assert fix_client(record).post("/actions", json=body).status_code == code
    assert payment_failure(settings) == "50%"


def test_the_fix_service_needs_the_token(settings):  # noqa: F811
    client = fix_client(waiting_incident(), token="wrong")
    assert client.post("/actions", json=ROLLBACK).status_code == 401 and client.get("/health").status_code == 401
    assert payment_failure(settings) == "50%"
    assert fix_client().get("/health").json() == {"status": "ok", "settings_found": True}
    with pytest.raises(RuntimeError, match="at least 32"):
        fixes.create_app(token="short", store=MemoryIncidentStore())


# --------------------------------------------------------------------------- #
# The detector's side
# --------------------------------------------------------------------------- #
def alert_client(handler):
    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


def test_the_detector_signs_its_alert_with_google():
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.host == "metadata.google.internal":
            return httpx.Response(200, text="id-token\n")
        return httpx.Response(200, json={"incident_id": "inc-9", "status": "awaiting_approval", "root_cause": "payment",
                                         "failure_type": "errors"})
    line = send_alert("https://copilot.run.app/", "checkout errors", make_client=alert_client(handler))
    assert "inc-9: awaiting_approval, root cause payment" in line and "copilot.run.app/incidents/inc-9" in line
    assert seen[0].url.params["audience"] == "https://copilot.run.app" and seen[0].headers["metadata-flavor"] == "Google"
    assert seen[1].headers["authorization"] == "Bearer id-token" and json.loads(seen[1].content) == \
        {"alert": "checkout errors"}


def test_a_local_test_sends_no_token_and_problems_never_stop_the_watcher():
    def busy(request):
        assert request.url.host == "localhost" and "authorization" not in request.headers
        return httpx.Response(409, json={"message": "busy"})
    assert "HTTP 409" in send_alert("http://localhost:8000", "x", make_client=alert_client(busy))

    def down(request):
        raise httpx.ConnectError("no route")
    assert "could not be used" in send_alert("http://localhost:8000", "x", make_client=alert_client(down))
