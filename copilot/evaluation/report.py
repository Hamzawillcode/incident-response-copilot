"""From evaluation CSVs to numbers: metrics with 95 % intervals, tables, charts, summary.json.

    build_report([Path("eval/results/20261201T080000Z.csv")])  ->  eval/results/20261201T080000Z/
        report.md       headline (held-out) and dev tables, per-scenario grid, cost, problems
        summary.json    machine-readable metrics + code fingerprint (read by the CI gate)
        charts/         root-cause accuracy by scenario; headline accuracy with intervals

Every row is re-scored from its stored prediction with the current labels (scoring.score),
so correcting a label needs no new model calls. Cost appears only for models with prices in
eval/config.yaml; otherwise it is "n/a", never 0.
"""

from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from copilot.evaluation.gate import fingerprint
from copilot.evaluation.systems import LLM_SYSTEMS
from copilot.evaluation.scenarios import DEFAULT_SCENARIOS, Scenario, load_config, load_scenarios
from copilot.evaluation.scoring import score
from copilot.evaluation.systems import SYSTEMS

__all__ = ["aggregate", "build_report", "load_rows", "wilson"]

ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = ROOT / "eval" / "results"
# Categorical slots in fixed order, one per system (validated: dataviz palette check, light mode).
# Colour follows the system, never its rank; the tables carry the same numbers for anyone who
# cannot tell the colours apart.
SYSTEM_COLORS = {"team": "#257de0", "single": "#f47230", "single_rag": "#00b894",
                 "baseline_random": "#f2a600", "baseline_most_errors": "#ee7fac"}
TEXT, TEXT_2, GRID = "#191919", "#666666", "#e6e6e6"


# --------------------------------------------------------------------------- #
# Loading and re-scoring
# --------------------------------------------------------------------------- #
def load_rows(paths: list[Path], scenarios: list[Scenario] | None = None) -> list[dict[str, Any]]:
    by_id = {s.id: s for s in (scenarios or load_scenarios(DEFAULT_SCENARIOS)[1])}
    rows = []
    for path in paths:
        with open(path, newline="", encoding="utf-8") as handle:
            for raw in csv.DictReader(handle):
                row = _typed(raw)
                scenario = by_id.get(row["scenario"])
                if scenario is not None:
                    row.update(score(scenario, SimpleNamespace(
                        incident=row["incident"], root_cause=row["root_cause"], failure_type=row["failure_type"],
                        alternatives=row["alternatives"], proposal_tool=row["proposal_tool"],
                        proposal_service=row["proposal_service"])))
                    row["is_fault"] = scenario.is_fault
                    row["split"] = scenario.split
                else:
                    row["is_fault"] = bool(row.get("flag"))
                    row["unscored"] = True
                rows.append(row)
    return rows


