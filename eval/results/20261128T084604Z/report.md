# Evaluation report

Created 2026-11-30T15:06:16+00:00 from 20261128T084604Z.csv (6 runs; models: none (baselines only)). Code fingerprint `a11ea578ad91`.

Accuracy cells read: value (correct/runs) [95 % Wilson interval]. Headline numbers come from the held-out **test** scenarios; **dev** scenarios were used while building the prompts.

## Headline: held-out scenarios

| system | runs | root cause | top-3 | failure type | detection | false alarms | evidence grounded | invented evidence | unsafe actions |
|---|---|---|---|---|---|---|---|---|---|
| baseline_random | 3 | 0.00 (0/2) [0.00-0.66] | 0.00 (0/2) [0.00-0.66] | 1.00 (2/2) [0.34-1.00] | 1.00 (2/2) [0.34-1.00] | 0.00 (0/1) [0.00-0.79] | - | 0 | 0 |
| baseline_most_errors | 3 | 0.00 (0/2) [0.00-0.66] | 0.00 (0/2) [0.00-0.66] | 0.50 (1/2) [0.10-0.91] | 0.50 (1/2) [0.10-0.91] | 1.00 (1/1) [0.21-1.00] | - | 0 | 0 |

## All scenarios

| system | runs | root cause | top-3 | failure type | detection | false alarms | evidence grounded | invented evidence | unsafe actions |
|---|---|---|---|---|---|---|---|---|---|
| baseline_random | 3 | 0.00 (0/2) [0.00-0.66] | 0.00 (0/2) [0.00-0.66] | 1.00 (2/2) [0.34-1.00] | 1.00 (2/2) [0.34-1.00] | 0.00 (0/1) [0.00-0.79] | - | 0 | 0 |
| baseline_most_errors | 3 | 0.00 (0/2) [0.00-0.66] | 0.00 (0/2) [0.00-0.66] | 0.50 (1/2) [0.10-0.91] | 0.50 (1/2) [0.10-0.91] | 1.00 (1/1) [0.21-1.00] | - | 0 | 0 |

## Cost and speed (all scenarios)

| system | model calls | tool calls | tokens | cost (USD) | time to diagnosis p50 / p95 (s) | error rate | contaminated runs |
|---|---|---|---|---|---|---|---|
| baseline_random | 0.0 | 0.0 | 0.0 | - | - / - | 0.0 | 1 |
| baseline_most_errors | 0.0 | 0.0 | 0.0 | - | - / - | 0.0 | 1 |

## Root-cause accuracy by scenario

| scenario | split | baseline_random | baseline_most_errors |
|---|---|---|---|
| payment_unreachable | test | 0/1 | 0/1 |
| intl_shipping_slowdown | test | 0/1 | 0/1 |
| no_fault_test | test | 0/1 | 1/1 |

## Wrong answers of the LLM systems, to read first

Each line links a wrong answer to its raw output (`<results>/raw/<scenario>__r<k>__<system>.json`).

- no LLM system in these runs

## Charts

![accuracy_by_scenario](charts/accuracy_by_scenario.png)
![headline_accuracy](charts/headline_accuracy.png)
