# Changelog

All notable changes to SAMANTA are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow PEP 440 and, from 1.0.0, semantic versioning
(see "Stability" in the README).

## 1.0.0 (2026-12-22)

First stable release, and the first release published to PyPI. It contains
all the work listed under 0.2.0.dev0 and 0.1.0.dev0 below. No new features
were added for 1.0.0; this release adds a stability contract, release
engineering and corrections.

### Stability
- The public API in [docs/api-reference.md](docs/api-reference.md), the CLI
  commands, options and exit codes, configuration keys, the JSON report
  fields and tape format version 1 now follow semantic versioning. Text
  output is not covered. See "Stability" in the README.
- Tape format version 1 is frozen: every 1.x release loads tapes written by
  0.1 and 0.2. A tape recorded by 0.1.0.dev0 is now a test fixture
  (`tests/test_compatibility.py`), and it loads, replays and compares.

### Packaging
- `pip install samanta`. Classifier "Production/Stable", project URLs, a
  maintainer, `SECURITY.md` and `scripts/` included in the sdist. README
  links are absolute so they work on PyPI.
- `.github/workflows/release.yml` builds the sdist and wheel, runs
  `twine check --strict`, checks that the tag matches the version,
  smoke-tests the installed wheel, and publishes with PyPI Trusted
  Publishing (no stored token): to TestPyPI on a manual run and to PyPI when
  a GitHub Release is published. See [docs/releasing.md](docs/releasing.md).
- Verified minimum dependencies: the suite passes with `packaging==23.0`;
  the pytest plugin works with pytest 7.0 and newer.

### Fixed
- `docs/api-reference.md` listed replay statuses in uppercase and gave
  `ReplayReport` a `summary` attribute. Statuses are the lowercase strings
  `"match"`, `"changed"` and so on (the text report prints them in
  uppercase), and the counts are `count(status)` and `to_dict()["summary"]`.

## 0.2.0.dev0 (development version, not released)

SURFACE and FLOOR, completion of the recording and replay core, a second
security audit, and cross-platform CI. Every defect, with its regression
test: [docs/audit-0.2.md](docs/audit-0.2.md).

### Added
- **SURFACE** (`samanta surface`, `samanta.analyze_surface`): a static,
  scope-aware map of the third-party APIs a project names. Covers imports,
  aliases, attribute chains, constructors and method calls on instances
  typed from constructors, annotations, `with`, return annotations and
  `self.x`, as well as constant `getattr` / `importlib.import_module`. Each
  API is checked against the installed version through a static index
  (found / missing / unknown, re-exports followed, call signatures checked),
  with file:line locations. Unresolved references are listed with reasons,
  and the report includes coverage, undeclared imports, potentially unused
  dependencies and unmapped imports. `--tape` merges recorded calls as
  observed usage. Text and JSON output. [docs/surface.md](docs/surface.md)
- **FLOOR** (`samanta floor`, `samanta.analyze_floor`): checks declared
  minimum versions against the APIs used, including the keyword arguments
  and positional counts of calls. Releases come from the PyPI JSON API
  (HTTPS, SHA-256 verified, size-capped) or `--find-links`. Wheels and sdists
  are read in memory and never extracted or executed. Parsed API snapshots
  are cached in SQLite, and `--offline` works from the cache. A binary search
  with direct boundary checks gives `VERIFIED`, `TOO_LOW`, `OVER_TIGHT`,
  `PARTIALLY_ANALYZABLE` or `UNKNOWN`, each with evidence. Also included:
  removal detection against newer releases, `--explain` (introduction
  version of every API), `--strict`, and JSON output.
  [docs/floor.md](docs/floor.md)
- Shared static API index (`samanta.analyzers.api_index`) and release
  sources/cache (`samanta.analyzers.releases`).
- Generators and async generators: yielded items and how the stream ended
  are recorded (`stream`) and replayed; `async def` functions are recorded
  and replayed on a fresh event loop. Generators driven with
  `send()`/`throw()` are recorded but not replayed.
- Object reconstruction for method replay now covers objects returned inside
  lists, tuples and dicts, objects held in attributes of returned objects,
  and objects yielded by generators (`produced_path`). Changed result shapes
  skip dependent calls with the reason.
- Per-test replay: `samanta replay --context TEST_ID` (exact or glob; producer
  calls are included automatically); `samanta report --context` and
  `--list-contexts`.
- JUnit XML: `samanta replay --junit FILE`, `samanta compare --junit FILE`.
- `--format json` for `deps`, `report`, `replay`, `compare`, `surface`, `floor`.
  Every JSON document carries `kind` and `samanta_version`. With
  `--format json`, messages go to stderr.
- Reports: call kinds in recording summaries, per-result notes in replay,
  stream comparison in `compare`.
- Side-effect category `native` (informational: `ctypes` use). The tape
  records `threads_started`. A background guard polices other threads
  during replay, and module imports during replay are guarded.
- Warning-attribution self-check, stored in tapes as
  `metadata.warning_attribution`.
- Configuration: `analysis_exclude`, `index_url`, `find_links`, `cache_dir`;
  `SAMANTA_CACHE_DIR`.
- CI: dependency caching, pinned actions on Node 24, failed-test
  annotations from JUnit, and a wheel built, installed and smoke-tested in
  all 12 OS × Python jobs (`scripts/wheel_smoke.py`).
- Docs: surface.md, floor.md, api-reference.md, limitations.md,
  audit-0.2.md, SECURITY.md. Example: `examples/dependency_intelligence`.
- `network` pytest marker. Real-PyPI tests run only with
  `SAMANTA_NETWORK_TESTS=1`.

### Fixed
- CI flake on Linux: tests rewrote library sources within the same second
  and CPython served stale bytecode (audit A1).
