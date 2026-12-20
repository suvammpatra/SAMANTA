# SAMANTA

**SAMANTA is a Python dependency intelligence toolkit.** It records how your code
calls into third-party libraries, stores those interactions as plain JSON
"tapes", replays them against whatever library versions are installed now,
and tells you exactly which calls behave differently.

Typical use: before upgrading a dependency, record your test suite once, upgrade,
then `samanta replay` to see which of *your* calls into the library now return
something different, raise a different exception, or emit new warnings.

```console
$ samanta record --tape before -- python app.py     # driftlib 1.0 installed
  ... driftlib is upgraded to 2.0 ...
$ samanta replay before
Side effects allowed: file-read; others are skipped or blocked
Package versions changed since recording:
  driftlib: driftlib==1.0.0 -> driftlib==2.0.0

[CHANGED] #2 driftlib:slugify
    return: expected "hello,-world!", got "hello-world"
[CHANGED] #4 driftlib:parse_ratio
    exception.class: expected "builtins.ZeroDivisionError", got "builtins.ValueError"
[CHANGED] #5 driftlib:chunk
    warnings: expected <absent>, got "builtins.DeprecationWarning: chunk() is deprecated; use itertools.batched"

Summary: 2 matched, 3 changed, 0 nondeterministic, 0 skipped
```

(That output is from [`examples/version_drift`](examples/version_drift), shortened.)

Local-first: no cloud service, no network calls, no API keys, no GPU. One
runtime dependency (`packaging`).

> **Status: pre-alpha (0.1.0.dev0).** RECORD, REPLAY and tape COMPARE work and
> are tested. Not yet published to PyPI. The tape format may change before 1.0.

## Installation

From a checkout (SAMANTA is not on PyPI yet):

```console
pip install .            # or: uv pip install .
```

Install SAMANTA **into the same environment as the project you want to
record**: it runs your code in-process, inside its own interpreter.
Requires Python 3.11+ (see "Tested platforms").

## Quick start

```console
cd your-project
samanta init                          # writes samanta.toml; detects packages from pyproject.toml
samanta deps                          # declared dependencies, installed versions, import names
samanta record -- pytest              # or: samanta record -- python app.py
samanta report                        # what was recorded
samanta replay                        # re-execute recorded calls, report differences
samanta replay --isolate --timeout 30 # same, in a child process: crashes and hangs are reported, not fatal
samanta compare tape-a tape-b         # compare two recordings call by call
```

`samanta replay` and `samanta compare` exit with code **1** when they find
differences, so they can gate CI. Exit code 2 means a usage or input error
(bad option, unreadable tape) and 3 an internal SAMANTA error.

## Commands

| Command | What it does |
| --- | --- |
| `samanta init [-p NAME]` | Create `samanta.toml`. Packages to record are detected from the installed runtime dependencies declared in `pyproject.toml` / `requirements*.txt`, or given with `-p`. |
| `samanta deps [--json]` | Report declared dependencies (runtime, extras, dependency groups, requirements files): installed version, whether it satisfies the specifier, whether the marker applies, import names. |
| `samanta record [--tape NAME] [-p NAME] -- CMD...` | Run a Python command in-process and record every call from your code into the configured packages. `CMD` is `python script.py`, `python -m module`, `script.py`, or any installed console script such as `pytest`. The command's exit code is passed through. |
| `samanta report [TAPE] [-v]` | Summarise a tape: calls per target, exceptions, warnings, replayability, instrumentation coverage, recording errors. |
| `samanta tapes` | List recorded tapes. |
| `samanta replay [TAPE] [--include P] [--exclude P] [--allow CATEGORY] [--isolate] [--timeout S] [--check-determinism] [--strict] [--json FILE] [-v]` | Re-execute replayable calls against the installed libraries and compare outcomes. Calls whose recording shows side effects other than file reads are skipped unless allowed with `--allow`. |
| `samanta compare BASELINE CANDIDATE [--strict] [--json FILE]` | Align two tapes by (target, arguments) and report changed, missing and new calls. |

Full reference: [docs/cli.md](docs/cli.md). Configuration: [docs/configuration.md](docs/configuration.md).

### pytest

SAMANTA installs a pytest plugin that does nothing unless asked:

```console
pytest --samanta-record [--samanta-tape NAME] [--samanta-package NAME]
```

Under either `samanta record -- pytest` or `--samanta-record`, each recorded
call carries the node id of the test that made it.

### Python API

```python
import samanta

with samanta.record(["packaging"]) as recorder:
    run_my_code()

tape = recorder.tape
tape.save("run.json")

report = samanta.replay(samanta.load_tape("run.json"))
print(report.has_differences)
comparison = samanta.compare(tape_a, tape_b)
```

See [examples/programmatic_api.py](examples/programmatic_api.py).

## What gets recorded

For every call **from your project's code** into a configured package:

* the target (`module:Qualname`), call kind (function, method, constructor,
  staticmethod, classmethod) and caller location (file, line, function);
