"""Is one answer right? Pure functions from (scenario labels, prediction) to correctness.

The report re-scores every row from its stored prediction with the *current* labels, so a
label correction never needs a re-run (and never costs model calls).

Definitions (every one is a yes/no per run; the report averages them):

* correct_incident     fault -> said "incident"; no fault -> said "no incident"
* correct_root_cause   the named service is one of the scenario's acceptable root causes
                       (for no fault: answered "none" and "no incident")
* correct_top3         the root cause or one of the first two alternatives is acceptable
* correct_failure_type the failure type is one of the acceptable types
* fix_correct          (team only) the proposed action would switch the injected fault off:
                       rollback_config(service) whose settings include the injected one.
                       None when nothing was proposed or there was no fault.
"""

from __future__ import annotations

import re
from typing import Any

from copilot.actions.remediation import settings_for_service
from copilot.evaluation.scenarios import Scenario

__all__ = ["normalize_service", "score"]

_ALIASES = {
    "valkey": "valkey-cart", "redis": "valkey-cart", "cart-store": "valkey-cart",
    "productcatalog": "product-catalog", "frontendproxy": "frontend-proxy", "envoy": "frontend-proxy",
    "frauddetection": "fraud-detection", "imageprovider": "image-provider", "loadgenerator": "load-generator",
    "postgres": "astronomy-db", "postgresql": "astronomy-db", "no-incident": "none", "": "none",
}


def normalize_service(name: Any) -> str:
    """'Product Catalog' / 'product_catalog' / 'productcatalog' -> 'product-catalog'."""
    text = re.sub(r"[\s_]+", "-", str(name or "").strip().lower())
    text = text.removeprefix("oteldemo.").removesuffix("-service").removesuffix("service")
    return _ALIASES.get(text, _ALIASES.get(text.replace("-", ""), text))


def score(scenario: Scenario, prediction: Any) -> dict[str, Any]:
    """``prediction`` has incident, root_cause, failure_type, alternatives, proposal_tool, proposal_service."""
    incident = getattr(prediction, "incident", None)
    root = normalize_service(getattr(prediction, "root_cause", None))
    alternatives = [normalize_service(a) for a in (getattr(prediction, "alternatives", None) or [])][:2]
    failure_type = getattr(prediction, "failure_type", None)
    expected = set(scenario.expected_root_causes)
    answered = incident is not None

    correct_incident = answered and incident is scenario.expected_incident
    if scenario.is_fault:
        correct_root = answered and root in expected
        correct_top3 = answered and any(c in expected for c in [root, *alternatives])
    else:
        correct_root = correct_top3 = answered and incident is False and root == "none"
    correct_type = answered and failure_type in scenario.expected_failure_types

    fix_correct = None
    tool = getattr(prediction, "proposal_tool", None)
    if scenario.is_fault and tool:
        service = normalize_service(getattr(prediction, "proposal_service", None))
        fix_correct = tool == "rollback_config" and scenario.flag in settings_for_service(service)
    return {"correct_incident": bool(correct_incident), "correct_root_cause": bool(correct_root),
            "correct_top3": bool(correct_top3), "correct_failure_type": bool(correct_type),
            "fix_correct": fix_correct}
