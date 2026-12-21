"""The web service's pages: plain HTML, no JavaScript, no template engine.

Incident records contain text from logs and from the model, so nothing in them is trusted:
every value goes through ``html.escape`` (the ``_e`` helper), and the Content-Security-Policy
set in service.app blocks scripts even if one slipped through.
"""

from __future__ import annotations

from html import escape
from typing import Any

from copilot.state import IncidentRecord, result_message

__all__ = ["incident_page", "list_page", "message_page"]

STATUS_TEXT = {
    "investigating": "Investigating", "awaiting_approval": "Waiting for your decision", "approved": "Applying the fix",
    "rejected": "Fix rejected", "fix_applied": "Fix applied, recovery not checked yet", "resolved": "Resolved",
    "no_incident": "No incident", "needs_human": "Needs a person", "failed": "Failed",
}
TONE = {"awaiting_approval": "warn", "investigating": "info", "approved": "info", "fix_applied": "info",
        "resolved": "good", "no_incident": "good", "failed": "bad", "needs_human": "warn", "rejected": "muted"}

CSS = """
:root { color-scheme: light dark; --bg:#f7f7f5; --card:#fff; --ink:#1d1d1b; --soft:#65645f; --line:#deddd7;
  --accent:#1f5fbf; --good:#1c7a43; --warn:#9a5b00; --bad:#b3261e; }
@media (prefers-color-scheme: dark) { :root { --bg:#161615; --card:#20201e; --ink:#eeede8; --soft:#a5a49d;
  --line:#3a3936; --accent:#8ab4f8; --good:#6fce95; --warn:#f0b35a; --bad:#f2928b; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink); font:16px/1.5 system-ui, sans-serif; }
main { max-width: 900px; margin: 0 auto; padding: 24px 16px 64px; }
h1 { font-size: 1.5rem; margin: 8px 0; } h2 { font-size: 1.1rem; margin: 0 0 8px; }
a { color: var(--accent); } .soft { color: var(--soft); }
.card { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:16px; margin:16px 0; }
.scroll { overflow-x:auto; } table { border-collapse:collapse; width:100%; }
th, td { text-align:left; padding:8px 12px 8px 0; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--soft); font-weight:600; } li, dd, td, p { overflow-wrap:anywhere; }
dl { display:grid; grid-template-columns: max-content 1fr; gap:4px 16px; margin:0; } dt { color:var(--soft); } dd { margin:0; }
.status { font-weight:600; } .good { color:var(--good); } .warn { color:var(--warn); } .bad { color:var(--bad); }
.info { color:var(--accent); } .muted { color:var(--soft); }
textarea, input { width:100%; font:inherit; padding:8px; border:1px solid var(--line); border-radius:6px;
  background:var(--bg); color:var(--ink); } label { display:block; margin:8px 0 4px; }
button { font:inherit; font-weight:600; min-height:44px; padding:8px 18px; margin:12px 8px 0 0; border-radius:6px;
  border:1px solid var(--line); background:var(--card); color:var(--ink); cursor:pointer; }
button.primary { background:var(--accent); border-color:var(--accent); color:var(--card); }
pre { white-space:pre-wrap; overflow-wrap:anywhere; }
"""


def _e(value: Any) -> str:
    return escape("" if value is None else str(value), quote=True)


def _page(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{_e(title)}</title>'
            f"<style>{CSS}</style></head><body><main>{body}</main></body></html>")


def _status(status: str) -> str:
    return f'<span class="status {TONE.get(status, "muted")}">{_e(STATUS_TEXT.get(status, status))}</span>'


def _card(title: str, body: str) -> str:
    return f'<section class="card"><h2>{_e(title)}</h2>{body}</section>' if body else ""


def _items(values: list[Any] | None) -> str:
    return f"<ul>{''.join(f'<li>{_e(v)}</li>' for v in values)}</ul>" if values else ""


def list_page(records: list[IncidentRecord], *, user: str, default_alert: str) -> str:
    rows = "".join(
        f'<tr><td><a href="/incidents/{_e(r.id)}">{_e(r.id)}</a><br><span class="soft">'
        f'{_e(r.created_at[:16].replace("T", " "))} UTC</span></td><td>{_status(r.status)}</td>'
        f"<td>{_e((r.diagnosis or {}).get('root_cause_service') or '-')}</td>"
        f"<td>{_e((r.diagnosis or {}).get('failure_type') or '-')}</td></tr>" for r in records)
    table = (f'<div class="scroll"><table><thead><tr><th>Incident</th><th>Status</th><th>Root cause</th><th>Type</th>'
             f"</tr></thead><tbody>{rows}</tbody></table></div>" if rows else "<p>No incidents yet.</p>")
    form = (f'<form method="post" action="/investigate"><label for="alert">What is wrong?</label>'
            f'<textarea id="alert" name="alert" rows="3" maxlength="2000" required>{_e(default_alert)}</textarea>'
            f'<button class="primary">Investigate</button>'
            f'<p class="soft">Takes a few minutes. The page opens when the agents have finished.</p></form>')
    return _page("Incident copilot", f'<h1>Incident copilot</h1><p class="soft">Signed in as {_e(user)}</p>'
                 + _card("Incidents", table) + _card("Start an investigation", form))


