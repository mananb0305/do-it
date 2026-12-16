# Do It: one-word entry points. Everything stays inside this folder (.venv).
PY := .venv/bin/python
CLI := $(PY) -m do_it.cli

.PHONY: install brain-only brain doctor demo test test-python clean help

help:
	@echo "make install     Python brain and the do-it command in .venv"
	@echo "make doctor      check permissions, keys and models, with fixes in plain words"
	@echo "make demo        safe dry run in the terminal with the scripted demo model (no key)"
	@echo "make brain       run the brain on ws://127.0.0.1:8765"
	@echo "make test        Python tests"
	@echo "make clean       remove .venv and build output"

install:
	scripts/install.sh --brain

brain-only:
	scripts/install.sh --brain

$(PY):
	scripts/install.sh --brain

brain: $(PY)
	$(CLI) serve

doctor: $(PY)
	$(CLI) doctor

demo: $(PY)
	$(CLI) run --provider fake:demo --decider local --text "show me a dry run"

test: test-python

test-python: $(PY)
	$(PY) -m pip install --quiet --disable-pip-version-check -e '.[dev]' 2>/dev/null || uv pip install --quiet --python $(PY) -e '.[dev]'
	$(PY) -m pytest -p no:cacheprovider

clean:
	rm -rf .venv
