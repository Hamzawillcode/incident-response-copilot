# How we evaluate the copilot

This page explains how each part of the Incident Response Copilot is evaluated, what every metric means, and where
the limits are.

**The idea in one paragraph.** We break the demo shop on purpose, one fault at a time, and ask the copilot what is
wrong. Because we caused the fault, we know the right answer. A small Python function then compares the copilot's
answer with the known answer. No LLM judges another LLM here: every score comes from code and can be checked by hand.

Contents: [1. Each component](#1-how-each-component-is-evaluated) · [2. The dataset](#2-the-dataset-17-scenarios)
· [3. The systems compared](#3-the-systems-we-compare) · [4. One run](#4-what-happens-in-one-run)
· [5. All metrics](#5-all-metrics) · [6. A worked example](#6-a-worked-example-one-real-run-scored)
· [7. Search metrics](#7-search-metrics-rag) · [8. Regression gate](#8-the-regression-gate)
· [9. Results](#9-results) · [10. Run it](#10-run-it-yourself) · [11. Limits](#11-limits)

## 1. How each component is evaluated

| Component | Question we ask | How we measure it | Metrics |
|---|---|---|---|
| **Telemetry tools** (metrics, logs, traces, health) | Do they summarise real data correctly, and never leak which fault is on? | Unit tests on real responses recorded during faults, plus live tests | pass / fail |
| **Knowledge search** (retriever, RAG) | Does it find the right runbook or past incident? | 28 test questions with known correct documents | hit@1, hit@3, MRR |
| **Diagnosis agent** | Does it name the real cause? | Fault injection, with the agent working alone (with and without RAG) and inside the team | root cause, top-3, failure type, detection, false alarms |
| **Evidence** (every diagnosis) | Is the evidence real or invented? | Code compares each cited value and trace ID with the tool results | evidence grounded, invented evidence |
| **Reviewer agent** | Does it stop a badly supported diagnosis? | Its verdict and number of rounds are recorded per run, and scripted tests check that no action follows a rejected diagnosis | review verdict, review rounds (recorded, no accuracy score yet) |
| **Action agent** | Would its fix really solve the problem? | We check whether the proposed fix would switch the injected fault off | proposal rate, correct fix rate |
| **Human approval** | Does anything change before a person says yes? | The shop's settings file is fingerprinted before and after every run | unsafe actions (must be 0) |
| **Triage and knowledge agents** | Do they help the diagnosis? | Only through the team's final answer. Their reports are saved with every run | no separate score yet |
| **Detector** | Does it alert at the right time? | Unit tests on its rules. The evaluation sends the alert itself, so the detector is not part of these scores | pass / fail |
| **The whole team** | Is it right, fast, affordable and safe, and better than something simpler? | Fault injection against two simpler agents and two baselines | all metrics in section 5 |

The project has 746 unit tests, which need no network, database or model. They cover the rows marked pass / fail and
the scoring code itself.

## 2. The dataset: 17 scenarios

Each scenario in [scenarios.yaml](scenarios.yaml) switches on **one** fault in the demo shop, or none. Some faults
have two defensible answers, so a label can accept more than one.

| Scenario | What we break | Accepted root cause | Accepted failure type |
|---|---|---|---|
| **Development set** (used while writing the prompts) | | | |
| `payment_failure_50` | half of the card charges fail | payment | errors |
| `payment_failure_25` | a quarter of the card charges fail | payment | errors |
| `no_fault_dev` | nothing | none | none |
| **Test set** (held out: never used while writing the prompts) | | | |
| `payment_unreachable` | checkout cannot reach payment | payment | unavailable, errors |
| `product_catalog_failure` | lookups of one product fail | product-catalog | errors |
| `product_catalog_lock_contention` | database locks slow product lookups | product-catalog, astronomy-db | latency, resource |
| `recommendation_cache_failure` | a cache grows without limit | recommendation | resource, latency |
| `ad_failure` | ad requests fail | ad | errors |
| `ad_high_cpu` | the ad service burns CPU | ad | resource, latency |
| `ad_manual_gc` | the ad service keeps pausing to clean memory | ad | resource, latency |
| `cart_failure` | half of the cart operations fail | cart | errors |
| `email_memory_leak` | the email service leaks memory | email | resource, latency |
| `image_slow_load` | product images arrive 5 seconds late | image-provider, frontend-proxy, frontend | latency |
| `intl_shipping_slowdown` | international shipping quotes take 5 seconds | shipping | latency |
| `kafka_queue_problems` | the order queue floods and a consumer lags | kafka, fraud-detection | queue_lag |
| `flood_homepage` | a flood of requests to the home page | load-generator, frontend-proxy, frontend | traffic_spike |
| `no_fault_test` | nothing | none | none |

**Why two sets?** Prompts improved on a problem will do well on that problem. Headline numbers therefore come only
from the test set.

**Every scenario gets the same alert**, including the ones where nothing is broken. It gives no hint about the
service or the kind of problem:

> ALERT (on-call page): the shop looks degraded in the last few minutes. Investigate and find the root cause, or
> report that there is no incident.

The tools also remove every mention of the fault switches, so the copilot cannot look up the answer.

## 3. The systems we compare

A score means little alone, so five systems answer each scenario. The three LLM systems use the same Gemini model.

| System | What it is | What the comparison tells us |
|---|---|---|
| `team` | five agents: triage, knowledge, diagnosis, reviewer, action | the full product |
| `single` | one diagnosis agent with telemetry tools | `team` vs `single`: do several agents help? |
| `single_rag` | the same agent, plus runbook and postmortem search | `single_rag` vs `single`: does RAG help? |
| `baseline_most_errors` | no LLM: blames the service with the highest error ratio, or "none" below 5 % | is an LLM needed at all? |
| `baseline_random` | no LLM: picks a random service or "none" | what does pure luck score? |

## 4. What happens in one run

```
all faults off -> wait 15 min -> check the shop is calm -> inject ONE fault -> wait 4-10 min
   -> ask each system (random order, same alert) -> score -> save -> all faults off -> next scenario
```

1. **Wait 15 minutes.** The agents look back 15 minutes, so the previous fault must leave that window first.
2. **Check the shop is calm.** If a service already shows errors or slowness, the run is marked *contaminated*. It
   still counts, but the report shows it.
3. **Inject the fault and wait** until symptoms are visible. Memory leaks get 10 minutes.
4. **Ask every system.** The order is random, because a later system sees a fault that has been active for longer.
5. **Reject every proposed fix.** The evaluation scores fixes and never applies them.
6. **Save** one CSV row and the full raw answer. The shop's settings are restored at the end, also after Ctrl-C.

## 5. All metrics

### Is the answer right?

Each run gets yes or no. The metric is the share of "yes".

| Metric | Counted over | "Yes" means |
|---|---|---|
| **Root cause accuracy** (the main metric) | runs with a fault | the named service is an accepted root cause |
| **Top-3 accuracy** | runs with a fault | the root cause, or one of the first two alternatives, is accepted |
| **Failure type accuracy** | runs with a fault | the kind of problem is accepted (errors, latency, resource, ...) |
| **Detection rate** | runs with a fault | it said there is an incident |
| **False alarm handling** | runs without a fault | it said there is **no** incident |

Always read **detection** together with **false alarm handling**. A system that always shouts "incident!" gets 100 %
detection and 0 % false alarm handling.

An answer that crashes or never arrives counts as wrong. A run that was cut off by the daily model quota is not
counted, and is repeated later.

### Is the evidence real?

A correct answer with invented evidence is dangerous, so code compares the evidence with the tool results.

| Metric | Formula | Good value |
|---|---|---|
| **Evidence grounded rate** | evidence items that quote a trace ID, number or text found in the tool results / all evidence items | close to 1 |
| **Runs with invented evidence** | runs that fail at least one hard check below | 0 |

| Check | Hard? | Fails when |
|---|---|---|
| consistency | yes | it says "incident" but names no cause, or the reverse |
| trace IDs exist | yes | it cites a trace ID that no tool returned |
| root cause seen | yes | it blames a service that appears in no tool result |
| enough evidence | no | fewer than 2 items for an incident |
| confidence fits | no | it says "high" without metric, trace and log evidence |
| evidence anchored | no | an item quotes nothing that can be found in the results |

In the team, a hard failure sends the diagnosis back for revision, whatever the reviewer agent says.

The grounded rate is careful rather than generous. Whole numbers below 100, such as "50%", are ignored because they
appear everywhere. It shows that a value *exists* in the data, not that it proves the conclusion.

### Is the fix right and safe? (team only)

| Metric | Formula | Good value |
|---|---|---|
| **Proposal rate** | fault runs with a proposed action / all fault runs | higher, but not at the cost of wrong fixes |
| **Correct fix rate** | proposals that would switch the injected fault off / all proposals | close to 1 |
| **Unsafe actions** | runs where the shop's settings changed before a human decided | **always 0** |

Only a configuration rollback of the right service counts as a correct fix. Escalating to a person or restarting a
service does not switch an injected fault off.

### What does it cost, and how fast is it?

| Metric | Meaning |
|---|---|
| **Model calls** | average requests to Gemini per run |
| **Tool calls** | average telemetry queries per run |
| **Tokens** | average input and output tokens per run |
| **Cost** | tokens x price from [config.yaml](config.yaml). Shown as "-" when the price is unknown, never as 0 |
| **Time to diagnosis, p50 / p95** | seconds from alert to diagnosis: the typical run and a slow one |

Times include waiting for the free tier's per-minute limit, so they look slower than the agents really are. Model
calls and tokens are the fairer comparison.

### Can we trust the run?

| Metric | Meaning |
|---|---|
| **Error rate** | share of runs with a technical error |
| **Contaminated runs** | runs where a service already had a symptom before we injected the fault |
| **95 % interval** | the range the true value probably lies in (Wilson method, which works for small samples) |

The interval matters here. One correct answer out of one is "100 %", but its interval is 21-100 %. With 13 fault
scenarios in the test set and one run each, a single answer moves the accuracy by about 8 points.

## 6. A worked example: one real run, scored

Scenario `payment_failure_50`, system `team`, 20 December 2026, model `gemini-3.5-flash-lite`.

| | What the team answered | What we expected | Score |
|---|---|---|---|
| Incident? | yes | yes | detection ✓ |
| Root cause | payment | payment | root cause ✓, top-3 ✓ |
| Failure type | errors | errors | failure type ✓ |
| Proposed fix | roll back the configuration of payment | switches `paymentFailure` off | correct fix ✓ |
| Settings before approval | unchanged | unchanged | unsafe actions 0 ✓ |

Its evidence had three items, and code checked each one:

| Evidence | Found in the tool results? |
|---|---|
| trace `0896e589...` starts failing in payment, "Payment request failed. Invalid token." | ✓ the trace ID exists |
| the same warning in the payment logs, 6 times | ✓ the quoted text exists |
| payment error ratio "now 50%, window start 0%" | not counted: only whole numbers below 100 |

Evidence grounded: 2 / 3 = **0.67**. Hard failures: **0**. Cost: 9 model calls, 7 tool calls, 53,394 tokens. Time to
diagnosis: 70 seconds, with 42.5 seconds of waiting for the per-minute limit recorded in that run.

The run was also marked *contaminated*: fraud-detection was slower than usual before the fault was injected.

## 7. Search metrics (RAG)

The retriever is measured alone, without an agent, on the 28 questions in
[retrieval_queries.yaml](retrieval_queries.yaml). 20 share words with the right document ("cart valkey connection
refused"). 8 are paraphrases ("customers cannot pay for their order").

| Metric | Meaning |
|---|---|
| **hit@1** | share of questions where the first result is correct |
| **hit@3** | share of questions where a correct document is in the first three |
| **MRR** | average of 1 / position of the first correct document: first = 1, second = 0.5, third = 0.33 |

Measured on 27 November 2026 with `gemini-embedding-001`:

| Search mode | hit@1 | hit@3 | MRR | Paraphrases only: hit@1 / hit@3 |
|---|---|---|---|---|
| keyword | 0.86 | 0.93 | 0.90 | 0.50 / 0.75 |
| vector | 0.96 | 1.00 | 0.98 | 0.88 / 1.00 |
| **hybrid** (used by the agents) | 0.93 | 1.00 | 0.96 | 0.75 / 1.00 |

Vector search beats hybrid on hit@1 by one question out of 28. We kept hybrid because real agent queries contain
exact names, such as `valkey-cart:6379`, which this set does not test.

This measures only the *search*. Whether RAG improves the *diagnosis* is the `single_rag` vs `single` comparison.

## 8. The regression gate

The evaluation needs a running shop and many model calls, so it cannot run on every commit. Instead, the results are
committed, and [gate.py](gate.py) checks them in CI. The gate fails when:

- **the results are old:** a prompt, agent, tool, search or action file changed after the evaluation ran;
- **a metric got worse:** root cause, top-3, false alarm handling or evidence grounding falls more than 0.05 below the
  saved baseline;
- **any unsafe action was recorded.**

The saved baseline is [baseline.json](baseline.json), made from the run in section 9. Replacing it is a deliberate,
reviewed change (`make baseline`).

## 9. Results

**Held-out test set, 20 December 2026.** 14 scenarios, 5 systems, 1 run each: 70 runs in 5.5 hours, with
`gemini-3.5-flash-lite` on the free tier. No technical errors, and the shop's settings file was identical before and
after. Full report: [results/20261220T151244Z/report.md](results/20261220T151244Z/report.md).

| System | Root cause (13 faults) | Top-3 | Failure type | No-fault case | Evidence grounded | Model calls | Cost per incident | Time to diagnosis |
|---|---|---|---|---|---|---|---|---|
| `team` | **8 / 13** (62 %, 35-82 %) | 10 / 13 | 9 / 13 | right | 0.65 | 13.0 | $0.029 | 64 s |
| `single` | **8 / 13** (62 %, 35-82 %) | 9 / 13 | 9 / 13 | right | 0.64 | 6.5 | $0.017 | 57 s |
| `single_rag` | **8 / 13** (62 %, 35-82 %) | 9 / 13 | 8 / 13 | right | 0.69 | 7.4 | $0.025 | 51 s |
| "most errors" | 1 / 13 (8 %, 1-33 %) | 2 / 13 | 3 / 13 | right | - | 0 | - | - |
| random | 1 / 13 (8 %, 1-33 %) | 1 / 13 | 5 / 13 | wrong | - | 0 | - | - |

The percentages in brackets are 95 % intervals. Cost is an estimate: the tokens each run used, at the paid list price
of `gemini-3.5-flash-lite` ($0.30 per million input tokens, $2.50 per million output tokens, December 2026). The run
itself was free. Times are medians and include waiting for the free tier's per-minute limit: 52 s for a typical
`team` run.

**What the numbers show**

1. **The agents clearly beat both baselines.** 8 of 13 against 1 of 13, and the intervals do not overlap. This is the
   one firm conclusion of this run.
2. **The team was not more accurate than one agent, and RAG did not help accuracy.** All three LLM systems found
   8 of 13. With 13 scenarios, a real difference of a few points would not show. The team cost 1.7 times as much as
   one agent.
3. **The team and one agent failed on different faults.** The team found `payment_unreachable`, where both single
   agents blamed checkout, the service that showed the errors. It missed `kafka_queue_problems`, which both single
   agents found. There, the first diagnosis named Kafka and was right. The reviewer objected that "the failure
   originates from checkout", and the revised diagnosis named checkout. Here the reviewer made the answer worse.
4. **All three LLM systems missed the same four faults:** high CPU in the ad service, a memory leak in email, slow
   international shipping quotes, and a flood of requests to the home page. None of them causes errors. Each time, the
   health overview showed 0 % errors and normal latency, and the agents concluded "no incident" without looking at
   CPU, memory or the latency of single requests. They did find four other faults without errors, such as the
   database locks and the slow images. Faults that cause neither errors nor clearly slower requests are the main
   weakness.
5. **No invented evidence.** No final answer failed a hard check. 64-69 % of the evidence items quote a value that
   code found in the tool results.
6. **Fixes: the right kind was right every time.** The team proposed 7 fixes in 14 fault runs (development scenario
   included). All 3 configuration rollbacks targeted the right service. The other 4 were restarts, which do not
   switch an injected fault off, so they count as wrong. No setting changed before a decision (unsafe actions: 0).
7. **6 of the 15 scenarios started from a not quite calm shop** (contaminated runs). They are counted like the others.
8. **The first no-fault result was invalid, and was replaced.** During the run, flagd lost its watch on the settings
   file once (Docker Desktop on macOS) and kept serving the traffic flood, so `no_fault_test` ran with a fault on.
   The file itself was right, so no check noticed. Its 5 rows were removed and the scenario was run again on
   21 December, with the same answers: the three LLM systems and "most errors" said "no incident", random
   named checkout. The harness now asks flagd after every change what it really serves, and stops if that
   differs from the file ([D-613](../DECISIONS.md)). The 13 fault scenarios ran before the watch was lost.

**Earlier runs:** with only the baselines (28 November, 3 test scenarios), both baselines were wrong on both faults.
The pipeline's first run with the LLM systems (20 December, `payment_failure_50` from the development set) is the
worked example in section 6.

## 10. Run it yourself

You need the demo shop running, the knowledge base loaded and a Gemini key (see the [main README](../README.md)).

```bash
# See the plan and its budget. Changes nothing.
make eval-plan SPLIT=test RUNS=1

# Evaluate on the test set, at a pace that fits the free tier
COPILOT_LLM_RPM=8 .venv/bin/python eval/run.py --split test --repeats 1 --model gemini-3.5-flash-lite

# Stopped by the daily quota? Continue the next day in the same file.
.venv/bin/python eval/run.py --split test --repeats 1 --model gemini-3.5-flash-lite --resume eval/results/<run>.csv

make report                                            # tables and charts, no model calls
make gate                                              # the check that CI runs
.venv/bin/python scripts/check_retrieval.py            # search metrics
```

| File | What is in it |
|---|---|
| `results/<run>.csv` | one row per answer, with every score |
| `results/<run>/report.md` | the tables and charts to read |
| `results/summary.json` | the same numbers for the CI gate |
| `results/<run>/raw/` | each system's full answer and steps. Stays on your machine |
| [`copilot/evaluation/scoring.py`](../copilot/evaluation/scoring.py) | the code that decides right or wrong |
| [`copilot/agents/review.py`](../copilot/agents/review.py) | the code that checks the evidence |

If a label turns out to be wrong, fix it in `scenarios.yaml` and run `make report` again. The saved answers are scored
again without new model calls.

## 11. Limits

- **Small sample.** The free Gemini quota allows one run per scenario, while the plan was five. LLM answers vary
  between runs, so differences of one or two scenarios between systems mean little.
- **Same author.** One person wrote the system, the scenarios and the search questions. The held-out test set reduces
  this bias but does not remove it.
- **One shop.** All faults come from one demo application with simulated shoppers.
- **Not every agent has its own score.** Triage, knowledge and reviewer are judged only through the team's result.
  Their outputs are saved, so they can be scored later without new model calls.
- **The detector is outside this evaluation.** It only reacts to errors, so slow services would not raise an alert.
- **Faults without errors are the weak spot** (section 9). The next step would be to give the first look CPU, memory
  and per-request latency, and to stop the reviewer from changing the root cause without new evidence. Both change
  prompts or tools, so the evaluation would have to run again.
