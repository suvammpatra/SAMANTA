# Changelog

All notable changes to SAMANTA are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow PEP 440 and, from 1.0.0, semantic versioning
(see "Stability" in the README).

## 2.0.0

The final 2.0 release: M1 to M8 of the 2.0 blueprint, from the `samanta-2.0`
branch. Nothing from 1.x is removed; see
[docs/migration-1-to-2.md](docs/migration-1-to-2.md). Tape format stays at
version 1. Release notes: [docs/releases/2.0.0.md](docs/releases/2.0.0.md).

The release candidate 2.0.0rc1 (published to TestPyPI only) contained
everything below except the entries under "Changes since 2.0.0rc1".

### Changes since 2.0.0rc1
- Version `2.0.0` and classifier "Development Status :: 5 - Production/Stable"
  (2.0.0rc1 declared "4 - Beta").
- The commands, Python names and JSON added in 2.0 are now covered by the
  stability contract (semantic versioning; see "Stability" in the README).
- `samanta --help` describes SAMANTA 2.0 (behavioural compatibility, the
  dependency graph, vulnerabilities, upgrade risk, recommendations, fixes and
  the agent interface) instead of only the 1.x engines.
- The sdist `include` patterns are anchored to the project root. Unanchored,
  `samanta` and `LICENSE` also matched inside a virtual environment created
  in the checkout, so a local `uv build` could put that environment's files
  in the sdist. Builds from a clean checkout, as in the release workflow,
  were not affected.

### Added (M1)
- **BREAK** (`samanta break`, `samanta.analyze_break`): the changes between
  two releases of a dependency that affect the project, with file:line
  locations. Codes: `api-removed`, `call-incompatible`, `kind-changed`,
  `signature-changed`, `default-changed`, `api-deprecated`,
  `api-unverifiable`, `call-unverifiable`, `api-added`. `--all-changes`
  lists the whole public API diff. Releases are parsed, never executed.
  See [docs/break.md](docs/break.md).
- The shared evidence model `samanta.evidence` (`Finding`, `Evidence`,
  `Location`; certainty and severity; stable content-hash ids). See
  [docs/evidence-model.md](docs/evidence-model.md).
- Release snapshots record parameter defaults and static deprecations
  (snapshot format 2).

### Added (M2)
- **DEPENDENCY GRAPH** (`samanta graph`, `samanta.build_graph`):
  - direct and transitive dependencies; every edge is `declared`,
    `installed`, `resolved` (from `uv.lock` / `pylock.toml`) or `inferred`
    (imported, not declared);
  - extras and markers;
  - problems: missing, constraint violated, undeclared, lock drift,
    duplicate installation, cycle, invalid metadata;
  - queries: `--why`, `--dependency`, `allowed()` and `dependents()` for
    upgrade impact.

  See [docs/graph.md](docs/graph.md).
- **COVERAGE** (`samanta coverage`, `samanta.analyze_coverage`):
  - dependency API coverage, not test coverage;
  - APIs classified as `STATIC_AND_DYNAMIC`, `STATIC_ONLY` or
    `DYNAMIC_ONLY`, with `UNRESOLVED` reference sites counted separately;
  - defined metrics;
  - BREAK integration: `affected-api-unobserved`, raised only when tapes
    exist.

  See [docs/coverage.md](docs/coverage.md).
- **Agent interface** (`samanta agent`, `samanta.inspect_project`,
  `samanta.agent`):
  - one saved state, then compact JSON answers: summary, paginated
    findings, one finding with its evidence, one dependency, graph
    neighbourhood, coverage, export;
  - stable finding ids, deduplicated evidence, `--changed-since`;
  - a staleness flag on every answer;
  - cursors bound to the state and the filters (`stale-cursor`);
  - reuse of unchanged BREAK runs;
  - structured errors with exit code 2; read-only.

  See [docs/agent.md](docs/agent.md).
- **JSON Schemas** for the agent, graph, coverage and error documents
  (`samanta agent schema`, `samanta.schemas`, a standard-library validator).
  See [docs/schemas.md](docs/schemas.md).
- **BREAK `keyword-absorbed`** (possible, medium): a call passes a keyword
  the baseline declared and the target accepts only through `**kwargs`.
- `analyze_break(..., remap=)`: map usage against the baseline release even
  when a SURFACE report is passed in. The agent uses it, so agent and CLI
  BREAK results agree.