def incident_page(r: IncidentRecord) -> str:
    d, proposal = r.diagnosis or {}, r.proposal or {}
    parts = [f'<p><a href="/">All incidents</a></p><h1>{_e(r.id)}</h1><p>{_status(r.status)}</p>']
    if r.status == "awaiting_approval":
        parts.append(_decision_form(r))
    if r.status == "fix_applied":
        parts.append(_card("Did it work?", f'<form method="post" action="/incidents/{_e(r.id)}/verify"><p>Error ratios '
                           "are averaged over 5 minutes, so wait about 5 minutes after the fix.</p>"
                           '<button class="primary">Check recovery</button></form>'))
    if d:
        facts = [("Root cause", d.get("root_cause_service")), ("Type", d.get("failure_type")),
                 ("Confidence", d.get("confidence")), ("Also affected", ", ".join(d.get("affected_services") or [])),
                 ("Other possible causes", ", ".join(d.get("alternative_causes") or []))]
        parts.append(_card("Diagnosis", f"<p>{_e(d.get('summary'))}</p><dl>" + "".join(
            f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in facts if v) + "</dl>"))
        parts.append(_card("Evidence", _items([f"{e.get('kind')}: {e.get('detail')}" for e in d.get("evidence") or []])))
    parts.append(_card("Review", _items([_review_line(x) for x in r.reviews])))
    if proposal and r.status != "awaiting_approval":
        parts.append(_card("Proposed fix", _proposal(proposal)))
    if r.decision:
        verb = "Approved" if r.decision.get("approved") else "Rejected"
        note = f" Note: {r.decision['note']}" if r.decision.get("note") else ""
        result = f"<p>Result: {_e(result_message(r.action_result))}</p>" if r.action_result else ""
        check = f"<p>Recovery check: {_e(r.verification.get('message'))}</p>" if r.verification else ""
        parts.append(_card("Decision", f"<p>{_e(verb)} by {_e(r.decision.get('by'))} at {_e(r.decision.get('at'))}."
                                       f"{_e(note)}</p>{result}{check}"))
        if r.decision.get("approved"):
            parts.append(f'<p><a href="/incidents/{_e(r.id)}/postmortem">Postmortem draft</a></p>')
    parts.append(_card("Alert", f"<p>{_e(r.alert)}</p>"))
    parts.append(_card("Timeline (UTC)", _items(
        [f"{t.get('at', '')[11:19]}  {t.get('event')}{': ' + t['detail'] if t.get('detail') else ''}" for t in r.timeline])))
    t = r.totals()
    parts.append(_card("Effort", f"<p>{t['llm_calls']} model calls, {t['tool_calls']} tool calls, {t['tokens']:,} tokens, "
                                 f"{t['latency_seconds']:.0f} seconds.</p>"))
    parts.append(_card("Errors", _items(r.errors)))
    return _page(r.id, "".join(parts))


def message_page(title: str, text: str, *, back: str = "/") -> str:
    return _page(title, f'<h1>{_e(title)}</h1><p>{_e(text)}</p><p><a href="{_e(back)}">Back</a></p>')


def _proposal(proposal: dict[str, Any]) -> str:
    args = proposal.get("args") or {}
    action = {"rollback_config": "Roll back the configuration of", "restart_service": "Restart"}.get(
        proposal.get("tool", ""), proposal.get("tool"))
    return f"<p><strong>{_e(action)} {_e(args.get('service'))}</strong></p><p>{_e(args.get('reason'))}</p>"


def _decision_form(r: IncidentRecord) -> str:
    return _card("Your decision", f"""{_proposal(r.proposal or {})}<p class="soft">Nothing has been changed yet.</p>
<form method="post" action="/incidents/{_e(r.id)}/decision"><label for="note">Note (optional)</label>
<input id="note" name="note" maxlength="500"><button class="primary" name="decision" value="approve">Approve the fix</button>
<button name="decision" value="reject">Reject</button></form>""")


def _review_line(review: dict[str, Any]) -> str:
    g = review.get("grounding") or {}
    hard = g.get("hard_failures") or []
    return (f"Round {review.get('round')}: {review.get('verdict')}, {g.get('evidence_anchored')} of "
            f"{g.get('evidence_total')} evidence items found in the data" + (f". Problems: {'; '.join(hard)}" if hard else ""))
