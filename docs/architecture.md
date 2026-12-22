# SAMANTA architecture

This document explains how SAMANTA works, why it works that way, and where
its limits are. Every claim about behaviour here is backed by a test in
`tests/` or by an experiment whose output is reproduced below.

## Package layout

```
samanta/
  __init__.py              public API (lazy): record, Recorder, replay, compare, load_tape, Tape,
                           analyze_surface, analyze_floor; (2.0) analyze_break, build_graph,
                           analyze_coverage, inspect_project, analyze_security, analyze_changes,
                           analyze_regression, analyze_ecosystem, predict_upgrade, assess_risk, advise,
                           plan_fixes, apply_plan, plan_upgrade
  __main__.py              python -m samanta
  cli.py                   argparse CLI (init, deps, record, report, tapes, replay, compare, surface, floor);
                           registers the 2.0 commands from commands/
  config.py                samanta.toml / [tool.samanta] loading and validation
  reporting.py             text, JSON summaries and JUnit XML for the 1.x commands
  evidence.py              (2.0) Finding / Evidence / Location: the evidence model shared by the intelligence engines
  schemas.py               (2.0) JSON Schemas of every 2.0 document; a stdlib validator
  commands/                (2.0) one module per new CLI command (break, graph, coverage, security, changes, regression,
                           ecosystem, predict, risk, advise, fix, upgrade, agent, mcp); _common.py shared options
  reports/                 (2.0) text formatters for the new commands (intelligence.py: the upgrade engines)
  upgrade/
    coverage.py            (2.0) COVERAGE: SURFACE x tapes x BREAK x graph, per-API classification and metrics
    security.py            (2.0) SECURITY: installed (or given) versions x OSV advisories, exposure, remediation
    change_map.py          (2.0) CHANGE-MAP: per-file / per-API map of an upgrade's changes, release that introduced each
    regression.py          (2.0) REGRESSION: tape-vs-tape (or replay) behaviour changes by dependency, explained by BREAK
    ecosystem.py           (2.0) ECOSYSTEM: concentration, release activity, target constraints (no health score)
    predict.py             (2.0) PREDICT: labelled estimates (certainty "estimate"), never scored
    risk.py                (2.0) RISK: deterministic, explained bands from findings; policies; history comparison
    advisor.py             (2.0) ADVISOR: candidate versions, filters, evaluation (BREAK/ECOSYSTEM/RISK), verification levels
    fix.py                 (2.0) AUTO-FIX: edit plans, unified diffs, validation on a copy, approved apply, backup/restore
    plan.py                (2.0) the upgrade pipeline: every engine for one upgrade, one report
  agent/
    state.py               (2.0) inspect_project: runs the engines, builds the saved state (findings, evidence table,
                           reuse keys, staleness); FLOOR adapter to findings; AgentError
    query.py               (2.0) read-only queries over a saved state: summary, findings (paginated), show, dependency,
                           graph, coverage, export, risk, advice, security, fixes, changes, regression, ecosystem,
                           predict, file
    mcp.py                 (2.0) MCP server (JSON-RPC 2.0 over stdio, standard library only) over the same queries
  core/
    instrumentation.py     import hook, attribute wrapping, caller-frame classification, wrapper trampoline
    recorder.py            Recorder: call records, tape construction
    outcome.py             executing a call; warning capture and faithful re-display
    serializer.py          safe JSON encoding/decoding of Python values; secret redaction
    effects.py             side-effect observation and the replay guard (PEP 578 audit hooks)
    replay.py              replay engine: policy, target resolution, object lineage
    isolation.py           replay in a child process (--isolate, --timeout)
    comparator.py          outcome diffing; tape-vs-tape comparison
    runner.py              run `python script.py` / `-m mod` / console scripts in-process
  analyzers/
    dependency.py          declared-dependency detection (pyproject, extras, groups, requirements)
    api_index.py           static API index of a distribution (ast only): names, kinds, signatures, re-exports
    api_surface.py         SURFACE: scope-aware analysis of the project's references to dependencies
    releases.py            release listings (PyPI JSON API, local dirs), safe archive reading, SQLite cache
    dependency_floor.py    FLOOR: requirements from SURFACE checked against historical snapshots
    api_diff.py            (2.0) API DIFF: public-API and signature diff of two snapshots, as data
    breaking.py            (2.0) BREAK: API DIFF mapped onto the project's SURFACE usage, as findings
    graph.py               (2.0) DEPENDENCY GRAPH: declared / installed / resolved / inferred edges, problems, queries
    advisories.py          (2.0) OSV advisories: parsing, range evaluation, CVSS v3 scoring, alias groups, SQLite store
  storage/
    tape.py                tape file format, atomic save, lookup
    metadata.py            environment and package-version metadata
  integrations/
    pytest_plugin.py       --samanta-record and per-test context labels
```

