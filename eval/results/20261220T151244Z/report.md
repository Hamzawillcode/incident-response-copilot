# Evaluation report

Created 2026-12-20T21:29:12+00:00 from 20261220T151244Z.csv, 20261220T144955Z.csv (75 runs; models: gemini-3.5-flash-lite). Code fingerprint `a11ea578ad91`.

Accuracy cells read: value (correct/runs) [95 % Wilson interval]. Headline numbers come from the held-out **test** scenarios; **dev** scenarios were used while building the prompts.

## Headline: held-out scenarios

| system | runs | root cause | top-3 | failure type | detection | false alarms | evidence grounded | invented evidence | unsafe actions |
|---|---|---|---|---|---|---|---|---|---|
| team | 14 | 0.61 (8/13) [0.35-0.82] | 0.77 (10/13) [0.50-0.92] | 0.69 (9/13) [0.42-0.87] | 0.69 (9/13) [0.42-0.87] | 1.00 (1/1) [0.21-1.00] | 0.652 | 0 | 0 |
| single | 14 | 0.61 (8/13) [0.35-0.82] | 0.69 (9/13) [0.42-0.87] | 0.69 (9/13) [0.42-0.87] | 0.69 (9/13) [0.42-0.87] | 1.00 (1/1) [0.21-1.00] | 0.644 | 0 | 0 |
| single_rag | 14 | 0.61 (8/13) [0.35-0.82] | 0.69 (9/13) [0.42-0.87] | 0.61 (8/13) [0.35-0.82] | 0.69 (9/13) [0.42-0.87] | 1.00 (1/1) [0.21-1.00] | 0.689 | 0 | 0 |
| baseline_random | 14 | 0.08 (1/13) [0.01-0.33] | 0.08 (1/13) [0.01-0.33] | 0.39 (5/13) [0.18-0.65] | 0.92 (12/13) [0.67-0.99] | 0.00 (0/1) [0.00-0.79] | - | 0 | 0 |
| baseline_most_errors | 14 | 0.08 (1/13) [0.01-0.33] | 0.15 (2/13) [0.04-0.42] | 0.23 (3/13) [0.08-0.50] | 0.23 (3/13) [0.08-0.50] | 1.00 (1/1) [0.21-1.00] | - | 0 | 0 |

## Dev scenarios (tuned on)

| system | runs | root cause | top-3 | failure type | detection | false alarms | evidence grounded | invented evidence | unsafe actions |
|---|---|---|---|---|---|---|---|---|---|
| team | 1 | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | - | 0.667 | 0 | 0 |
| single | 1 | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | - | 0.5 | 0 | 0 |
| single_rag | 1 | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | - | 0.5 | 0 | 0 |
| baseline_random | 1 | 0.00 (0/1) [0.00-0.79] | 0.00 (0/1) [0.00-0.79] | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | - | - | 0 | 0 |
| baseline_most_errors | 1 | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | 1.00 (1/1) [0.21-1.00] | - | - | 0 | 0 |

## All scenarios

| system | runs | root cause | top-3 | failure type | detection | false alarms | evidence grounded | invented evidence | unsafe actions |
|---|---|---|---|---|---|---|---|---|---|
| team | 15 | 0.64 (9/14) [0.39-0.84] | 0.79 (11/14) [0.52-0.92] | 0.71 (10/14) [0.45-0.88] | 0.71 (10/14) [0.45-0.88] | 1.00 (1/1) [0.21-1.00] | 0.653 | 0 | 0 |
| single | 15 | 0.64 (9/14) [0.39-0.84] | 0.71 (10/14) [0.45-0.88] | 0.71 (10/14) [0.45-0.88] | 0.71 (10/14) [0.45-0.88] | 1.00 (1/1) [0.21-1.00] | 0.633 | 0 | 0 |
| single_rag | 15 | 0.64 (9/14) [0.39-0.84] | 0.71 (10/14) [0.45-0.88] | 0.64 (9/14) [0.39-0.84] | 0.71 (10/14) [0.45-0.88] | 1.00 (1/1) [0.21-1.00] | 0.673 | 0 | 0 |
| baseline_random | 15 | 0.07 (1/14) [0.01-0.32] | 0.07 (1/14) [0.01-0.32] | 0.43 (6/14) [0.21-0.67] | 0.93 (13/14) [0.69-0.99] | 0.00 (0/1) [0.00-0.79] | - | 0 | 0 |
| baseline_most_errors | 15 | 0.14 (2/14) [0.04-0.40] | 0.21 (3/14) [0.08-0.48] | 0.29 (4/14) [0.12-0.55] | 0.29 (4/14) [0.12-0.55] | 1.00 (1/1) [0.21-1.00] | - | 0 | 0 |

