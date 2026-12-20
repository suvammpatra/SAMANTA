# Contributing to SAMANTA

## Setup

```console
uv sync                    # .venv with SAMANTA (editable) + dev tools
uv run pytest              # all tests
uv run ruff check .
```

Without uv: `python -m venv .venv`, activate it, `pip install -e . pytest ruff`.

## Ground rules

* **No placeholder features.** A command, option or module exists only when it
  works, is tested and is documented. Planned work goes in `docs/roadmap.md`.
* **Every behaviour change comes with tests.** Recording behaviour is tested
  against the throwaway `fakelib` package in `tests/conftest.py`; anything
  touching real environments goes in subprocess tests (`tests/test_cli.py`,
  `tests/test_examples.py`).
* **Never hide failures.** SAMANTA must not break the program it records, but
  its own errors go into the tape's `errors` list and are reported. Do not add
  bare `except: pass`.
* **No unsafe deserialization.** No pickle, `eval`, or importing modules named
  in a tape (replay only imports targets inside the tape's recorded packages).
* **Claims need evidence.** Compatibility statements in docs must match what
  CI or a documented experiment has actually run.

## Layout

See `docs/architecture.md` for module responsibilities and design decisions.
Experiments that informed design choices live in `docs/experiments/`.

## Changelog

Add an entry under "Unreleased" in `CHANGELOG.md` for user-visible changes.
