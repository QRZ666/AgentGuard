PYTHON := .venv/bin/python
RUFF := .venv/bin/ruff

.PHONY: check lint test check-codex
check: lint test

lint:
	$(RUFF) check src tests skills tools
	$(RUFF) format --check src tests skills tools

test:
	$(PYTHON) -I -m unittest discover -s tests -q

# Opt-in local integration check. No user logs, model accounts or model turns.
check-codex:
	$(PYTHON) -I tools/check_codex.py