Deviations from the originally suggested layout, and why:

* `analyzers/api_index.py` and `analyzers/releases.py` were added in 0.2.
  SURFACE and FLOOR need the same answer, "does this name exist, and with
  which signature?", for the installed version and for historical
  releases. So one static index serves both, fed by different sources (the
  installed `RECORD`, or an archive in memory).
* `core/outcome.py` and `core/runner.py` were added: call execution (shared by
  record and replay) and in-process command execution are separate concerns.
* `core/effects.py` and `core/isolation.py` were added in the hardening phase:
  side-effect policy and process isolation are independent of the replay
  algorithm and are tested separately.
* `reporting.py` keeps all text formatting out of the engine modules.
* SQLite is used in two places, both persistent indexes across runs:
  - FLOOR's cache of release listings and parsed API snapshots
    (`releases.ApiCache`), keyed by distribution, version and import roots;
  - in 2.0, the advisory store (`advisories.AdvisoryStore`), keyed by
    advisory id and package.

  Every query is parameterized. Tapes remain single JSON files.

## Recording pipeline

```
samanta record -- CMD
   │
   ├─ config.load_config()           packages, project roots, limits
   ├─ Recorder.start()
   │     └─ Instrumenter.install()
   │          ├─ wrap already-imported modules of the configured packages
   │          └─ insert meta-path finder: wrap each matching module after it executes
   ├─ runner.run(CMD)                same interpreter: runpy / console-script entry point
   │     └─ user code calls lib.f(...)
   │           └─ wrapper (trampoline frame)
   │                ├─ caller is first-party?  no → call original, done
   │                ├─ Recorder.before()   encode args (before the call), replayability,
   │                │                      push an EffectMonitor
   │                ├─ WarningCapture       call original from this frame
   │                └─ Recorder.after()    encode outcome, warnings, effects, receiver state;
   │                                       remember which call produced the returned object
   └─ Recorder.stop()                restore attributes, build Tape, save JSON atomically
```

### Instrumentation technique, and the experiment behind it

The candidates were sys.setprofile, `sys.monitoring` (PEP 669) and attribute
wrapping. AST rewriting was rejected up front: it only sees code SAMANTA
compiles, it cannot see calls into C extensions, and it would mean rewriting
either the user's code or the library's.

`docs/experiments/instrumentation_probe.py` builds a throwaway package and
observes each technique. Output on CPython 3.13.9:

```
== sys.setprofile ==
   ('call', 'returns_none', None)
   ('return', 'returns_none', None)
   ('call', 'raises', None)
   ('return', 'raises', None)
   ('c_call', 'hexlify', '<args not provided>')
   ('c_return', 'hexlify', '<args not provided>')
   ('call', 'public', None)
   ('call', 'helper', None)
   ('return', 'helper', 2)
   ('return', 'public', 3)
  -> 'return' arg is None both for `return None` and for a raised exception:
     the profiler cannot tell a None result from an exception.
  -> C calls are visible but their arguments are not.
  -> internal helper() call is reported too; filtering needs caller analysis.
== sys.monitoring (PEP 669, Python 3.12+) ==
   ('CALL', 'hexlify', 'arg0=', b'ab')
  -> CALL events expose only the first argument; full argument lists of
     C calls are not available. Requires Python 3.12+ (SAMANTA targets 3.11+).
== attribute wrapping with caller-frame filtering ==
   ('public', (1,), 'returned', 3)
   ('returns_none', (), 'returned', None)
   ('raises', (), 'raised', 'ValueError')
   ('hexlify', (b'ab', b'-'), 'returned', b'61-62')
  -> full args, return values and exceptions are captured, C functions included.
  -> internal helper() call filtered out by caller-frame check.
  -> the reference bound BEFORE wrapping (early_binding(5)) is NOT recorded.
```

