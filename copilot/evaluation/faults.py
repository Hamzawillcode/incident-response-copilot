"""Switching faults on and off in the demo, for the evaluation only.

    injector = FaultInjector()          # snapshots the current settings file
    injector.inject(scenario)           # exactly this fault on, every other fault off
    injector.clean()                    # every fault off
    injector.restore()                  # put the file back as it was before the evaluation

Writes go through the same atomic write as the remediation tools: a rename that the demo's
container sees, with a modification time that always moves forward (D-207: flagd ignores a
file whose mtime did not change).

A written file is not proof that the shop changed. On 20 December flagd lost its watch on the
file during one write and ignored every later change, so a fault stayed on through the next
scenario (D-613). ``confirm`` therefore asks flagd itself, through its OFREP API, whether it
serves what the file says, and stops the evaluation if it does not. Only the harness uses this:
the agents never see the fault settings.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from copilot.actions.remediation import atomic_write, healthy_setting, settings_path
from copilot.evaluation.scenarios import Scenario
from copilot.tools import filters

__all__ = ["FAULT_FLAGS", "FaultInjector", "FlagServiceOutOfSync", "flag_service_check", "make_flag_check"]

#: Every setting that injects a fault. emitRawPii only changes what is logged, so it is left alone.
FAULT_FLAGS = tuple(k for k in filters.FLAG_KEYS if k != "emitRawPii")


class FlagServiceOutOfSync(RuntimeError):
    """flagd does not serve what the settings file says: the shop is not in the state being measured."""


class FaultInjector:
    def __init__(self, path: str | Path | None = None, *, confirm: Callable[[dict[str, Any]], None] | None = None):
        self.path = Path(path) if path else settings_path()
        if not self.path.is_file():
            raise FileNotFoundError(f"settings file not found: {self.path}")
        self.original = self.path.read_text(encoding="utf-8")
        self.confirm = confirm

    def _load(self) -> dict[str, Any]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _write(self, data: dict[str, Any]) -> None:
        atomic_write(self.path, json.dumps(data, indent=2) + "\n")
        if self.confirm is not None:
            self.confirm(data)

    @staticmethod
    def _cleaned(data: dict[str, Any]) -> tuple[dict[str, Any], int]:
        data = copy.deepcopy(data)
        changed = 0
        for key in FAULT_FLAGS:
            setting = data.get("flags", {}).get(key)
            if setting is None:
                continue
            healthy = healthy_setting(setting)
            if healthy != setting:
                data["flags"][key] = healthy
                changed += 1
        return data, changed

    def clean(self) -> int:
        """Every fault off. Returns how many settings had to change (0 = nothing written)."""
        data, changed = self._cleaned(self._load())
        if changed:
            self._write(data)
        return changed

    def inject(self, scenario: Scenario) -> None:
        """Exactly ``scenario``'s fault on (nothing for a no-fault scenario), every other fault off."""
        data, _ = self._cleaned(self._load())
        if scenario.flag is not None:
            setting = data["flags"][scenario.flag]
            if scenario.variant not in (setting.get("variants") or {}):
                raise ValueError(f"{scenario.id}: variant {scenario.variant!r} not defined for {scenario.flag}")
            setting["defaultVariant"] = scenario.variant
            if scenario.targeting is not None:
                setting["targeting"] = copy.deepcopy(scenario.targeting)
        self._write(data)

    def active_faults(self) -> list[str]:
        """Faults that are currently not in their healthy state."""
        flags = self._load().get("flags", {})
        return sorted(k for k in FAULT_FLAGS if k in flags and healthy_setting(flags[k]) != flags[k])

    def fingerprint(self) -> str:
        return hashlib.sha256(self.path.read_bytes()).hexdigest()

    def restore(self) -> None:
        """Put back the file exactly as it was when the injector was created.

        Runs in a ``finally``, so a flagd problem is reported instead of raised: an exception here
        would hide the one that stopped the evaluation.
        """
        if self.path.read_text(encoding="utf-8") != self.original:
            atomic_write(self.path, self.original)
        if self.confirm is not None:
            try:
                self.confirm(json.loads(self.original))
            except FlagServiceOutOfSync as exc:
                print(f"WARNING: settings file restored, but {exc}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- #
# Did the shop really change? Ask flagd.
# --------------------------------------------------------------------------- #
def make_flag_check(url: str, *, timeout_seconds: float = 45.0, poll_seconds: float = 1.0,
                    evaluate: Callable[[str], dict[str, str]] | None = None,
                    clock: Callable[[], float] = time.monotonic,
                    sleep: Callable[[float], None] = time.sleep) -> Callable[[dict[str, Any]], None]:
    """A ``confirm`` function: waits until flagd serves the file's variants, else FlagServiceOutOfSync.

    Settings with a targeting rule are skipped: their variant depends on the request (for example
    the product ID), so a request without context cannot check them.
    """
    evaluate = evaluate or served_variants

    def confirm(data: dict[str, Any]) -> None:
        flags = data.get("flags", {})
        expected = {k: v.get("defaultVariant") for k, v in flags.items() if k in FAULT_FLAGS and "targeting" not in v}
        deadline = clock() + timeout_seconds
        while True:
            try:
                served = evaluate(url)
                wrong = {k: (served.get(k), want) for k, want in expected.items() if served.get(k) != want}
                problem = (", ".join(f"{k} serves {got!r}, file says {want!r}" for k, (got, want) in sorted(wrong.items()))
                           if wrong else "")
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                problem = f"flagd could not be asked ({type(exc).__name__})"
            if not problem:
                return
            if clock() >= deadline:
                raise FlagServiceOutOfSync(f"flagd did not apply the settings file within {timeout_seconds:g} s: "
                                           f"{problem}. Run `docker restart flagd`, then resume the evaluation.")
            sleep(poll_seconds)

    return confirm


def served_variants(url: str) -> dict[str, str]:
    """{setting: variant} as flagd serves them now (OFREP bulk evaluation, no request context)."""
    response = httpx.post(f"{url.rstrip('/')}/ofrep/v1/evaluate/flags", json={"context": {"targetingKey": "harness"}},
                          timeout=5, trust_env=False)
    response.raise_for_status()
    return {f["key"]: f.get("variant") for f in response.json()["flags"]}


def flag_service_check() -> Callable[[dict[str, Any]], None] | None:
    """The check for the local demo, or None (with a warning) when flagd's OFREP port cannot be found.

    ``EVAL_FLAGD_OFREP_URL`` overrides the address. Otherwise the demo publishes OFREP (8016) on a
    random host port, which ``docker port`` reveals.
    """
    url = os.environ.get("EVAL_FLAGD_OFREP_URL", "").strip()
    if not url and shutil.which("docker"):
        try:
            out = subprocess.run(["docker", "port", "flagd", "8016/tcp"], capture_output=True, text=True, timeout=10,
                                 check=False).stdout.split()
        except subprocess.TimeoutExpired:
            out = []
        if out:
            url = "http://127.0.0.1:" + out[0].rsplit(":", 1)[1]
    if not url:
        print("WARNING: flagd's OFREP port was not found, so changes to the shop cannot be confirmed "
              "(set EVAL_FLAGD_OFREP_URL).", file=sys.stderr, flush=True)
        return None
    return make_flag_check(url)
