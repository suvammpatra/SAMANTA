# SAMANTA

**SAMANTA is a Python dependency intelligence toolkit.** It gives you five
views of how your code uses third-party libraries:

| | |
| --- | --- |
| **RECORD** | capture every call from your code into a library (arguments, results, exceptions, warnings, side effects) as a plain JSON "tape" |
| **REPLAY** | re-run the recorded calls against the library versions installed now, and report which behave differently |
| **COMPARE** | diff two recordings call by call |
| **SURFACE** | list the library APIs your code names, statically, with file:line locations |
| **FLOOR** | check that each declared minimum version (`requests>=2.0`) really provides those APIs, with evidence from the historical releases |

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

(That output is from [`examples/version_drift`](https://github.com/suvammpatra/SAMANTA/tree/main/examples/version_drift), shortened.)

And for minimum versions:

```console
$ samanta floor
dependency  declared  declared floor  inferred floor  status   coverage
----------  --------  --------------  --------------  -------  --------
tinyhttp    >=1.0     1.0             2.0             TOO_LOW  83.3%

tinyhttp: TOO_LOW - 3 used API(s) are missing or incompatible in 1.0 (...)
  tinyhttp.Session.post (used at app.py:12)
    introduced in 2.0: missing in 1.1 ('post' is not defined on tinyhttp.client.Session ...); present in 2.0
  tinyhttp.get (used at app.py:7)
    in the declared floor 1.0: signature (the call at app.py:7 does not fit: no parameter named 'timeout')
```

(That is from [`examples/dependency_intelligence`](https://github.com/suvammpatra/SAMANTA/tree/main/examples/dependency_intelligence), shortened.)

Local-first: no cloud service, no API keys, no GPU. One runtime dependency
(`packaging`). Only `samanta floor` uses the network: it reads release
metadata and files from PyPI (or your index), caches what it learns, and
works offline from the cache or from a local directory of wheels.

> **Status: stable (1.0.0).** The public Python API, the CLI, tape format
> version 1 and the JSON report fields follow semantic versioning: see
> [Stability](#stability). All five capabilities are tested on Linux, macOS
> and Windows with Python 3.11 to 3.14, within the limits documented below.

## Installation

```console
pip install samanta          # or: uv pip install samanta
```

From a checkout: `pip install .`

Install SAMANTA **into the same environment as the project you want to
record**: it runs your code in-process, inside its own interpreter.
Requires Python 3.11+. The only dependency is `packaging>=23.0`. The pytest
plugin works with pytest 7.0 or newer, and pytest is not installed by
SAMANTA.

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
samanta surface                       # which third-party APIs the code names, and where
samanta floor                         # are the declared minimum versions right?
```

`samanta replay`, `samanta compare` and `samanta floor` exit with code **1**
when they find differences or a too-low floor, so they can gate CI. Exit code
2 means a usage or input error (bad option, unreadable tape) and 3 an
internal SAMANTA error. Every report is also available as JSON
(`--format json`). Replay and compare can write JUnit XML (`--junit FILE`).

## In development: 2.0

The `samanta-2.0` branch (version `2.0.0.dev0`, not released) adds upgrade
intelligence on top of the five capabilities. Nothing from 1.x is removed
([migration guide](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/migration-1-to-2.md)).

| Command | What it does |
| --- | --- |
| `samanta break DIST [--from V] [--to V]` | The API changes between two releases that affect *your* code (removed names, calls that no longer bind, changed defaults, deprecations), with file:line locations and a certainty per finding. Releases are parsed, never executed. [break.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/break.md) |
| `samanta graph [--why DIST]` | The dependency graph: direct and transitive, each edge `declared`, `installed`, `resolved` (lock file) or `inferred`; missing, conflicting, undeclared and duplicate dependencies. [graph.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/graph.md) |
| `samanta coverage` | Which dependency APIs are used statically, observed at run time, both, or unresolved, and which APIs with breaking changes no recording exercised. Not test coverage. [coverage.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/coverage.md) |
| `samanta agent inspect / summary / findings / show / dependency ...` | Compact, schema'd JSON for coding agents: inspect once, then ask small questions (one finding with its evidence is about 2-5% of the tokens of the full reports). [agent.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/agent.md) |

Accuracy, token-efficiency and performance measurements, with their
methodology and limits: [benchmarks.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/benchmarks.md).

## Commands

| Command | What it does |
| --- | --- |
| `samanta init [-p NAME]` | Create `samanta.toml`. Packages to record are detected from the installed runtime dependencies declared in `pyproject.toml` / `requirements*.txt`, or given with `-p`. |
| `samanta deps [--format json]` | Report declared dependencies (runtime, extras, dependency groups, requirements files): installed version, whether it satisfies the specifier, whether the marker applies, import names. |
| `samanta record [--tape NAME] [-p NAME] -- CMD...` | Run a Python command in-process and record every call from your code into the configured packages. `CMD` is `python script.py`, `python -m module`, `script.py`, or any installed console script such as `pytest`. The command's exit code is passed through. |
| `samanta report [TAPE] [--context TEST] [--list-contexts] [-v]` | Summarise a tape: calls per target, exceptions, warnings, side effects, replayability, instrumentation coverage, recording errors; per pytest test with `--context`. |
| `samanta tapes` | List recorded tapes. |
| `samanta replay [TAPE] [--context TEST] [--include P] [--exclude P] [--allow CATEGORY] [--isolate] [--timeout S] [--check-determinism] [--strict] [--json FILE] [--junit FILE] [-v]` | Re-execute replayable calls against the installed libraries and compare outcomes; `--context` replays one pytest test's calls. Calls whose recording shows side effects other than file reads are skipped unless allowed with `--allow`. |
| `samanta compare BASELINE CANDIDATE [--strict] [--json FILE] [--junit FILE]` | Align two tapes by (target, arguments) and report changed, missing and new calls. |
| `samanta surface [PATH] [--tape NAME] [--exclude GLOB] [--output FILE]` | Static map of the third-party APIs the code names: per dependency, each API with its status in the installed version, locations, unresolved references, coverage; undeclared and unused dependencies. [docs/surface.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/surface.md) |
| `samanta floor [-d DIST] [--explain DIST] [--strict] [--offline] [--find-links DIR]` | Check declared minimum versions against the APIs used: `VERIFIED`, `TOO_LOW`, `OVER_TIGHT`, `PARTIALLY_ANALYZABLE` or `UNKNOWN`, each with evidence. [docs/floor.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/floor.md) |

Full reference: [docs/cli.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/cli.md). Configuration: [docs/configuration.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/configuration.md).

### pytest

SAMANTA installs a pytest plugin that does nothing unless asked:

```console
pytest --samanta-record [--samanta-tape NAME] [--samanta-package NAME]
```

Under either `samanta record -- pytest` or `--samanta-record`, each recorded
call carries the node id of the test that made it, so you can replay one
test's interactions: `samanta replay --context "tests/test_api.py::test_login"`.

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

surface = samanta.analyze_surface(".")        # SurfaceReport
floor = samanta.analyze_floor(".")            # FloorReport (contacts the index unless offline/find_links)
```

See [examples/programmatic_api.py](https://github.com/suvammpatra/SAMANTA/blob/main/examples/programmatic_api.py) and
[docs/api-reference.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/api-reference.md).

## What gets recorded

For every call **from your project's code** into a configured package:

* the target (`module:Qualname`), call kind (function, method, constructor,
  staticmethod, classmethod) and caller location (file, line, function);
* arguments, captured *before* the call runs (so later mutation does not leak in);
* the return value, or the exception raised (class, message, args);
* every warning raised during the call, including ones your filters hide.
  Warnings are still displayed exactly as they would be without SAMANTA;
* the call's side effects, observed through Python audit hooks: file reads
  and writes, network, subprocesses, SQLite databases, environment changes,
  `ctypes` use (see [docs/replay-safety.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/replay-safety.md));
* for calls on objects: the object's state before and after the call, and
  which earlier recorded call produced the object, including objects
  returned inside lists, dicts or attributes;
* for generators and async generators: every yielded item and how the
  stream ended; for `async def` functions, the awaited result;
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
masked inside every recorded string. The value patterns run in linear time.
User-supplied patterns are checked for catastrophic backtracking. Redaction
is still heuristic: review tapes before sharing them.

Details: [docs/architecture.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/architecture.md), [docs/tape-format.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/tape-format.md).

## Limitations (read before relying on it)

* **Replay re-executes real calls.** By default only calls whose recording
  shows no side effect other than reading files are replayed, and an audit-hook
  guard blocks writes, network, subprocesses, databases and environment
  changes attempted during replay. The guard only sees what Python's audit
  hooks report: native code that does its own I/O (database drivers built on
  C client libraries, libcurl, ...) and writes on already-open handles are
  invisible to it. Threads a replayed library starts are policed while the
  replay runs. It is a safety net, not a sandbox: only replay tapes you
  trust. Details and evidence: [docs/replay-safety.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/replay-safety.md).
* **Replay covers functions, constructors, static methods, class methods,
  async functions, generators** (iterated as far as the recording did) **and
  methods called on objects that a recorded call created** (e.g.
  `v = Version("1.0"); v.is_prerelease`), returned inside a list or dict,
  held in an attribute, or yielded. Before replaying a method, SAMANTA
  checks that the rebuilt object's state equals the state recorded just
  before the original call; if not, the call is skipped with the reason.
  Methods on objects created outside recorded calls or reached through
  properties, and generators driven with `send()`/`throw()`, are recorded
  but not replayed.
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
  It is verified by the test suite on CPython 3.11 to 3.14. A self-check
  records in every tape whether it holds. Other interpreters (PyPy) and
  free-threaded builds are untested.
* **SURFACE is static analysis.** Uses it cannot type (results of
  unannotated functions, computed names) are reported as *unresolved*,
  never guessed. Merge a tape to add what actually ran.
* **FLOOR checks API availability, not behaviour.** `OVER_TIGHT` means the
  APIs exist in an older release, not that the older release behaves the
  same. The binary search assumes APIs are not removed and re-added, and the
  boundary releases are always checked directly. FLOOR never edits
  `pyproject.toml`.

All limitations in one place: [docs/limitations.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/limitations.md).

## Tested platforms

The test suite (unit, integration, CLI subprocess, pytest-plugin, example,
security, SURFACE and FLOOR tests) runs in GitHub Actions on **Ubuntu,
macOS and Windows × CPython 3.11, 3.12, 3.13 and 3.14**. Each of the 12 jobs
also builds the wheel, installs it into a clean environment and smoke-tests
the installed CLI and pytest plugin. The exact results for each release are
in the [CHANGELOG](https://github.com/suvammpatra/SAMANTA/blob/main/CHANGELOG.md). Other checks:
* the suite also passes with the oldest supported `packaging` (23.0) and
  with pytest 7.0 for the plugin;
* tapes written by 0.1 still load and replay;
* replay was run against real `packaging` 21.3, 22.0 and 26.4;
* FLOOR was run against the real PyPI history of `packaging`
  (`SAMANTA_NETWORK_TESTS=1 uv run pytest -m network`).

## Stability

From 1.0.0, SAMANTA follows [semantic versioning](https://semver.org/).
These are stable, and change incompatibly only in a new major version:

* the Python API listed in [docs/api-reference.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/api-reference.md);
* CLI commands, options and exit codes;
* configuration keys;
* tape format version 1: tapes written by 1.x, and by 0.1/0.2, load in
  every 1.x release;
* the fields of the `--format json` documents.

Minor releases may add commands, options, JSON fields and tape fields. Not
covered: the wording and layout of text output, and modules and names not
in the API reference. A behaviour change that a correct analysis requires,
such as stricter tape validation for security, is listed in the CHANGELOG.

## Roadmap

All five capabilities exist. Next: behavioural confirmation of floors
(replay a tape against the inferred floor in a throwaway environment),
compatibility matrices across versions, and `floor --fix`. See
[docs/roadmap.md](https://github.com/suvammpatra/SAMANTA/blob/main/docs/roadmap.md).

## Development

```console
uv sync                      # creates .venv with SAMANTA (editable), pytest, ruff
uv run pytest                # full test suite
uv run ruff check .
```

See [CONTRIBUTING.md](https://github.com/suvammpatra/SAMANTA/blob/main/CONTRIBUTING.md) and [SECURITY.md](https://github.com/suvammpatra/SAMANTA/blob/main/SECURITY.md).
License: MIT ([LICENSE](https://github.com/suvammpatra/SAMANTA/tree/main/LICENSE)).