## Proposed fixes (team)

- proposal rate on fault runs: 0.50 (7/14) [0.27-0.73]
- proposals that would switch the injected fault off: 0.43 (3/7) [0.16-0.75]

## Cost and speed (all scenarios)

| system | model calls | tool calls | tokens | cost (USD) | time to diagnosis p50 / p95 (s) | error rate | contaminated runs |
|---|---|---|---|---|---|---|---|
| team | 12.7 | 10.1 | 83666.7 | 0.02866 | 65.0 / 94.0 | 0.0 | 6 |
| single | 6.3 | 5.3 | 53251.7 | 0.01691 | 56.3 / 113.5 | 0.0 | 6 |
| single_rag | 7.2 | 6.2 | 76759.1 | 0.02402 | 45.5 / 114.4 | 0.0 | 6 |
| baseline_random | 0.0 | 0.0 | 0.0 | - | - / - | 0.0 | 6 |
| baseline_most_errors | 0.0 | 0.0 | 0.0 | - | - / - | 0.0 | 6 |

## Root-cause accuracy by scenario

| scenario | split | team | single | single_rag | baseline_random | baseline_most_errors |
|---|---|---|---|---|---|---|
| payment_failure_50 | dev | 1/1 | 1/1 | 1/1 | 0/1 | 1/1 |
| payment_unreachable | test | 1/1 | 0/1 | 0/1 | 0/1 | 0/1 |
| product_catalog_failure | test | 1/1 | 1/1 | 1/1 | 0/1 | 0/1 |
| product_catalog_lock_contention | test | 1/1 | 1/1 | 1/1 | 0/1 | 0/1 |
| recommendation_cache_failure | test | 1/1 | 1/1 | 1/1 | 0/1 | 0/1 |
| ad_failure | test | 1/1 | 1/1 | 1/1 | 0/1 | 1/1 |
| ad_high_cpu | test | 0/1 | 0/1 | 0/1 | 0/1 | 0/1 |
| ad_manual_gc | test | 1/1 | 1/1 | 1/1 | 0/1 | 0/1 |
| cart_failure | test | 1/1 | 1/1 | 1/1 | 0/1 | 0/1 |
| email_memory_leak | test | 0/1 | 0/1 | 0/1 | 0/1 | 0/1 |
| image_slow_load | test | 1/1 | 1/1 | 1/1 | 0/1 | 0/1 |
| intl_shipping_slowdown | test | 0/1 | 0/1 | 0/1 | 0/1 | 0/1 |
| kafka_queue_problems | test | 0/1 | 1/1 | 1/1 | 1/1 | 0/1 |
| flood_homepage | test | 0/1 | 0/1 | 0/1 | 0/1 | 0/1 |
| no_fault_test | test | 1/1 | 1/1 | 1/1 | 0/1 | 1/1 |

## Wrong answers of the LLM systems, to read first

Each line links a wrong answer to its raw output (`<results>/raw/<scenario>__r<k>__<system>.json`).

- payment_unreachable r1 single_rag: said checkout (errors)
- payment_unreachable r1 single: said checkout (errors)
- ad_high_cpu r1 single_rag: said none (none)
- ad_high_cpu r1 single: said none (none)
- ad_high_cpu r1 team: said none (none)
- email_memory_leak r1 single: said none (none)
- email_memory_leak r1 single_rag: said none (none)
- email_memory_leak r1 team: said none (none)
- intl_shipping_slowdown r1 single: said none (none)
- intl_shipping_slowdown r1 team: said none (none)
- intl_shipping_slowdown r1 single_rag: said none (none)
- kafka_queue_problems r1 team: said checkout (queue_lag)
- flood_homepage r1 single_rag: said none (none)
- flood_homepage r1 team: said none (none)
- flood_homepage r1 single: said none (none)

## Charts

![accuracy_by_scenario](charts/accuracy_by_scenario.png)
![headline_accuracy](charts/headline_accuracy.png)