Decision: **attribute wrapping with caller-frame filtering**. It is the only
technique that captures complete arguments, return values and exceptions,
including for C functions, on Python 3.11. Its known blind spot (references
bound before wrapping) is covered by a test
(`test_names_bound_before_recording_are_not_observed`) and by starting the
recorder before the user's program in `samanta record`.

### What is wrapped

`Instrumenter.instrument_module` runs on each module of a configured package
(e.g. `requests`, `requests.api`, ...):

* public module-level Python functions and C builtins whose `__module__`
  belongs to the package. Re-exports of other packages' or the stdlib's
  objects are left alone;
* public classes defined in the package: public methods, `__init__`,
  `__call__`, static methods and class methods. Each is replaced *on the
  class*, so calls through instances are seen.

One function object always gets one wrapper, so `requests.get` and
`requests.api.get` share it. Wrappers are cached process-wide and are
*dispatching*: they look up the currently active recorder at call time
instead of holding a reference to the recorder that created them. A wrapper
that escaped one recording (`f = lib.f` kept by user code) therefore records
into the next recording, and does nothing outside recordings.

Instrumentation must never break the program being recorded. Attribute
checks use `type()` rather than `isinstance()` (objects can lie about
`__class__`), each attribute is wrapped inside its own error guard, and a
class whose metaclass refuses `setattr` is reported as skipped instead of
aborting the import. If `install()` fails half way, everything it did is
rolled back. Modules executed again (`importlib.reload`) are re-instrumented. Items that cannot be wrapped (C types whose
attributes are read-only, `lru_cache` wrappers, `NewType`, ...) are listed
in the tape's `instrumentation.skipped`.

### First-party detection

A wrapper records a call only when its *immediate caller's* code file is:

1. under one of the configured `project_roots` (default: the project
   directory), and
2. not inside the standard library, any site-packages directory, SAMANTA
   itself, or any instrumented package's own directory.

Rule 2 makes a `.venv` inside the project, or a vendored copy of the
library, behave correctly. Pseudo-files (`<string>`, `<stdin>`) are never
first-party. Library-internal calls (`requests.get` → `requests.request`) are
therefore not recorded. A callback from the library into user code that calls
the library again *is* recorded, with `parent_id` pointing at the outer call.

### Uninstallation

Every patch remembers the original raw class/module attribute (including
`staticmethod`/`classmethod` objects). `stop()` restores each attribute that
still holds SAMANTA's wrapper. If other code reassigned it meanwhile, it is
left alone and reported in the tape's `errors`. When a module of the package
already holds a wrapper (because it was imported during the recording and
copied the name, e.g. `from .core import add`), that attribute is registered
as a patch too, so `stop()` restores the original there as well. Wrappers
that escaped into user code become transparent pass-throughs when no
recording is active.

### The wrapper trampoline and warnings

Wrapper frames sit between the caller and the library. A library warning
issued with `warnings.warn(msg, DeprecationWarning, stacklevel=2)` would be
attributed to SAMANTA's frame instead of the user's line. That changes
which filters apply: Python's default filters show DeprecationWarning only
for `__main__`, so the warning would silently disappear. This was found
while running the version-drift example: the `DeprecationWarning` was
neither shown nor recorded.

Fix: the wrapper is compiled from source under a filename containing
`importlib` and `_bootstrap`. CPython's warnings machinery skips such frames
when resolving `stacklevel` (that is how it hides the import system). The
library is called directly from that frame. Verified on 3.11, 3.12, 3.13 and 3.14 (Windows) by
`test_warning_stacklevel_points_at_caller` and
`test_script_deprecation_warning_is_shown_like_without_samanta`. The
wrapper's source is registered with `linecache`, so tracebacks show it
readably and label it as SAMANTA's wrapper.

Warning capture (`core/outcome.py`):

* During a recorded call, `"error"` filters stay in force (a warning that
  would raise still raises inside the library). Every other filter becomes
  `"always"`, so all warnings are recorded, including ones the program's
  filters hide.
* Afterwards each warning is re-displayed under the program's real filters
  at its original location. Entering `catch_warnings` resets CPython's
  per-module warning registries, so `WarningDisplay` applies the
  `default`/`module`/`once` de-duplication itself. Tests check that
  `default` still shows once per location, `ignore` still hides, and `once`,
  `module` and `always` behave as without SAMANTA.