- **Benchmarks** (`benchmarks/`):
  - BREAK accuracy against hand-verified real releases, with an
    independent checker for the ground truth;
  - token efficiency of the agent outputs (tiktoken `cl100k_base`);
  - performance, including a large environment.

  Results and methodology are in [docs/benchmarks.md](docs/benchmarks.md).
- `[tool.samanta] analysis_exclude` in this repository's own `pyproject.toml`
  for the benchmark projects.

### Added (M3–M8)
- **SECURITY** (`samanta security`, `samanta.analyze_security`):
  - known vulnerabilities of the installed (or given) versions, from OSV
    (`api.osv.dev`, HTTPS) or an imported OSV export (`--import-advisories`,
    with `--advisories-sha256`), kept in a local SQLite store for offline
    use;
  - exposure per vulnerability: `version-affected`, `imported`,
    `api-referenced` (SURFACE), `runtime-observed` (tapes);
  - remediation: the lowest fixed release above the installed one, or the
    reason there is none.

  See [docs/security-intelligence.md](docs/security-intelligence.md).
- **RISK** (`samanta risk`, `samanta.assess_risk`): a deterministic band per
  dependency and for the project (LOW, MEDIUM, HIGH, or UNASSESSED without
  evidence).
  - Every point cites its findings. Unknowns and estimates are listed and
    never scored.
  - Policies `default`, `strict`, `security-first` or a JSON file
    (`risk_policy` in configuration).
  - `--compare` against a saved report.

  See [docs/risk.md](docs/risk.md).
- **ADVISOR** (`samanta advise`, `samanta.advise`):
  - candidate versions (not yanked) filtered by `Requires-Python`, by
    other packages' requirements on the dependency, and by advisories. The
    project's own constraint becomes a migration action, not a rejection;
  - the best candidates evaluated with BREAK, ECOSYSTEM and RISK;
  - a verification level per candidate (`tested` is never claimed) and a
    reason for every rejection.

  See [docs/advisor.md](docs/advisor.md).
- **AUTO-FIX** (`samanta fix`, `samanta.plan_fixes`, `apply_plan`):
  - reviewable plans with unified diffs: constraint edits for an upgrade or
    a security floor, and renames only where a release documents the
    replacement;
  - everything else listed as manual with a reason;
  - `--validate` re-analyses a patched copy;
  - `--apply` needs confirmation (or `--yes`), checks hashes and paths,
    writes atomically and keeps a backup for `--restore`.

  See [docs/auto-fix.md](docs/auto-fix.md).
- **REGRESSION** (`samanta regression`): behaviour changes between two
  tapes, or a tape and its replay, grouped by dependency. Changes a BREAK
  finding names are marked as explained. [docs/regression.md](docs/regression.md)
- **CHANGE-MAP** (`samanta changes`): an upgrade's changes per file and
  per API, with the release that introduced each.
  [docs/change-map.md](docs/change-map.md)
- **ECOSYSTEM** (`samanta ecosystem`): dependency concentration, release
  activity and the target's own requirements. No health score.
  **PREDICT** (`samanta predict`): labelled estimates (certainty
  `estimate`) from stated rules, never scored.
  [docs/ecosystem-and-predict.md](docs/ecosystem-and-predict.md)
- **UPGRADE** (`samanta upgrade DIST --to V`, `samanta.plan_upgrade`): every
  engine for one upgrade, one report. It keeps the current state
  (`current_vulnerabilities`, `current_state`) apart from the upgrade's
  risk. [docs/upgrade.md](docs/upgrade.md)
- **Agent interface:**
  - `agent inspect --security --advise --changes --regression ...` runs
    the upgrade engines once;
  - new queries `risk`, `advice`, `security`, `fixes`, `changes`,
    `regression`, `ecosystem`, `predict`, and `file PATH` (everything
    known about one source file);
  - `not-run` errors for engines that were not run.
- **MCP server** (`samanta mcp`): the agent queries as MCP tools over stdio
  (JSON-RPC 2.0, standard library only). It is read-only (`samanta_inspect`
  only with `--allow-inspect`) and caps response size. Request lines are
  limited to 1 MiB and to 64 levels of nesting. [docs/mcp.md](docs/mcp.md)
- JSON Schemas for every new document kind; every 2.0 document is
  validated in the tests.
- Release listings record upload times. Release snapshots record
  `Requires-Dist` / `Requires-Python` from the archive's metadata
  (snapshot format 4).
- Benchmarks:
  - SECURITY accuracy against the projects' own changelogs;
  - the token benchmark's baseline now covers every engine report, with
    `--upgrade-engines`;
  - performance adds SECURITY, RISK, ECOSYSTEM, MCP and agent queries.