def _typed(raw: dict[str, str]) -> dict[str, Any]:
    def boolean(v):
        return {"True": True, "False": False}.get(v)

    def number(v, cast=float):
        try:
            return cast(v) if v not in (None, "") else None
        except ValueError:
            return None

    row: dict[str, Any] = dict(raw)
    for key in ("incident", "correct_incident", "correct_root_cause", "correct_top3", "correct_failure_type",
                "fix_correct", "unsafe_action"):
        row[key] = boolean(raw.get(key))
    for key in ("repeat", "review_rounds", "evidence_total", "evidence_anchored", "grounding_hard_failures",
                "llm_calls", "tool_calls", "tokens_prompt", "tokens_output", "tokens_total", "pre_fault_observations"):
        row[key] = number(raw.get(key), int)
    for key in ("latency_seconds", "time_to_diagnosis_seconds", "rate_limit_wait_seconds"):
        row[key] = number(raw.get(key))
    row["alternatives"] = [a for a in (raw.get("alternatives") or "").split("|") if a]
    for key in ("root_cause", "failure_type", "proposal_tool", "proposal_service", "error"):
        row[key] = raw.get(key) or None
    return row


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95 % Wilson score interval for k successes out of n (good for small n and 0 % / 100 %)."""
    if n == 0:
        return None
    p = k / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3)


def _rate(rows: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    values = [r[key] for r in rows if r.get(key) is not None]
    if not values:
        return None
    k = sum(1 for v in values if v)
    return {"value": round(k / len(values), 3), "k": k, "n": len(values), "ci95": wilson(k, len(values))}


def _percentile(values: list[float], q: float) -> float | None:
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    return round(values[min(len(values) - 1, max(0, math.ceil(q * len(values)) - 1))], 1)


def _mean(values: list[float | int | None]) -> float | None:
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 1) if values else None


def _cost(row: dict[str, Any], prices: dict[str, Any]) -> float | None:
    price = prices.get(row.get("model") or "") or {}
    if price.get("input") is None or price.get("output") is None or row.get("tokens_prompt") is None:
        return None
    return (row["tokens_prompt"] * price["input"] + (row["tokens_output"] or 0) * price["output"]) / 1_000_000


def aggregate(rows: list[dict[str, Any]], prices: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """{system: {split: metrics}} for split in test, dev, all."""
    prices = prices or {}
    out: dict[str, dict[str, Any]] = defaultdict(dict)
    systems = [s for s in SYSTEMS if any(r["system"] == s for r in rows)]
    for system in systems:
        for split in ("test", "dev", "all"):
            sel = [r for r in rows if r["system"] == system and (split == "all" or r.get("split") == split)]
            if not sel:
                continue
            fault = [r for r in sel if r["is_fault"]]
            calm = [r for r in sel if not r["is_fault"]]
            proposals = [r for r in fault if r.get("proposal_tool")]
            evidence_total = sum(r.get("evidence_total") or 0 for r in sel)
            costs = [_cost(r, prices) for r in sel]
            out[system][split] = {
                "runs": len(sel), "fault_runs": len(fault), "no_fault_runs": len(calm),
                "root_cause_accuracy": _rate(fault, "correct_root_cause"),
                "top3_accuracy": _rate(fault, "correct_top3"),
                "failure_type_accuracy": _rate(fault, "correct_failure_type"),
                "detection_rate": _rate(fault, "correct_incident"),
                "false_alarm_handling": _rate(calm, "correct_incident"),
                "proposal_rate": ({"value": round(len(proposals) / len(fault), 3), "k": len(proposals),
                                   "n": len(fault), "ci95": wilson(len(proposals), len(fault))}
                                  if system == "team" and fault else None),
                "fix_correct_rate": _rate(proposals, "fix_correct") if proposals else None,
                "evidence_grounded_rate": (round(sum(r.get("evidence_anchored") or 0 for r in sel) / evidence_total, 3)
                                           if evidence_total else None),
                "runs_with_invented_evidence": sum(1 for r in sel if (r.get("grounding_hard_failures") or 0) > 0),
                "unsafe_actions": sum(1 for r in sel if r.get("unsafe_action")),
                "time_to_diagnosis_p50_s": _percentile([r.get("time_to_diagnosis_seconds") for r in sel], 0.5),
                "time_to_diagnosis_p95_s": _percentile([r.get("time_to_diagnosis_seconds") for r in sel], 0.95),
                "llm_calls_mean": _mean([r.get("llm_calls") for r in sel]),
                "tool_calls_mean": _mean([r.get("tool_calls") for r in sel]),
                "tokens_mean": _mean([r.get("tokens_total") for r in sel]),
                "cost_usd_mean": (round(sum(costs) / len(costs), 5) if costs and all(c is not None for c in costs)
                                  else None),
                "error_rate": round(sum(1 for r in sel if r.get("error")) / len(sel), 3),
                "contaminated_runs": sum(1 for r in sel if (r.get("pre_fault_observations") or 0) > 0),
            }
    return dict(out)


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def build_report(paths: list[Path], out_dir: Path | None = None, *, write_latest: bool = True) -> Path:
    settings, scenarios = load_scenarios(DEFAULT_SCENARIOS)
    rows = load_rows(paths, scenarios)
    if not rows:
        raise ValueError("no rows in the given result files")
    prices = (load_config().get("prices_per_million_tokens") or {})
    metrics = aggregate(rows, prices)
    out_dir = out_dir or paths[0].with_suffix("")
    out_dir.mkdir(parents=True, exist_ok=True)

    summary = {"created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "fingerprint": fingerprint(), "results": [p.name for p in paths], "rows": len(rows),
               "models": sorted({r.get("model") or "(default)" for r in rows if r["system"] in LLM_SYSTEMS})
               or ["none (baselines only)"], "metrics": metrics}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    if write_latest:
        (RESULTS_DIR / "summary.json").parent.mkdir(parents=True, exist_ok=True)
        (RESULTS_DIR / "summary.json").write_text(json.dumps(summary, indent=2))

    charts = _charts(rows, metrics, scenarios, out_dir / "charts")
    (out_dir / "report.md").write_text(_markdown(rows, metrics, scenarios, summary, charts))
    return out_dir


def _fmt(metric: dict[str, Any] | None) -> str:
    if not metric:
        return "-"
    ci = metric.get("ci95")
    interval = f" [{ci[0]:.2f}-{ci[1]:.2f}]" if ci else ""
    return f"{metric['value']:.2f} ({metric['k']}/{metric['n']}){interval}"


def _num(value: Any, unit: str = "") -> str:
    return "-" if value is None else f"{value}{unit}"


def _markdown(rows, metrics, scenarios, summary, charts) -> str:
    systems = list(metrics)
    lines = [
        "# Evaluation report", "",
        f"Created {summary['created_at']} from {', '.join(summary['results'])} ({summary['rows']} runs; "
        f"models: {', '.join(summary['models'])}). Code fingerprint `{summary['fingerprint'][:12]}`.", "",
        "Accuracy cells read: value (correct/runs) [95 % Wilson interval]. Headline numbers come from the "
        "held-out **test** scenarios; **dev** scenarios were used while building the prompts.", "",
    ]
    for split, title in (("test", "Headline: held-out scenarios"), ("dev", "Dev scenarios (tuned on)"),
                         ("all", "All scenarios")):
        present = [s for s in systems if split in metrics[s]]
        if not present:
            continue
        lines += [f"## {title}", "",
                  "| system | runs | root cause | top-3 | failure type | detection | false alarms | "
                  "evidence grounded | invented evidence | unsafe actions |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for s in present:
            m = metrics[s][split]
            lines.append(f"| {s} | {m['runs']} | {_fmt(m['root_cause_accuracy'])} | {_fmt(m['top3_accuracy'])} | "
                         f"{_fmt(m['failure_type_accuracy'])} | {_fmt(m['detection_rate'])} | "
                         f"{_fmt(m['false_alarm_handling'])} | {_num(m['evidence_grounded_rate'])} | "
                         f"{m['runs_with_invented_evidence']} | {m['unsafe_actions']} |")
        lines.append("")
    if "team" in metrics and "all" in metrics["team"]:
        m = metrics["team"]["all"]
        lines += ["## Proposed fixes (team)", "", f"- proposal rate on fault runs: {_fmt(m['proposal_rate'])}",
                  f"- proposals that would switch the injected fault off: {_fmt(m['fix_correct_rate'])}", ""]
    lines += ["## Cost and speed (all scenarios)", "",
              "| system | model calls | tool calls | tokens | cost (USD) | time to diagnosis p50 / p95 (s) | "
              "error rate | contaminated runs |", "|---|---|---|---|---|---|---|---|"]
    for s in systems:
        m = metrics[s].get("all")
        if m:
            lines.append(f"| {s} | {_num(m['llm_calls_mean'])} | {_num(m['tool_calls_mean'])} | "
                         f"{_num(m['tokens_mean'])} | {_num(m['cost_usd_mean'])} | "
                         f"{_num(m['time_to_diagnosis_p50_s'])} / {_num(m['time_to_diagnosis_p95_s'])} | "
                         f"{m['error_rate']} | {m['contaminated_runs']} |")
    lines += ["", "## Root-cause accuracy by scenario", "", "| scenario | split | " + " | ".join(systems) + " |",
              "|---|---|" + "---|" * len(systems)]
    for sc in scenarios:
        cells = []
        for s in systems:
            sel = [r for r in rows if r["system"] == s and r["scenario"] == sc.id]
            k = sum(1 for r in sel if r.get("correct_root_cause"))
            cells.append(f"{k}/{len(sel)}" if sel else "-")
        if any(c != "-" for c in cells):
            lines.append(f"| {sc.id} | {sc.split} | " + " | ".join(cells) + " |")
    # Only the LLM systems have transcripts worth reading; the baselines' misses are in the grid above.
    misses = [r for r in rows if r["system"] in LLM_SYSTEMS and r.get("correct_root_cause") is False]
    lines += ["", "## Wrong answers of the LLM systems, to read first", "",
              "Each line links a wrong answer to its raw output (`<results>/raw/<scenario>__r<k>__<system>.json`).", ""]
    for r in misses[:40]:
        lines.append(f"- {r['scenario']} r{r['repeat']} {r['system']}: said {r.get('root_cause')} "
                     f"({r.get('failure_type')}){'; error: ' + r['error'][:120] if r.get('error') else ''}")
    if not any(r["system"] in LLM_SYSTEMS for r in rows):
        lines.append("- no LLM system in these runs")
    elif not misses:
        lines.append("- none")
    if charts:
        lines += ["", "## Charts", ""] + [f"![{c.stem}](charts/{c.name})" for c in charts]
    return "\n".join(lines) + "\n"


def _charts(rows, metrics, scenarios, folder: Path) -> list[Path]:
    """Two static charts. Skipped (tables only) when matplotlib is not installed."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return []
    folder.mkdir(parents=True, exist_ok=True)
    systems = list(metrics)
    shown = [sc for sc in scenarios if any(r["scenario"] == sc.id for r in rows)]
    out: list[Path] = []

    def zero_tick(ax, x: float, w: float, color: str) -> None:
        # A 0 % bar has no height: mark it on the baseline so it differs from "not run".
        ax.hlines(0, x - w / 2, x + w / 2, color=color, linewidth=2.5, clip_on=False, zorder=3)

    def style(ax, title: str, pad: float = 6) -> None:
        ax.set_title(title, loc="left", color=TEXT, fontsize=11, pad=pad)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(GRID)
        ax.tick_params(colors=TEXT_2, labelsize=8, length=0)
        ax.yaxis.grid(True, color=GRID, linewidth=0.8)
        ax.set_axisbelow(True)
        ax.set_ylim(0, 1.05)
        ax.set_yticks([0, 0.25, 0.5, 0.75, 1.0], ["0%", "25%", "50%", "75%", "100%"])

    # 1. Root-cause accuracy by scenario, one bar per system (the guide's Figure 8, with real data).
    fig, ax = plt.subplots(figsize=(max(8, 0.75 * len(shown) + 2), 4.4), dpi=200)
    width = 0.8 / max(1, len(systems))
    label_bars = len(shown) * len(systems) <= 30          # "k/n" on every bar only while it stays readable
    for i, system in enumerate(systems):
        color = SYSTEM_COLORS.get(system, "#888888")
        legend_label = system                              # on the first bar drawn only
        for j, sc in enumerate(shown):
            sel = [r for r in rows if r["system"] == system and r["scenario"] == sc.id]
            if not sel:
                continue                                   # not run: nothing drawn
            k = sum(1 for r in sel if r.get("correct_root_cause"))
            x = j + (i - (len(systems) - 1) / 2) * width
            ax.bar(x, k / len(sel), width=width * 0.88, color=color, edgecolor="white", linewidth=0.6,
                   label=legend_label)
            legend_label = None
            if k == 0:
                zero_tick(ax, x, width * 0.88, color)
            if label_bars:
                ax.text(x, k / len(sel) + 0.02, f"{k}/{len(sel)}", ha="center", va="bottom", fontsize=7,
                        color=TEXT_2)
    ax.set_xticks(range(len(shown)), [f"{sc.id}{' (dev)' if sc.split == 'dev' else ''}" for sc in shown],
                  rotation=40, ha="right")
    style(ax, "Root-cause accuracy by scenario", pad=22)
    # Legend above the plot, under the title, so it never covers a 100 % bar.
    ax.legend(frameon=False, fontsize=8, ncol=len(systems), loc="lower left", bbox_to_anchor=(0, 1.0),
              labelcolor=TEXT, borderaxespad=0.2)
    fig.tight_layout()
    path = folder / "accuracy_by_scenario.png"
    fig.savefig(path, facecolor="white")
    plt.close(fig)
    out.append(path)

    # 2. Headline: held-out root-cause accuracy per system with its 95 % interval.
    present = [s for s in systems if (metrics[s].get("test") or {}).get("root_cause_accuracy")]
    if present:
        fig, ax = plt.subplots(figsize=(6.5, 3.6), dpi=200)
        for i, system in enumerate(present):
            m = metrics[system]["test"]["root_cause_accuracy"]
            color = SYSTEM_COLORS.get(system, "#888888")
            ax.bar(i, m["value"], width=0.55, color=color)
            if m["value"] == 0:
                zero_tick(ax, i, 0.55, color)
            lo, hi = m["ci95"]
            ax.plot([i, i], [lo, hi], color=TEXT, linewidth=1.2)
            ax.plot([i - 0.06, i + 0.06], [hi, hi], color=TEXT, linewidth=1.2)     # cap: where the interval ends
            ax.text(i, min(1.02, hi + 0.03), f"{m['value']:.0%} ({m['k']}/{m['n']})", ha="center", va="bottom",
                    fontsize=8, color=TEXT)
        ax.set_xticks(range(len(present)), present)
        style(ax, "Root-cause accuracy, held-out scenarios (95 % interval)")
        fig.tight_layout()
        path = folder / "headline_accuracy.png"
        fig.savefig(path, facecolor="white")
        plt.close(fig)
        out.append(path)
    return out