* Filters the library installs during the call are re-installed afterwards.
* `warnings` state is process-global: a lock lets one thread capture at a
  time. Calls in other threads during that window are recorded with
  `"warnings": null` (not captured), never with a wrong list. Capture uses a
  `warnings.showwarning` hook (not `catch_warnings(record=True)`) that
  checks the emitting thread: warnings that *other* threads raise during the
  window are not attributed to the call but re-displayed normally
  (`test_warnings_from_other_threads_are_not_attributed`).

Async calls are recorded but their warnings are not captured, because
`catch_warnings` across `await` points would interleave with other tasks.

## Serialization

`core/serializer.py`. JSON only; no pickle, no `eval`; decoding never
imports anything. References to classes, functions and enum members resolve
only against modules already in `sys.modules`, through static lookups
(`vars(module)`, `inspect.getattr_static`), so a module-level `__getattr__`
or a descriptor is never triggered. Enum tags must name an `Enum` subclass.
Each value is either:

* **exact**: primitives, list, dict (non-string or `$`-prefixed keys are
  tagged), tuple, set, frozenset, bytes, bytearray, complex, non-finite
  floats, Decimal, datetime/date/time/timedelta, UUID, paths, enum members,
  OrderedDict, references to importable functions/classes. These round-trip
  (`test_roundtrip_preserves_value_and_type`);
* **summary**: everything else. That is class name, `repr` (an exception from
  `__repr__` is recorded as `repr_error`) and shallow state from `__dict__`
  / `__slots__`, read without calling user methods. Summaries are not
  reconstructable;
* **marked**: truncated (limits on depth, items, string length), cycles,
  and redacted sensitive values. All of these are flagged in the data.

Robustness rules added after the audit: integers too large for `str()` are
stored as hex; strings with lone surrogates survive because tapes are written
with `ensure_ascii`; sets above `max_items` are summarised without sorting;
datetimes keep `fold`, and non-`timezone` tzinfo objects are marked as not
reconstructable rather than silently lost; an encoder failure on one value
produces an `encode_error` summary instead of losing the call.

### Redaction

Two independent mechanisms, both on by default:

* **by name**: an argument, keyword or dict key whose name, normalised to
  snake_case, contains one of `redact_keys` as a whole word (`api_key`,
  `X-Api-Key`, `accessToken`, `passwords`) is stored as `{"$type":
  "redacted"}`. Whole-word matching avoids `tokenizer`; quantities such as
  `max_tokens`, `token_count` or `min_password_length` are exempt. For a
  two-element tuple whose first item is a sensitive name (headers as pairs),
  the second item is redacted.
* **by value** (`redact_values`): every recorded string (exception messages,
  warning messages, reprs, paths, effect examples, the command line) is
  scanned for credentials in URLs, `Bearer`/`Basic` tokens, `key=value` pairs
  with a sensitive key, PEM private keys and well-known token formats
  (AWS access keys, GitHub, Slack, Google API keys, JWTs, `sk-` keys), plus
  any `redact_patterns` from the configuration.

Both are heuristics. A secret passed positionally to a C function (no
parameter names) or under an innocuous name with no recognisable format is
not caught; such calls carry `"positional_redaction": false`.

### Object lineage

To replay `v.method()`, replay needs a live `v`. The recorder keeps a map
from `id(obj)` to the call that produced it (constructor or function return),
guarded by a weak reference (or, for objects that cannot be weakly
referenced, a type check) so a recycled id is never confused with a dead
object. Encoded object summaries carry `"produced_by": <call id>`. A method
call is replayable only if its receiver, and every object argument, was
produced by a replayable call.

Objects found *inside* a result are tracked too: items of a returned
`list`/`tuple`/`dict` (exact types only, not subclasses), objects held in
attributes of a returned object (read statically, without calling
properties), and items yielded by a recorded generator. Their summaries
carry `"produced_path"`, the steps from the producing call's result to the
object, e.g. `[["key", "users"], ["index", 2]]` or `[["item", 0]]`. At
replay, `follow_path` walks the same steps through the live result. If a
step is missing (the new version returns a shorter list, or a different
type), the dependent call is skipped and the reason names the step.
Properties are never evaluated to follow a path, and objects inside
container subclasses are not tracked: neither can be revisited without
running library code.

