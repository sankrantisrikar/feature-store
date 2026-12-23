# make demo     open the store with one invented courier's day; needs only Python 3.12 or newer
# make test     every test (browser tests are skipped if no browser is installed)
# make lint     check the code and that the docs match the saved results
# make bench    rerun the experiments and timings, about 5 minutes, and refresh the tables in the docs
# make mutants  plant bugs one at a time and see whether the tests notice, about 6 minutes
# make record   re-record the screenshot, video and static replay
PY := .venv/bin/python
PYTHON ?= python3

.PHONY: demo test lint bench mutants record
demo: .venv/ready
	$(PY) -m featurestore.server

test: .venv/dev
	$(PY) -m pytest -q

lint: .venv/dev
	$(PY) -m ruff check .
	$(PY) -m bench.report --check

bench: .venv/ready
	$(PY) -m bench.leak
	$(PY) -m bench.consistency
	$(PY) -m bench.speed
	$(PY) -m bench.report

mutants: .venv/dev
	$(PY) -m scripts.mutation_check
	$(PY) -m bench.report

record: .venv/dev
	$(PY) -m scripts.record_demo

.venv/ready: requirements.txt
	$(PYTHON) -m venv .venv
	$(PY) -m pip install -q --disable-pip-version-check -r requirements.txt
	touch $@

.venv/dev: .venv/ready requirements-dev.txt
	$(PY) -m pip install -q --disable-pip-version-check -r requirements-dev.txt
	touch $@
