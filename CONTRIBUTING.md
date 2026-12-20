# Contributing to SAMANTA

## Setup

```console
uv sync                    # .venv with SAMANTA (editable) + dev tools
uv run pytest              # all tests
uv run ruff check .
```

Without uv: `python -m venv .venv`, activate it, `pip install -e . pytest ruff`.

The default test run is offline and deterministic. Tests that use the real
PyPI are marked `network` and skipped unless enabled:

```console
SAMANTA_NETWORK_TESTS=1 uv run pytest -m network
```

To check the packaged result the way CI does:

```console
uv build --wheel --out-dir dist
uv venv /tmp/wheel-env && uv pip install --python /tmp/wheel-env/bin/python dist/*.whl pytest
/tmp/wheel-env/bin/python -I scripts/wheel_smoke.py .
```

## Ground rules

* **No placeholder features.** A command, option or module exists only when it
  works, is tested and is documented. Planned work goes in `docs/roadmap.md`.
* **Every behaviour change comes with tests.** Recording behaviour is tested
  against the throwaway `fakelib` package in `tests/conftest.py`. SURFACE and
  FLOOR are tested against synthetic distributions (`make_dist`) and
  synthetic release histories written as wheels (`tests/test_floor.py`).
  Anything touching real environments goes in subprocess tests
  (`tests/test_cli.py`, `tests/test_examples.py`). Every fixed bug gets a
  regression test that fails without the fix.
* **Rewriting a module in a test?** Use `rewrite_module()` from
  `tests/conftest.py`. CPython validates `.pyc` files by whole-second mtime
  and size, so a same-size rewrite in the same second would otherwise run
  the old code. That is how CI got flaky; see docs/audit-0.2.md, A1.
* **Never hide failures.** SAMANTA must not break the program it records, but
  its own errors go into the tape's `errors` list and are reported. Do not add
  bare `except: pass`.
* **No unsafe deserialization.** No pickle, `eval`, or importing modules named
  in a tape (replay only imports targets inside the tape's recorded packages).
* **Analysis never executes analysed code.** SURFACE and FLOOR read sources
  with `ast` only. Archives are read in memory, with limits, and never
  extracted.
* **No invented results.** If something cannot be established, report it as
  unknown with the reason, never a guess.
* **Claims need evidence.** Compatibility statements in docs must match what
  CI or a documented experiment has actually run.

## Layout

See `docs/architecture.md` for module responsibilities and design decisions.
Experiments that informed design choices live in `docs/experiments/`.

## Security

Report vulnerabilities privately; see [SECURITY.md](SECURITY.md).

## Changelog

Add an entry under "Unreleased" in `CHANGELOG.md` for user-visible changes.