At replay time, the objects returned by replaying producer calls are kept,
and each consumer call verifies, before running, that the live object's
encoded state equals the state recorded just before the original call. This
catches mutations made outside recorded calls (direct attribute writes,
library-internal changes, calls that were not replayed). On mismatch the call
is skipped with the first differing path. Method calls also record and
compare `receiver_after`, so in-place mutation is part of the behaviour
being checked.

## Replay

`core/replay.py`. For each call in the tape:

1. Skip it, with a reason, if it was recorded as not replayable, is filtered
   by `--include`/`--exclude`, has an incomplete outcome, recorded side
   effects outside the allowed categories (default: file reads only), or
   targets a module outside the tape's recorded packages.
2. Resolve the target strictly: import the module (which must belong to
   the recorded packages), then walk the qualified name with static lookups;
   every intermediate step must be a class whose `__module__` belongs to the
   recorded packages, and so must the final callable. `pkg:os.system` or a
   re-exported `os.path.join` are refused. A target that no longer exists is
   reported as **changed** ("target no longer resolves"): API removal is a
   behavioural difference.
3. Rebuild arguments and the receiver afresh for each execution: plain data
   by decoding, objects from the live results of earlier replayed calls
   (see *Object lineage*). A class-method receiver must be the owner class
   or a subclass; a method receiver must be an instance of the owner class.
4. Execute under an `EffectMonitor` that blocks the disallowed categories,
   with warning capture, then encode the outcome, warnings, side effects and
   receiver state with the tape's limits and diff them against the
   recording. A blocked operation on a call whose recording knew its side
   effects is a behaviour change (**changed**, path `effects`); without
   recorded effects it is **blocked**.
5. With `--check-determinism`, execute again (calls without object inputs
   only). If the two replays disagree, the call is reported as
   **nondeterministic**, not as changed.

Any internal failure while replaying one call (malformed tape data, an
encoder bug) becomes an **error** result for that call; the replay continues.

**Generators and async.** A call that returns a generator is recorded with
a `stream`. The wrapper hands the caller a proxy (defined in the trampoline
source, so warnings and tracebacks stay faithful) that records each item,
how the stream ended (returned, raised, closed early, still open), and
whether `send()`/`throw()` were used. Replay consumes the same number of
items, plus the final step if the recording reached the end, then closes
the generator, and compares items and ending. `async def` calls are
awaited on a fresh event loop created outside the effect monitor (event loop
creation opens sockets on Windows); async generators are driven the same way.

**Per-test replay.** `--context` selects calls by pytest node id (exact, or
`fnmatch`). `select_contexts` then adds, transitively, the producer calls of
every object those calls use, so method calls stay replayable.

**Session guards.** The whole replay runs inside `ReplaySession.guarded()`.
A background guard blocks disallowed effects in every other thread, and
module imports done to resolve targets run under the guard. See
[replay-safety.md](replay-safety.md).
`KeyboardInterrupt` raised during replay stops it, unless the recording
itself ended in `KeyboardInterrupt`.

### Process isolation

`--isolate` runs the calls in a child interpreter (`samanta.core.isolation`).
The parent writes a private copy of the tape, sends the child a JSON job on
stdin, and reads one JSON line per event from the child's original stdout;
the child points its file descriptor 1 at stderr first, so library output
cannot corrupt the channel. Protocol lines also start with a random
per-worker marker (128 bits, sent in the job), and the parent validates
every event's order, call index and structure. Library output that
imitates the protocol is not accepted as a result. `--timeout` bounds each call: on expiry the child
is killed and the call reported as **timeout**; a child that dies mid-call
gives **crashed** with its exit code and stderr tail. Either way a new child
continues with the next call. Objects produced in the dead child are gone,
so calls on them are skipped with that reason.

Measured on Windows 11, Python 3.13, with 400 recorded `packaging` calls:
in-process replay took 0.07 s, isolated replay 0.30–0.32 s. Starting a child
and importing SAMANTA alone took 0.19 s; the rest is about 0.3 ms per call for
the JSON round trip. Each crash or timeout adds another child start. Isolation is opt-in because of that cost and because in-process
replay is simpler to debug. It is crash and hang protection, not a security
boundary: the child has the parent's user, files, network and environment.

