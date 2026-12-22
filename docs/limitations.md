# Limitations

This page lists what SAMANTA does not do, or does only partly, across all
five capabilities. Each point says how it shows up, so you can tell a
limitation from a bug. The capability pages have the details.

## Platforms

* CPython 3.11 to 3.14. The suite runs in CI on Linux, macOS and Windows
  (see the README's "Tested platforms" for what has actually passed).
* **PyPy and free-threaded builds (3.13t/3.14t) are untested.** Warning
  attribution relies on a CPython implementation detail. A self-check
  records whether it holds (`metadata.warning_attribution` in the tape), and
  `samanta report` warns when it does not.

## RECORD

* Only calls from your code into the configured packages are recorded:
  public functions, public methods, `__init__` and `__call__` of classes
  defined in those packages.
* **Not instrumented:**
  * operator dunders (`<`, `+`, `[]`) and properties;
  * methods of C extension types;
  * names exposed through module `__getattr__`;
  * non-function callables such as `functools.lru_cache` wrappers.

  The instrumentation report lists what was skipped.
* References taken before recording started (`from lib import f` executed
  earlier) are not recorded.
* Only Python commands can be recorded, and they run inside SAMANTA's
  interpreter.
* Effects of threads a library starts are counted (`threads_started`) but
  not attributed to the call. Warnings are captured only in the calling
  thread. On Python 3.11, which has no thread-start audit event, SAMANTA
  wraps `threading._start_new_thread` to raise one. Threads started through
  the low-level `_thread` module directly are not counted there.
* Async calls: return values, exceptions and stream items are recorded.
  Side effects and warnings inside the awaited code are not (`effects:
  null`), because they interleave with other tasks. A coroutine that is
  created but never awaited is recorded as not replayable.

## REPLAY

* **Replay runs real code.** The side-effect guard covers what CPython
  audits. It does not see:
  * native I/O, such as C database drivers, libcurl and gRPC;
  * writes on handles opened before the call;
  * code that bypasses audit hooks.

  It is not a sandbox; see [replay-safety.md](replay-safety.md).
* `--isolate` protects against crashes and hangs, not against malicious
  code: the child runs as the same user.
* Method calls are replayed only on objects SAMANTA can rebuild, and only
  after their state matches the recording. Such objects are:
  * returned or constructed by a recorded call;
  * found directly inside a returned list, tuple or dict;
  * found in an attribute of a returned object;
  * yielded by a recorded generator.

  Not rebuilt:
  * objects reached through properties;
  * objects inside container subclasses or custom collections;
  * objects created before recording.

  These calls are skipped with the reason.
* Generators: plain iteration is replayed, up to the number of items the
  recording consumed. Generators driven with `send()` or `throw()` are
  recorded but not replayed. Async calls run on a fresh event loop per call.
  Code that depends on a shared, running loop can behave differently.
* Comparison ignores private state (`_attr`) and memory addresses unless
  `--strict`.

## COMPARE

* Calls are aligned by target and arguments. Programs whose calls depend on
  timing, randomness or the environment show up as changed or unmatched
  calls. Use `replay --check-determinism` to find nondeterministic calls.

## SURFACE

* Static analysis. Values whose type cannot be established are reported as
  *unresolved*, never guessed. Examples are results of unannotated
  functions, items taken from containers, and names built at run time.
  Dependency uses that are invisible in the source, such as plugins, entry
  points, `eval`, or code in strings and notebooks, are not seen. Merge a
  tape (`--tape`) to add what actually ran.
* Receiver types come from the installed version's annotations, including
  `Callable[..., X]` return annotations of decorator factories (2.0).
  Decorators without usable annotations make attribute uses of the
  decorated name unresolved.
* The index reads the installed distribution's `RECORD`. Editable installs
  and distributions without `RECORD` report `not-checked`.
* "Potentially unused" means no import was found, not that the dependency
  is unused.

## FLOOR

* **API availability, not behaviour.** `OVER_TIGHT` never means "lower the
  floor": bug fixes and behaviour changes can justify a higher one.
* The binary search assumes APIs are not removed and re-added. The declared
  floor and the release below the inferred floor are checked directly.
* Compiled modules without stubs, module `__getattr__`, and signature-changing
  decorators make APIs `unknown`, so the status is `PARTIALLY_ANALYZABLE`,
  never a guessed version.
* `Requires-Python`, platform wheels and transitive dependencies are not
  considered.
* It needs release data. Without network access and without a cache, the
  result is `UNKNOWN`. Downloads are capped at 200 MB per file, so very large
  wheels (for example, GPU builds of machine-learning libraries) are
  reported as unreadable.
* The `samanta floor --fix` rewrite of `pyproject.toml` is not implemented.

## BREAK (2.0 development line)

* **Names and signatures, not behaviour.** A function whose signature is
  unchanged but whose results differ is not reported. Use record and replay
  for that.
* Compiled modules without stubs are `unknown`, never "removed".
* Defaults are compared as source text (truncated at 200 characters).
  Equivalent expressions written differently count as changed.
* Only static deprecation declarations are seen (`@deprecated`, a top-level
  `warnings.warn` with a deprecation category).
* **Usage comes from SURFACE, so its limits apply.** Unresolved references
  are counted and shown, not checked. Calls seen only in tapes are checked
  for existence, not call shape.
* Overridden or inherited methods in project subclasses are not checked
  against new base-class signatures.
* It needs both releases: from the index, `--find-links` or the cache.
  Without them the command exits 2 instead of reporting nothing.
* **Keywords passed through `**kwargs` are not followed into the library.**
  Known real false negative: click 8.1 removed `autocompletion=`, which
  `click.option(...)` forwards through `**attrs` to a class chosen at run
  time. When the baseline itself declared the keyword, the call is reported
  as `keyword-absorbed` (possible).
* Accuracy has been measured on a small, hand-labelled sample (28 items, 7
  distributions; [benchmarks.md](benchmarks.md#accuracy-break)). It is not
  an estimate for arbitrary projects.

## DEPENDENCY GRAPH (2.0 development line)

* Installed versions are those of the environment SAMANTA runs in, and
  markers are evaluated for the running interpreter only. Requirements for
  other platforms count as inactive, not missing.
* `poetry.lock` and `Pipfile.lock` are not read. `pylock.toml` without
  dependency lists contributes versions only.
* Distributions are found by their metadata directory name. A distribution
  whose `.dist-info` directory does not match its `Name` is not found.
* Undeclared imports are reported only for installed distributions SURFACE
  can map.

## COVERAGE (2.0 development line)

* **Dependency API coverage, not test coverage.** "Not observed" means not
  observed in the given tapes, never unused or dead code.
* Observation is limited by RECORD: operators, properties, compiled-class
  methods and references taken before recording started are not seen.
  Incomplete tapes (`dropped_calls`) make counts lower bounds; this is
  reported.
* `UNRESOLVED` counts reference sites, not APIs, and is not part of the API
  denominator.

## Agent interface (2.0 development line)

* Staleness is detected from file names, sizes and modification times, not
  contents. A file rewritten with identical size and timestamp is not
  detected.
* BREAK reuse is keyed on all inputs, the SAMANTA version and the release
  index format. Within one development version, a code change to SAMANTA
  that changes BREAK's results is not detected; run `inspect` without the
  previous state (delete `.samanta/agent/state.json`) after upgrading a
  development build.
* No MCP server: evaluated and deferred ([agent.md](agent.md#mcp-model-context-protocol-evaluated-not-implemented)).
* RISK, ADVISOR, SECURITY, AUTO-FIX, CHANGE-MAP, PREDICT, ECOSYSTEM and
  REGRESSION from the 2.0 blueprint are not implemented.

## Security

* Secret redaction is heuristic (names and recognisable formats).
* The regex safety check rejects known catastrophic shapes. It does not
  prove an arbitrary pattern runs in linear time.
* See [SECURITY.md](../SECURITY.md) and [audit-0.2.md](audit-0.2.md).
