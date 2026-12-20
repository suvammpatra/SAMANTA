# Roadmap

Status legend: **done** = implemented, tested and documented; **next** = the
priority for the following sprint; **planned** = in scope, not started.

## Phase 1: Foundation and recording (done)

* Package, CLI (`init`, `deps`, `record`, `report`, `tapes`), configuration (done)
* Dependency metadata detection: pyproject runtime deps, extras, PEP 735 groups, requirements files; installed versions, specifier satisfaction, markers, import names (done)
* Recording engine: import hook + attribute wrapping, first-party detection, args/returns/exceptions, warnings with faithful re-display, async and threads, callbacks (`parent_id`) (done)
* Safe JSON serialization with limits, cycles and redaction (done)
* Tape storage and recording reports (done)

## Phase 2: Replay and comparison (done, hardened)

* Replay engine for functions, constructors, static and class methods (done)
* Replay of method calls on objects created by recorded calls, through object
  lineage with state verification (done, hardening phase)
* Side-effect recording and replay policy/guard via audit hooks (done, hardening phase)
* `--isolate` / `--timeout` replay in a child process (done, hardening phase)
* Deterministic comparison, nondeterminism detection, strict mode (done)
* Tape-vs-tape comparison (done)
* pytest plugin: `--samanta-record`, per-test context (done)
* CI workflow for Linux/macOS/Windows × Python 3.11–3.14 (written; **not yet
  run**, needs the repository on GitHub). Locally verified on Windows only.
* **next**: run CI on all three platforms and fix what it finds; Linux and
  macOS have never executed the suite.
* **next**: lineage for objects that recorded calls return *inside
  containers* (a list of objects) or that are reached through properties
  (not instrumented). Today only an object returned directly by a recorded
  call, or constructed by one, can be rebuilt.
* planned: per-test replay (`samanta replay --context "tests/test_x.py::*"`).
* planned: JUnit/SARIF output for CI annotations.
* planned: optional OS-level sandboxing for replay (containers / seccomp /
  Windows job objects) for untrusted tapes; out of scope for a pure-Python
  guard.

## Phase 3: Dependency intelligence (planned)

* **SURFACE**: which third-party APIs a project actually uses. Inputs are
  tapes (dynamic: what ran) plus static import/attribute analysis of the
  project (what could run). Report per package: used modules, functions,
  classes and methods, with call sites.
* **FLOOR**: is the declared minimum version too low? Take the API surface,
  check each used name against older releases of the package (installed into
  throwaway environments, or via their metadata/stubs), and find the oldest
  version providing all of it. Then replay the tape against candidate floor
  versions to confirm behaviour.
* **Cross-version compatibility infrastructure**: a runner that creates
  isolated environments per dependency version (via `uv`), replays a tape in
  each, and aggregates the results into a compatibility matrix.

## Known gaps to revisit

* Operator dunders (`__eq__`, `__lt__`, `__getitem__`, ...) and properties are not instrumented.
* Objects exposed via module `__getattr__` (lazy attributes) are not instrumented.
* Warnings and side effects in async calls are not captured.
* Side effects of threads started by a library, and of native code that does
  its own I/O, are not observed (see replay-safety.md).
* Isolated replay starts a fresh interpreter for every crash or timeout;
  heavy imports make that slow.
* Tapes are single JSON documents; very large recordings may need a streaming (JSON Lines) variant.