### Comparison rules

`core/comparator.py` diffs encoded values structurally and reports paths such
as `return.state.items[3]`. Normalisations, and nothing else:

* memory addresses inside `repr` strings, exception messages and arguments,
  and warning messages are ignored;
* `produced_by` links are ignored (they are tape-local call ids);
* warnings are compared by category and message, not file/line;
* private attributes (leading `_`) in object state are ignored unless
  `--strict`;
* side effects are compared by category, excluding file reads (imports,
  caches and lazy loading read files incidentally), and only when both sides
  recorded them.

The private-state rule comes from an experiment. Replaying a tape recorded
with `packaging` 26.4 against `packaging` 22.0 and 21.3 matched in default
mode, but in `--strict` mode every `Version` result differed in internal
attributes (`_key_cache`, `_version`, ...). Those internals changed between
releases while public behaviour did not.

`compare_tapes` aligns calls by `(target, receiver, args, kwargs)` with
addresses normalised, and pairs the n-th occurrence in the baseline with the
n-th in the candidate.

### Real-library experiment

The same script was recorded with `packaging` 26.4, then replayed in a
separate virtualenv with `packaging` 21.3 (where invalid versions parsed to
`LegacyVersion` instead of raising):

```
Package versions changed since recording:
  packaging: packaging==26.4 -> packaging==21.3

[CHANGED] #3 packaging.version:parse
    outcome: expected {"raised":"packaging.version.InvalidVersion: Invalid version: 'not-a-version'"}, got {"returned":{"$type":"object","class":"packaging.version.LegacyVersion",...

Summary: 2 matched, 1 changed, 0 nondeterministic, 0 skipped
```

`samanta compare` between a 21.3 recording and a 26.4 recording reported the
same single change.

## Command runner

`samanta record` runs the command in-process so the recorder can observe it:
`runpy.run_path` for scripts (with the script's directory on `sys.path`, as
Python does), `runpy.run_module` for `-m`, and the `console_scripts` entry
point for names like `pytest`. `SystemExit` codes are propagated. An
uncaught exception prints its traceback and gives exit code 1. In both cases
the tape is still saved. Non-Python commands are rejected before anything
is instrumented.

## Dependency intelligence: SURFACE and FLOOR

```
project *.py ──ast──▶ api_surface._FileAnalysis ──▶ SurfaceReport
                         │ names: pandas.DataFrame.merge (file:line, call shape)
                         ▼
installed dist ──RECORD──▶ api_index.ApiIndex ──resolve()──▶ found / missing / unknown, canonical, signature
                                                         ▲
PyPI JSON / --find-links ──▶ releases.ReleaseHistory ──▶ Snapshot (per release, cached in SQLite)
                                                         │
                            dependency_floor._FloorSearch ┘ binary search + direct checks ──▶ FloorReport
```

* **`api_index`** parses `.py`/`.pyi` sources with `ast`; stubs win. It
  records functions (with parameters and overloads), classes (bases,
  members, `self.x` attributes with their constructor or annotation type,
  whether `__enter__` returns `self`), aliases (imports and assignments)
  and `__all__`. `resolve("pkg.A.b")` follows re-exports, star imports and
  base classes, with hop and depth limits. A module with `__getattr__`,
  compiled modules and unknown bases give `unknown`, never `missing`.
  Modules are parsed lazily for the installed version and eagerly for
  snapshots.
* **`api_surface`** walks each file with lexical scopes (module, class,
  function; class bodies hidden from methods). It tracks value kinds:
  module paths, instances of dependency classes, members, and *derived*
  values of unknown type, which yield unresolved references.
* **`releases`** never writes archives to disk. Snapshots store the module
  layout and parsed symbol tables as zlib-compressed JSON. Snapshots are
  invalidated by `SNAPSHOT_FORMAT` when the parser changes.
* **`dependency_floor`** turns SURFACE's APIs into requirements (name plus
  call shapes). It evaluates them per release, binary-searches the earliest
  release where all hold, checks the boundary and the declared floor
  directly, and maps the evidence to the five statuses. See
  [floor.md](floor.md).

