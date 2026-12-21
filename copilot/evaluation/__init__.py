"""Evaluation harness (Week 5): inject known faults, run each system, score it against the labels.

    scenarios.py   the dataset (eval/scenarios.yaml): faults, labels, dev/test split
    faults.py      FaultInjector: switch exactly one fault on in the demo, all others off, restore
    systems.py     the systems under test: the agent team, the single agent (with/without RAG),
                   and two baselines without an LLM
    scoring.py     correctness of one answer against one scenario's labels (a pure function)
    runner.py      scenario x repeat x system loop; one CSV row per run; resumable (daily quotas)
    report.py      metrics with 95 % intervals, tables, charts, summary.json
    gate.py        CI gate: results must be fresh (fingerprint) and not worse than the baseline

The command-line entry points are eval/run.py, eval/report.py and eval/gate.py.

Isolation: this package knows the fault-injection settings (it is the ground truth). The
read-only tools never import it (test), and nothing in it is shown to the agents.
"""
