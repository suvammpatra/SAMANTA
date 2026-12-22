# Roadmap

Status legend: **done** = implemented, tested and documented; **next** = the
priority for the following sprint; **planned** = in scope, not started.

## Phase 1: Foundation and recording (done)

* Package, CLI (`init`, `deps`, `record`, `report`, `tapes`), configuration (done)
* Dependency metadata detection: pyproject runtime deps, extras, PEP 735 groups, requirements files; installed versions, specifier satisfaction, markers, import names (done)
* Recording engine: import hook + attribute wrapping, first-party detection, args/returns/exceptions, warnings with faithful re-display, threads, callbacks (`parent_id`) (done)
* Generators and async generators recorded as streams (items, ending); `async def` results (done, 0.2)
* Safe JSON serialization with limits, cycles and redaction; linear-time value patterns and checked user patterns (done, 0.2)
* Tape storage and recording reports; JSON summaries (done)

## Phase 2: Replay and comparison (done)

* Replay of functions, constructors, static and class methods (done)
* Method calls on rebuilt objects: returned, constructed, inside lists/dicts,
  in attributes, yielded by generators; state verified before each call (done, 0.2)
* Generator and async replay (done, 0.2)
* Side-effect recording, replay policy and guard; import-time and background-thread guards (done, 0.2)
* `--isolate` / `--timeout` replay in a child process, with an authenticated protocol (done, 0.2)
* Deterministic comparison, nondeterminism detection, strict mode, tape-vs-tape comparison (done)
* pytest plugin with per-test context; `replay --context`; `report --context` / `--list-contexts` (done, 0.2)
* JUnit XML (`replay --junit`, `compare --junit`) and `--format json` everywhere (done, 0.2)
* CI on Linux/macOS/Windows × Python 3.11 to 3.14, with a wheel smoke test in every job (done, 0.2)
* planned: SARIF output.
* planned: optional OS-level sandboxing for replay of untrusted tapes
  (containers, seccomp, Windows job objects). This is out of reach for a
  pure-Python guard.

## Phase 3: Dependency intelligence (done: SURFACE, FLOOR)

* **SURFACE** (done, 0.2): static, scope-aware map of the third-party APIs a
  project names, checked against the installed versions, with unresolved
  references, coverage, undeclared/unused dependencies, and tapes merged
  in as observed usage. [surface.md](surface.md)
* **FLOOR** (done, 0.2): declared minimum versions checked against
  historical releases (PyPI JSON API or a local directory). Archives are read
  safely, API snapshots are cached in SQLite, and verdicts carry evidence.
  [floor.md](floor.md)
* **next**: behavioural confirmation of a floor: create a throwaway
  environment with the inferred (or declared) floor installed (via `uv`),
  replay a tape there, and report behaviour changes next to the API verdict.
* **next**: cross-version compatibility matrix: replay a tape across N
  versions of a dependency and aggregate the results.
* planned: `samanta floor --fix` to propose (and, when asked, write) corrected
  lower bounds. It needs a TOML-preserving editor and an explicit
  confirmation step.
* planned: consider `Requires-Python` when choosing floor candidates.
* planned: richer static typing in SURFACE (typeshed stubs for return types,
  simple flow analysis through containers).

## Phase 4: Upgrade intelligence (2.0, release candidate 2.0.0rc1)

Implemented on the `samanta-2.0` branch, tested and documented; not yet
released. Design: [design/samanta-2.0-blueprint.md](design/samanta-2.0-blueprint.md).

* BREAK, DEPENDENCY GRAPH, COVERAGE (M1, M2) ([break.md](break.md),
  [graph.md](graph.md), [coverage.md](coverage.md))
* SECURITY, RISK, ADVISOR, AUTO-FIX, REGRESSION, CHANGE-MAP, ECOSYSTEM,
  PREDICT, and the UPGRADE pipeline (M3–M8)
* Agent interface and a read-only MCP server ([agent.md](agent.md),
  [mcp.md](mcp.md))
* **next** (before 2.0.0 final): the 12-combination CI run on this code,
  including macOS.
* planned: ADVISOR's `tested` level, which means installing a candidate in a
  throwaway environment and running the project's tests or replaying its
  tapes. This is the same mechanism as floor confirmation above.
* planned: `poetry.lock` / `Pipfile.lock` in the graph; an MCP HTTP
  transport.

## Known gaps to revisit

* Operator dunders (`__eq__`, `__lt__`, `__getitem__`, ...) and properties are
  not instrumented.
* Objects exposed via module `__getattr__` (lazy attributes) are not instrumented.
* Side effects and warnings inside async code are not recorded (replay
  still guards them).
* Native code doing its own I/O, and writes on already-open handles, are not
  observed (see [replay-safety.md](replay-safety.md)).
* Isolated replay starts a fresh interpreter for every crash or timeout.
  Heavy imports make that slow.
* Tapes are single JSON documents. Very large recordings may need a
  streaming (JSON Lines) variant.
* FLOOR's 200 MB download cap excludes very large wheels.