The five capabilities share the configuration (`samanta.toml` /
`[tool.samanta]`), dependency detection (`analyzers.dependency`),
distribution and import-name mapping (`storage.metadata`), and reporting
conventions. Every JSON document has `kind` and `samanta_version`. Exit
code 1 means "differences / problems found", 2 a usage error, and 3 an
internal error. SURFACE can read tapes (`--tape`), so the observed calls of
RECORD and the static references meet in one report.

## The 2.0 intelligence layer: evidence model and BREAK

The design for 2.0 is in [design/samanta-2.0-blueprint.md](design/samanta-2.0-blueprint.md).
What exists so far:

* **Evidence model** (`evidence.py`, [evidence-model.md](evidence-model.md)).
  Findings carry a certainty (`confirmed`, `possible`, `unknown`,
  `estimate`), a fixed severity per code, locations, and at least one
  evidence item. Ids are content hashes, so output is deterministic and
  diffable.
* **Snapshot format 2.** The static parser now records each parameter's
  default as source text (`ast.unparse`, at most 200 characters) and static
  deprecation declarations (`@deprecated(...)`, or a top-level
  `warnings.warn(..., DeprecationWarning | PendingDeprecationWarning |
  FutureWarning)`). `SNAPSHOT_FORMAT` went from 1 to 2, so cached format-1
  snapshots are ignored and re-parsed on next use. Both fields are optional
  in the JSON.
* **API DIFF** (`analyzers/api_diff.py`): pure functions over two
  `ApiIndex` objects.
  - `compare_name` diffs one dotted name.
  - `param_changes` diffs two signatures: removed, absorbed by `**kwargs`,
    new required or optional, lost default, became keyword-only or
    positional-only, moved, default changed, `*args` or `**kwargs` removed.
  - `public_names` enumerates a release's public API.
  - `missing_required` complements `call_fits`, which checks keyword names
    and positional capacity but not missing required arguments. FLOOR's
    behaviour is unchanged.
* **BREAK** (`analyzers/breaking.py`, [break.md](break.md)) runs in four
  steps:
  1. Load two releases through the same `ReleaseHistory`, cache and offline
     mode as FLOOR.
  2. Run SURFACE again with the baseline release's index supplied
     (`analyze_surface(indexes=...)`), plus `import_hints` for a
     distribution that is neither installed nor declared. Usage is then
     resolved as of the version being upgraded from.
  3. Check every used name and every call shape against both releases.
  4. Report findings. Anything it cannot decide is reported as `unknown` or
     "not assessed".
* **CLI registry.** New commands live in `samanta/commands/` (`NAME`,
  `add_parser`, `run`). `cli.py` registers them after the 1.x commands, which
  are unchanged.

### M2: graph, coverage and the agent interface

```
            SURFACE ─────────────┬──────────────► COVERAGE ◄── tapes (RECORD)
   (source, installed index)     │                   ▲
                                 ▼                   │ breaking APIs
         dependency files ──► GRAPH ◄── lock files   │
         installed metadata ──┘  │              BREAK (per target, re-mapped
                                 │              against the baseline release)
                                 ▼                   │
                     agent state (.samanta/agent/state.json)
        findings (shared model, stable ids) + evidence table + graph + coverage
                                 │
                       query.py (read-only, paginated, schema'd)
```

* **One SURFACE run feeds everything.** `inspect_project` runs SURFACE once.
  The graph uses it for `inferred` edges, coverage classifies its APIs, and
  BREAK starts from it, re-mapping usage against the baseline release
  (`remap=True`), so it finds exactly what `samanta break` finds.
* **Findings are the integration contract.** The graph, coverage, BREAK and
  the FLOOR adapter all emit `evidence.Finding`. The state turns them into
  records with stable ids, deduplicated evidence ids and a deterministic
  `next` action per code. Embedded graph and coverage documents refer to
  findings by id.
* **Reuse and staleness are keyed on inputs, not on time.**
  - The input fingerprint (names, sizes and modification times of the
    sources, dependency and lock files, and tapes) decides staleness.
  - Together with the SAMANTA version and `SNAPSHOT_FORMAT`, it also decides
    whether a BREAK run can be reused.
