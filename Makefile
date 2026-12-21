# Shortcuts (Week 5). The evaluation needs the demo running, kb-postgres ingested and a Gemini key.
PY ?= .venv/bin/python
SCEN ?= all
RUNS ?= 5
SPLIT ?= all
SYSTEMS ?= team,single,single_rag,baseline_random,baseline_most_errors

.PHONY: test test-unit eval eval-plan report gate baseline

test:            ## every test (db and live tests skip when their backend is down)
	$(PY) -m pytest -q

test-unit:       ## hermetic unit tests only (what CI runs)
	$(PY) -m pytest -q -m "not db and not live"

eval-plan:       ## print the plan and the budget, inject nothing
	$(PY) eval/run.py --scenarios $(SCEN) --split $(SPLIT) --systems $(SYSTEMS) --repeats $(RUNS) --dry-run

eval:            ## run the evaluation (asks before starting)
	$(PY) eval/run.py --scenarios $(SCEN) --split $(SPLIT) --systems $(SYSTEMS) --repeats $(RUNS)

report:          ## tables, charts and summary.json from the newest results
	$(PY) eval/report.py

gate:            ## the CI eval gate, locally
	$(PY) eval/gate.py

baseline:        ## promote the current summary to the gate's baseline (review this change)
	$(PY) eval/gate.py --update-baseline