- Python 3.11: threads started and joined inside a call were not counted
  (audit A2).
- Security (audit S1 to S10): a crafted tape could name a standard-library
  module as its package and replay `nt:getpid`. The built-in `key=value`
  redaction pattern was quadratic. Unsafe user and tape regular expressions
  were accepted. Tape limits and nesting were unbounded. Import-time side
  effects and library threads escaped the replay guard. Library output could
  forge isolation protocol events. Full-string hashes of long strings could
  fingerprint secrets. `ctypes` use was invisible. Warning attribution was
  not self-checked.
- `pytest --samanta-record` ignored `capture_effects` and `max_calls`.
- `samanta deps --format json` had no `kind` / `samanta_version`.

### Changed
- Version 0.2.0.dev0. Tape format stays at version 1: all new fields are
  optional.
- Functions returning generators are now recorded as streams and replayed,
  instead of being marked not replayable (supersedes audit-0.1 finding 19).
- `samanta` imports its submodules lazily, so `samanta --version` and
  `import samanta` are faster.

### Test results
Run locally before handing over (GitHub Actions has not run this code yet):

- Windows 11, CPython 3.11.18, 3.12.16, 3.13.9 and 3.14.5: 414 passed and
  1 skipped (the opt-in network test) on each.
- Ubuntu under WSL, CPython 3.11, 3.12, 3.13 and 3.14 (uv-managed): 414
  passed and 1 skipped on each. 3.13 was repeated 10 times with 0 failures.
- Wheel and sdist build; installed-wheel smoke test (`scripts/wheel_smoke.py`)
  passed on Windows with 3.11 and 3.13, and on Linux with 3.14.
- Network test against the real PyPI (`-m network`): passed.
- macOS: not run locally. CI covers it.

## 0.1.0.dev0 hardening (pushed as commit 418ca04, not released)

Hardening and validation phase. Details of every defect: docs/audit-0.1.md.

### Added
- Side-effect recording per call (file reads/writes, network, subprocesses,
  SQLite, environment) using PEP 578 audit hooks; `capture_effects` option.
- Replay safety policy: calls with recorded side effects other than file
  reads are skipped unless `--allow CATEGORY`; a runtime guard blocks
  disallowed operations during replay (new statuses `BLOCKED`, and `CHANGED`
  with an `effects` difference when a library starts doing something new).
- Replay of method calls on objects created by recorded calls (object
  lineage, `produced_by`, state verification before each call, `receiver_after`).
- `samanta replay --isolate [--timeout S]`: replay in a child process; new
  statuses `TIMEOUT`, `CRASHED`.
- New status `ERROR` for calls SAMANTA itself could not replay; exit code 3
  for internal errors, 130 for Ctrl+C.
- Value-based secret redaction (`redact_values`, `redact_patterns`),
  `call_repr`, `max_calls` options; `auth` added to default `redact_keys`.
- Warnings after `samanta record` when nothing was recorded, a package was
  never imported, or calls were dropped.
- GitHub Actions workflow: lint, tests on Linux/macOS/Windows × 3.11–3.14,
  wheel build and smoke test. Not yet run.
- docs/replay-safety.md, docs/audit-0.1.md, docs/experiments/audit_hook_probe.py.

### Fixed
- Wrappers kept by user code after a recording did not record in later
  recordings; wrappers copied into lazily imported modules were not restored.
- Instrumentation could break imports (objects lying about `__class__`,
  metaclasses refusing `setattr`); a failed start could leave hooks installed.
- Modules reloaded during a recording were no longer instrumented.
- Tapes could not be saved when values contained huge integers or lone
  surrogates (the recording was lost).
- Replay could be pointed by a crafted tape at objects outside the recorded
  packages (`pkg:os.system`, a classmethod receiver naming another module).
- Malformed tapes crashed the CLI with tracebacks; unreadable files in
  `samanta tapes` aborted the listing.
- Memory addresses inside exception and warning messages produced false
  `CHANGED` results.
- Warnings raised by other threads were attributed to the recorded call.
- `max_tokens`-style quantities were redacted; `auth=(user, password)` was not.
- Decoding could trigger a module's `__getattr__`; enum tags accepted non-enum
  classes; datetime `fold`, non-fixed tzinfo and composite flags were lossy.
- Errors in SAMANTA's own error reporting could propagate into the program.
- Sorting very large sets made encoding slow.
- Ctrl+C during replay was swallowed and recorded as an outcome.
- Malformed `pyproject.toml` / requirements files crashed `samanta init`/`deps`.
- `--tape` accepted names such as `C:evil` that escape the tape directory.
- `samanta record --help` printed an error instead of help.
- Functions returning generators were marked replayable although only the
  generator's repr was compared.

## 0.1.0.dev0 (first development release, not published)

### Added
- Recording engine: import-hook + attribute-wrapping instrumentation of
  configured packages; records calls from first-party code with arguments,
  return values, exceptions, warnings, caller location, thread, duration,
  parent call and pytest context.
- Faithful warning handling: correct `stacklevel` attribution through
  SAMANTA's wrappers, all warnings recorded, display unchanged under the
  program's filters.
- Safe JSON serialization with exact round-tripping of plain data, object
  summaries, limits, cycle detection and redaction of sensitive keys.
- JSON tape format v1 with atomic writes and validation on load.
- Replay engine with fnmatch filtering, determinism checks and strict mode.
- Tape-vs-tape comparison.
- Dependency metadata detection (pyproject dependencies, extras, PEP 735
  groups, requirements files).
- CLI: `init`, `deps`, `record`, `report`, `tapes`, `replay`, `compare`.
- pytest plugin: `--samanta-record`, `--samanta-tape`, `--samanta-package`.
- Examples: basic recording, programmatic API, pytest session, version drift.