* **Installed metadata is read lazily.**
  - The graph looks distributions up by name
    (`importlib.metadata.distributions(name=...)`) and parses each METADATA
    once.
  - The import-name index that SURFACE needs is built from `top_level.txt` /
    RECORD and cached per environment state (`sys.path` directories'
    modification time and entry count).
  - [benchmarks.md](benchmarks.md#performance) has the measurements that
    led to this.
* **Decorated names.** SURFACE binds `def f` to what its decorators return,
  as far as annotations say. The release index records `Callable[..., X]`
  return annotations (`Symbol.returns_callable`, snapshot format 3), so
  `@lib.group() def cli` makes `cli` an instance of `X`.

### M3–M8: the upgrade engines

```
 SURFACE + GRAPH + COVERAGE + BREAK (M1/M2)       OSV / imported exports ──► advisory store (SQLite)
        │                                                                          │
        ├──► CHANGE-MAP   (BREAK per release step: which release introduced each change)
        ├──► SECURITY  ◄───────────────────────────────────────────────────────────┘
        ├──► ECOSYSTEM    (graph + release listings + target metadata)
        ├──► REGRESSION   (two tapes, or tape vs replay; explained by BREAK findings)
        ├──► PREDICT      (labelled estimates)
        ▼
      RISK  (findings in, explained band out; a policy changes the scoring, never the evidence)
        │
        ├──► ADVISOR      (candidates filtered by Python, constraints and advisories; then BREAK, ECOSYSTEM, RISK)
        └──► AUTO-FIX     (edit plans from BREAK and SECURITY evidence; applied only on explicit approval)

 plan.py runs them for one upgrade; agent/state.py runs them for a whole project, once, and saves the result.
```

* **Every engine consumes and produces findings.** RISK reads only
  findings, plus which dimensions had evidence. So any engine's results,
  including those loaded from a saved agent state, can be scored again
  under another policy without re-running the analysis
  (`samanta risk --policy strict`).
* **Upgrade mode keeps "now" and "after" apart.**
  - SECURITY runs twice: the baseline version's findings are listed as
    `current_vulnerabilities`, and the target's (`ADVISORY@VERSION`,
    `data.candidate`) are scored.
  - Graph facts about the current environment are listed as
    `current_state`, not scored.
* **No score without evidence.** A dependency with no evidence in a scored
  dimension is `UNASSESSED`. Estimates and unknowns add no points.
* **Writes are isolated.**
  - AUTO-FIX planning writes only `.samanta/fixes/<id>/`.
  - `stage_plan` checks a plan (not applied before, paths inside the
    project, no symbolic links, unchanged hashes) without writing.
    `apply_plan` requires `approved=True`, backs files up, and replaces each
    file atomically through an exclusively created temporary file.
  - `restore_backup` refuses to discard later edits unless forced.
* **MCP is an adapter, not an engine.** `agent/mcp.py` maps tools onto the
  same query functions. It adds argument validation, a response size cap,
  bounded line reads and JSON-RPC errors. It uses no third-party SDK.

## Security notes

* Tapes contain argument and return values. Redaction (by name and by value,
  see *Redaction*) is heuristic and cannot recognise every secret. Review
  tapes before sharing them.
* Replay executes library code with recorded arguments. The side-effect
  guard and strict target resolution reduce what a tape can make SAMANTA do,
  but they are not a sandbox: only replay tapes you trust. See
  [replay-safety.md](replay-safety.md).
* Loading a tape never executes code; it is validated structurally and
  malformed tapes are rejected with a reason. Replaying one does execute code.
* SURFACE and FLOOR never import or execute analysed code: project files,
  installed distributions and downloaded archives are only parsed with `ast`.
  Downloads are HTTPS-only and digest-checked. See
  [audit-0.2.md](audit-0.2.md).
* `--tape NAME` accepts plain file names only (`[A-Za-z0-9_][A-Za-z0-9._-]*`),
  so a name cannot point outside the tape directory.
* (2.0) Advisory data is untrusted input:
  - It is fetched over HTTPS only, with size and page caps.
  - Imports have file, member, total-size and compression-ratio limits,
    enforced before reading. Archive members never become paths.
  - Text is stripped of control characters before display.
  - SQL is parameterized.
* (2.0) Hostile tape text cannot cause super-linear regex matching. Version
  pins in tape metadata are parsed with a bounded, anchored pattern.
* (2.0) AUTO-FIX is the only part of SAMANTA that writes project files, and
  only after explicit approval. See [auto-fix.md](auto-fix.md).
