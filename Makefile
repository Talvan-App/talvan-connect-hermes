PY ?= python3

.PHONY: check test lint validate release-check

# Everything a PR must pass. `validate` needs the Hermes CLI, so it is separate:
# a contributor without Hermes can still run the suite.
check: lint test

test:
	$(PY) -m pytest

lint:
	$(PY) -m ruff check .

validate:
	hermes plugins validate .

release-check:
	$(PY) scripts/release_check.py