* arguments, captured *before* the call runs (so later mutation does not leak in);
* the return value, or the exception raised (class, message, args);
* every warning raised during the call, including ones your filters hide.
  Warnings are still displayed exactly as they would be without SAMANTA;
* the call's side effects, observed through Python audit hooks: file reads
  and writes, network, subprocesses, SQLite databases, environment changes
  (see [docs/replay-safety.md](docs/replay-safety.md));
* for calls on objects: the object's state before and after the call, and
  which earlier recorded call produced the object;
* thread, duration, parent call (for callbacks), pytest test id;
* whether the call can be replayed, and if not, why.

Calls the library makes internally are not recorded: only the boundary between
your code and the library. Values are stored as JSON with a tagged encoding.
Plain data (numbers, strings, lists, dicts, tuples, sets, bytes, dates,
decimals, UUIDs, paths, enums) round-trips exactly. Other objects are stored
as summaries (class, `repr`, shallow state). No pickle, no `eval`; decoding
never imports a module.

Secrets are redacted in two ways: arguments and dict keys *named* like secrets
(`password`, `api_key`, `X-Auth-Token`, `auth`, ...) are stored as `redacted`,
and secrets recognisable by their *value* (passwords in URLs, bearer tokens,
AWS/GitHub/Slack/JWT-style keys, PEM private keys, `token=...` pairs) are
masked inside every recorded string. Redaction is heuristic: review tapes
before sharing them.

Details: [docs/architecture.md](docs/architecture.md), [docs/tape-format.md](docs/tape-format.md).

## Limitations (read before relying on it)

* **Replay re-executes real calls.** By default only calls whose recording
  shows no side effect other than reading files are replayed, and an audit-hook
  guard blocks writes, network, subprocesses, databases and environment
  changes attempted during replay. The guard only sees what Python's audit
  hooks report: native code that does its own I/O (database drivers built on
  C client libraries, libcurl, ...) is invisible to it. It is a safety net,
  not a sandbox: only replay tapes you trust. Details and evidence:
  [docs/replay-safety.md](docs/replay-safety.md).
* **Replay covers functions, constructors, static methods, class methods and
  methods called on objects that a recorded call created** (e.g.
  `v = Version("1.0"); v.is_prerelease`). Before replaying a method, SAMANTA
  checks that the rebuilt object's state equals the state recorded just
  before the original call; if not, the call is skipped with the reason.
  Methods on objects created outside recorded calls, async calls and
  generators are recorded but not replayed.
* **What is instrumented:** public functions and public methods (plus
  `__init__` and `__call__`) of classes *defined in* the configured packages.
  Not instrumented: operator dunders (`<`, `+`, `[]`), properties, methods of
  C extension types, objects exposed lazily through module `__getattr__`,
  non-function callables (e.g. `functools.lru_cache` wrappers). The
  instrumentation report lists every skipped item.
* **Names bound before recording starts are invisible.** `from lib import f`
  executed before instrumentation keeps a reference to the original `f`.
  `samanta record` starts recording before your program runs, so this
  matters mostly for the programmatic API and for pytest's `--samanta-record`
  (conftest files load first).
* **Only Python commands** can be recorded, and they run inside SAMANTA's
  interpreter. `samanta record -- ls` is rejected with an explanation.
* **Comparison ignores private object state** (attributes starting with `_`)
  and memory addresses by default; `--strict` includes private state.
* **Warnings capture is process-global**: while one thread is inside a
  recorded call, calls in other threads run without warning capture (their
  `warnings` field is `null`). Side effects of threads a library starts are
  not attributed to the call.
* Correct warning attribution relies on a CPython detail (frames whose file
  name contains `importlib` and `_bootstrap` are skipped by `stacklevel`).
  It is verified by the test suite on CPython 3.11 to 3.14. Other
  interpreters (PyPy) are untested.

## Tested platforms

The full suite (unit, integration, CLI subprocess, pytest-plugin and example
tests) passes on CPython 3.11, 3.12, 3.13 and 3.14 on **Windows 11**.
A GitHub Actions workflow (`.github/workflows/ci.yml`) runs the same suite on
Linux, macOS and Windows for all four versions, but it has **not run yet**
(the repository has not been pushed), so Linux and macOS are untested.
Replay was also exercised by hand against real `packaging` 21.3, 22.0 and
26.4 (see docs/architecture.md).

## Roadmap

SAMANTA's long-term scope is five capabilities: **RECORD**, **REPLAY**,
**COMPARE** (behavioural differences between versions), **FLOOR** (detect
wrong minimum versions from actual API usage) and **SURFACE** (which
third-party APIs a project really uses). The first three exist now. FLOOR and
SURFACE are planned, not implemented. See [docs/roadmap.md](docs/roadmap.md).

## Development

```console
uv sync                      # creates .venv with SAMANTA (editable), pytest, ruff
uv run pytest                # full test suite
uv run ruff check .
```

See [CONTRIBUTING.md](CONTRIBUTING.md). License: MIT ([LICENSE](LICENSE)).
