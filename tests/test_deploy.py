"""The deployment script, checked through its own plan mode (no Google account, nothing is created)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("git") and (ROOT / ".git").exists()),
                                reason="needs bash, git and a git checkout")


@pytest.fixture(scope="module")
def plan() -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("PROJECT", "GOOGLE_API_KEY")}
    done = subprocess.run(["bash", "deploy/gcp/deploy.sh", "plan"], cwd=ROOT, env=env, capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


def position(plan: str, text: str) -> int:
    assert text in plan, f"missing step: {text}"
    return plan.index(text)


def test_the_plan_has_every_part_in_a_working_order(plan):
    steps = ["services enable", "secrets create", "service-accounts create", "networks create", "firewall-rules create",
             "instances create", "vm-setup.sh", "run deploy copilot", "run services add-iam-policy-binding",
             "--webhook"]
    positions = [position(plan, step) for step in steps]
    assert positions == sorted(positions)
    assert "Nothing was created" in plan


def test_nothing_is_open_to_the_public(plan):
    assert "--no-allow-unauthenticated" in plan and "allUsers" not in plan
    rules = re.findall(r"firewall-rules create .*", plan)
    assert len(rules) == 2 and "0.0.0.0/0" not in plan
    ssh, internal = rules
    assert "tcp:22 " in ssh and "35.235.240.0/20" in ssh              # Google's IAP range
    assert "10.10.0.0/24" in internal and "tcp:22" not in internal


def test_secrets_never_appear_in_a_command(plan):
    created = re.findall(r"secrets create \S+ .*", plan)
    assert len(created) == 3 and all("--data-file=-" in line for line in created)     # only through standard input
    assert "postgresql://" not in plan and not re.search(r"\bAIza|\b[0-9a-f]{48,}\b", plan)


def test_the_cloud_run_settings_point_to_the_vm(plan):
    deploy = next(line for line in plan.splitlines() if "run deploy copilot" in line)
    ip = re.search(r"--private-network-ip (\S+)", plan).group(1)
    for name in ("PROMETHEUS_URL", "OPENSEARCH_URL", "JAEGER_URL", "COPILOT_FIX_URL", "COPILOT_OTLP_ENDPOINT"):
        assert f"{name}=http://{ip}:" in deploy.replace("\\", ""), name
    for flag in ("--max-instances 1", "--min-instances 0", "--vpc-egress private-ranges-only", "--timeout 900"):
        assert flag in deploy


def test_every_port_the_service_uses_is_open_inside_the_network(plan):
    deploy = next(line for line in plan.splitlines() if "run deploy copilot" in line).replace("\\", "")
    allowed = set(re.findall(r"tcp:(\d+)", re.findall(r"firewall-rules create .*", plan)[1]))
    assert set(re.findall(r"=http://[\d.]+:(\d+)", deploy)) | {"5433"} == allowed      # 5433: Postgres, from a secret