- `wheel_smoke.py` exercises SECURITY, UPGRADE, RISK, AUTO-FIX, the
  agent queries and MCP from the installed wheel.

### Fixed
- MCP: a message nested deeper than the JSON decoder could handle was a
  parse error (`-32700`) only because the decoder failed. From Python 3.14
  the decoder is limited by the C stack instead of the recursion limit, so
  on Linux and macOS a 100,000-level array decoded and was answered as an
  unsupported batch (`-32600`): the CI failure on Ubuntu and macOS with
  Python 3.14. Nesting deeper than 64 levels is now a parse error on every
  Python version and platform, checked without recursion.
- Bounded reads (`read(limit + 1)`) allocated their whole limit up front:
  200 MB for every release download (FLOOR, BREAK), 50 MB per release
  listing and 5 MB per source file in an sdist, whatever the real size.
  They now read in 1 MiB chunks (`releases.read_limited`). This predates
  2.0; it was found by the 2.0 performance benchmark.
- SURFACE never bound the names of decorated functions:
  - `@click.group() def cli` followed by `cli.resultcallback()` was
    silently dropped, neither named nor reported as unresolved;
  - decorated names now take the type from the decorator's annotations
    (`Callable[..., X]` return annotations are indexed, snapshot format 3);
  - otherwise, attribute uses on them are reported as unresolved.

  Found by the real click 8.0 → 8.1 benchmark case.
- The release index resolved `pkg.name` to the submodule `pkg/name.py` even
  when `pkg/__init__.py` binds `name` to something else, as `from pkg.name
  import name` does. Python gives the bound object, and now SAMANTA does
  too.
- `t.Optional[X]` (an aliased `typing` module) was not unwrapped in return
  annotations.
- Agent BREAK reuse was keyed on the installed usage only:
  - it could reuse a result after an edit that changes BREAK's mapping
    against the baseline release (a dependency that is not installed), or
    after the release index format changed;
  - it is now keyed on the whole input fingerprint (sources, dependency
    files, tapes, including tapes passed directly), the SAMANTA version and
    the snapshot format.
- `agent inspect` passed its SURFACE report to BREAK without re-mapping it
  against the baseline release, so the agent could miss findings that
  `samanta break` reports for dependencies that are not installed.
- The agent state embedded the graph and coverage documents with their
  findings, duplicating every graph and coverage finding and its evidence.
  They now carry `finding_ids`.
- Agent queries:
  - an unknown `--engine` or `--code` returned an empty list instead of an
    error;
  - a cursor past the end returned an empty page;
  - a cursor from an earlier state or other filters silently shifted the
    page.
- Only `agent summary` reported staleness; every query answer now carries
  `stale`.
- Large environments: every analysis cleared the import-name cache and
  rebuilt it through `importlib.metadata.packages_distributions()`, which
  stats every installed file. The graph also parsed the METADATA of every
  installed distribution several times. The fixes:
  - the index is now cached per environment state and built from
    `top_level.txt` / RECORD;
  - the graph looks up only reachable distributions, by name, and parses
    each METADATA once.

  With 415 installed distributions, `agent inspect` went from 5.8 s to
  0.28 s ([docs/benchmarks.md](docs/benchmarks.md#performance)).
- SURFACE counted a tape given twice twice. It now merges it once with a
  note, and notes tapes that hit their `max_calls` limit (counts are lower
  bounds).
- The graph's text output did not distinguish `inferred` edges from
  declared ones. They are now labelled, and `--why` marks inferred hops.
- SURFACE and FLOOR were silent when `pyproject.toml` could not be parsed
  (for example a UTF-8 BOM). It is now reported in `notes`.
- `examples/basic_recording/README.md` said method calls are skipped on
  replay. They match: the receiver is rebuilt.

### Changed
- Version `2.0.0`. During the release candidate it was `2.0.0rc1`, with the
  classifier "4 - Beta"; 2.0.0 declares "5 - Production/Stable", as 1.0.0 did.
- `samanta.evidence.Finding` has a `data` field (engine-specific details,
  not part of the id).
- `samanta.storage.metadata.import_name_index` is no longer an
  `lru_cache`; use `clear_caches()`.

### Not implemented
- `poetry.lock` / `Pipfile.lock` in the graph.
- An MCP HTTP transport, resources and prompts.
- Running a project's test suite against a candidate version (ADVISOR's
  `tested` level).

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
