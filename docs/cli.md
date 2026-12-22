# CLI reference

All commands find the project directory by walking up from the current
directory to the first one containing `samanta.toml` (or, failing that,
`pyproject.toml`). Tapes live in `tape_dir` (default `.samanta/tapes`).

Exit codes:

| code | meaning |
| --- | --- |
| `0` | success |
| `1` | differences found (`replay`: a call `CHANGED`, `ERROR`, `TIMEOUT` or `CRASHED`; `compare`: any difference; `floor`: a dependency `TOO_LOW`, or with `--strict` any dependency not `VERIFIED`; `break`: a breaking finding at the `--fail-on` certainty; `graph`: a confirmed problem at the `--fail-on` severity; `coverage --fail-on-unobserved-breaks`: an API with breaking findings no tape observed) |
| `2` | usage, configuration or input error (unknown option, invalid `samanta.toml`, unreadable or malformed tape); every `samanta agent` error, printed as JSON |
| `3` | internal SAMANTA error, printed with a traceback (please report it); also `record` when the tape could not be saved |
| `130` | interrupted (Ctrl+C) |

`record` otherwise returns the recorded command's own exit code.

A tape argument can be a file path, a name in `tape_dir` (with or without
`.json`), or omitted for the most recently modified tape.

**Machine-readable output.** `deps`, `report`, `replay`, `compare`, `surface`,
`floor`, `break`, `graph` and `coverage` accept `--format json`. Stdout then
carries exactly one JSON document, and messages such as "wrote replay.json"
go to stderr, so the output can be piped. Every document has a `kind` field
(`dependencies`, `recording`, `contexts`, `replay`, `comparison`, `surface`,
`floor`, `break`, `graph`, `coverage`) and `samanta_version`. `samanta agent`
always prints JSON ([agent.md](agent.md)); JSON Schemas for the agent,
graph and coverage documents are in [schemas.md](schemas.md).

## samanta init

```
samanta init [--force] [-p NAME ...]
```

Writes `samanta.toml` in the current directory and creates `.samanta/tapes/`.
Without `-p`, `packages` is filled with the import names of runtime
dependencies that are declared in `pyproject.toml` / `requirements*.txt`
and installed in the current environment. Declared-but-missing
dependencies are listed in a comment. Refuses to overwrite an existing file
without `--force`.

## samanta deps

```
samanta deps [--format {text,json}] [--json]
```

Lists every declared dependency with its group (`runtime`,
`extra:<name>`, `group:<name>` for PEP 735 dependency groups, including
`include-group`, `requirements:<file>`), specifier, installed version,
status (`ok`, `version-mismatch`, `not-installed`, `marker-excluded`,
`unknown`) and import names. Lines that could not be interpreted (pip
options such as `-r`, invalid requirements) are listed under "Not
interpreted". `--json` is the older spelling of `--format json`.

## samanta record

```
samanta record [--tape NAME] [-p NAME ...] -- <command> [args...]
```

The `--` is required (`samanta record --help` works without it). `--tape`
takes a plain file name: letters, digits, `.`, `_` and `-`, not starting with
`.` or `-`. Supported commands:

* `python script.py ...`, also `python3`, `python3.12`, `py` or the full path of the running interpreter
* `python -m module ...`
* `script.py ...`
* any installed console script, e.g. `pytest ...`

The command runs in-process in SAMANTA's interpreter. `-p` overrides
`packages` from the configuration. After the run, one line on stderr gives
the number of calls and the tape path, followed by warnings when something
probably went wrong: no calls recorded, a configured package that was never
imported or is not installed, calls dropped because `max_calls` was reached.
Recording errors, if any, are printed in full. If the tape cannot be written
(disk full, permissions) the error is printed and the exit code is 3.

## samanta report

```
samanta report [TAPE] [--context TEST_ID ...] [--list-contexts] [--format {text,json}] [-v]
```

Shows the command, the Python and package versions, call counts (raised,
with warnings, incomplete, replayable) and the kinds of calls (async,
generators, method calls on rebuilt objects). It also gives a per-target
table, how many calls performed each kind of side effect, why calls are not
replayable, instrumentation coverage, and recording errors. Warnings
follow: nothing recorded, dropped calls, a failed warning-attribution
self-check. `-v` lists every item that could not be instrumented.

`--list-contexts` lists the pytest tests in the tape with their call
counts. `--context TEST_ID` (repeatable) limits the report to calls recorded
in matching tests. A test id is a pytest node id, matched exactly (brackets
in parametrised ids are literal) or as an `fnmatch` pattern
(`"tests/test_api.py::*"`).

## samanta tapes

Lists tapes in `tape_dir`, oldest first, with creation time, call count and
packages.

## samanta replay

```
samanta replay [TAPE] [--include PATTERN ...] [--exclude PATTERN ...]
               [--allow CATEGORY ...] [--isolate] [--timeout SECONDS]
               [--context TEST_ID ...] [--check-determinism] [--strict]
               [--json FILE] [--junit FILE] [--format {text,json}] [-v]
```

Re-executes replayable calls against the installed packages and compares
outcomes: return value or exception, warnings, side-effect categories and,
for method calls, the object's state afterwards. Patterns are `fnmatch`
patterns on targets, e.g. `--include "requests.*"` or
`--exclude "*:Session.*"`.

`--allow CATEGORY` (repeatable) permits a kind of side effect besides file
reads and `native` (ctypes) use, which are always allowed: `file-write`,
`network`, `subprocess`, `database`, `environment`, or `all`. Calls whose recording shows a category
that is not allowed are skipped; operations of a disallowed category
attempted during replay are blocked. See [replay-safety.md](replay-safety.md).

`--isolate` replays in a child process; `--timeout SECONDS` (requires
`--isolate`) stops a call that runs longer. See "Process isolation" in
[architecture.md](architecture.md).

`--context TEST_ID` (repeatable) replays only the calls recorded in matching
pytest tests, with the same matching rules as `report --context`. Calls
that produced the objects those calls use are replayed too, even when they
ran in another test, and the output says how many were selected. If no test
matches, the error lists the tests the tape contains (exit code 2).

`--junit FILE` writes JUnit XML for CI systems: one test suite per pytest
test (or `samanta.replay` for calls without a context) and one test case per
call. `CHANGED` is a failure, and `ERROR`, `TIMEOUT` and `CRASHED` are
errors. `SKIPPED`, `BLOCKED` and `NONDETERMINISTIC` are skipped, with the
reason.

Statuses:

| status | meaning |
| --- | --- |
| `MATCH` | same outcome as recorded |
| `CHANGED` | different outcome, warnings, side effects or object state; or the target no longer exists |
| `NONDETERMINISTIC` | with `--check-determinism`: two replays disagree |
| `BLOCKED` | a disallowed side effect was attempted and blocked, and the recording did not capture side effects to compare with |
| `ERROR` | SAMANTA could not replay the call (malformed tape data, internal error); reason given |
| `TIMEOUT` | with `--timeout`: the call did not finish in time |
| `CRASHED` | with `--isolate`: the worker process died during the call |
| `SKIPPED` | not replayed; reason given |

By default only calls that are not `MATCH` or `SKIPPED` are listed. They are
followed by skip reasons, grouped and counted, and by notes: version changes,
blocked attempts by background threads, threads still running at the end,
contexts selected. `-v` lists every call with its test id. `--strict` also
compares private attributes of returned objects. `--json FILE` writes the
full report, which is the same document as `--format json`.

**Replay executes real calls.** See the README's limitations section.

## samanta compare

```
samanta compare BASELINE CANDIDATE [--strict] [--json FILE] [--junit FILE] [--format {text,json}]
```

Pairs calls with identical target and arguments (n-th occurrence with n-th
occurrence), diffs their outcomes, and lists calls present in only one tape.
For generators the yielded items and how the stream ended are compared. It
also reports package versions that differ between the two tapes. With
`--junit FILE`, each changed or unmatched call is a failure.

## samanta surface

```
samanta surface [PATH ...] [--exclude GLOB ...] [--tape NAME ...] [-d DIST ...]
                [--no-index] [--output FILE] [--format {text,json}] [-v]
```

Static map of the third-party APIs the project's code names: per dependency,
each API with its kind, status in the installed version
(`found`/`missing`/`unknown`/`not-checked`), file:line locations, calls
recorded in `--tape` tapes, unresolved references and coverage. Also lists
undeclared imports and declared dependencies with no import. Exit code 0
unless the command fails. Full description: [surface.md](surface.md).

## samanta floor

```
samanta floor [PATH ...] [-d DIST ...] [--explain DIST ...] [--strict]
              [--offline] [--refresh] [--index-url URL | --find-links DIR]
              [--cache-dir DIR | --no-cache] [--no-removals]
              [--exclude GLOB ...] [--tape NAME ...] [--output FILE]
              [--format {text,json}] [-v]
```

Checks each declared dependency's minimum version against the APIs the
project uses, with evidence from historical releases. Statuses are
`VERIFIED`, `TOO_LOW`, `OVER_TIGHT`, `PARTIALLY_ANALYZABLE` and `UNKNOWN`.
Contacts the index (default `https://pypi.org`, HTTPS only) unless
`--offline` or `--find-links` is given. It never modifies
`pyproject.toml`. Full description: [floor.md](floor.md).

## samanta break

> New in the 2.0 development line (not in 1.0.0).

```
samanta break DIST [--from VERSION] [--to VERSION] [paths ...] [--all-changes]
              [--fail-on {confirmed,possible,never}] [--offline] [--refresh]
              [--index-url URL | --find-links DIR] [--cache-dir DIR] [--no-cache]
              [--exclude GLOB] [--tape NAME] [--output FILE] [-v] [--format {text,json}]
```

Compares two releases of `DIST` and reports the changes that affect the
project's usage, with file:line locations.
* `--from` defaults to the installed version, and `--to` to the newest
  stable, non-yanked release.
* Each finding has a certainty (`confirmed`, `possible` or `unknown`) and a
  severity. `--all-changes` also lists every public API change, used or
  not.
* Exit 1 when a breaking finding exists at the `--fail-on` certainty
  (default `confirmed`). Exit 2 when the analysis cannot run (unknown
  version, no release data, `--offline` without cache).
* Releases are read and parsed, never executed. The cache is shared with
  `floor`.

Full description: [break.md](break.md).

## samanta graph

> New in the 2.0 development line (not in 1.0.0).

```
samanta graph [--dependency DIST | --why DIST] [--depth N] [--no-lock] [--no-imports]
              [--fail-on {high,medium,low,never}] [--output FILE] [--format {text,json}]
```

Shows the project's dependency graph: direct and transitive dependencies,
each relationship labelled `declared`, `installed`, `resolved` (from
`uv.lock` / `pylock.toml`) or `inferred` (imported but not declared).
* `--dependency DIST` shows one node: who requires it, what it requires,
  and its dependents.
* `--why DIST` lists the requirement chains that bring it in.
* `--depth` (default 3) limits the tree.
* `--no-lock` ignores lock files. `--no-imports` skips the scan for
  undeclared imports.
* Problems (missing, constraint violated, undeclared, lock drift,
  duplicate installation, cycle, invalid metadata) are findings. Exit 1 when
  a confirmed problem at the `--fail-on` severity exists (default `high`).
* Metadata is read, never executed.

Full description: [graph.md](graph.md).

## samanta coverage

> New in the 2.0 development line (not in 1.0.0).

```
samanta coverage [paths ...] [--tape NAME]... [--no-tapes] [--break-report FILE]...
                 [--dependency DIST] [--class CLASS] [--no-graph] [--exclude GLOB]
                 [--fail-on-unobserved-breaks] [--output FILE] [--format {text,json}]
```

Dependency API coverage, not test coverage. Each API the project uses is
classified as `STATIC_AND_DYNAMIC`, `STATIC_ONLY` or `DYNAMIC_ONLY`, by
SURFACE and by the tapes (default: every tape in `tape_dir`).
* References static analysis could not name are `UNRESOLVED` and are
  counted separately.
* `--break-report FILE` (from `samanta break -o FILE`) marks APIs with
  breaking findings. With tapes, those no tape observed become
  `affected-api-unobserved` findings.
* `--fail-on-unobserved-breaks` exits 1 when such a finding exists.

Full description, including what the percentages measure:
[coverage.md](coverage.md).

## samanta agent

> New in the 2.0 development line (not in 1.0.0).

```
samanta agent inspect [--break DIST[@[FROM..]TO]]... [--break-all] [--floor] [--tape NAME]... [--no-tapes]
                      [--offline] [--index-url URL | --find-links DIR] [--cache-dir DIR] [--no-cache]
                      [--no-lock] [--exclude GLOB]... [--quiet]
samanta agent {summary | findings | show ID | dependency DIST | graph DIST | coverage | export | schema [KIND]} [--pretty]
```

Compact JSON for coding agents and scripts:
- `inspect` runs the engines once and saves `.samanta/agent/state.json`;
- the other actions answer small questions from it (paginated findings,
  one finding with its evidence, one dependency), each with a `stale` flag.

Errors are JSON (`{"kind": "error", "error": {"code", "message",
"hint"}}`) with exit code 2. Nothing is installed or modified.

Full description: [agent.md](agent.md).

## pytest options

Provided by the plugin installed with SAMANTA; inactive unless used:

| option | meaning |
| --- | --- |
| `--samanta-record` | record the session into a tape |
| `--samanta-tape NAME` | tape name (default timestamped) |
| `--samanta-package NAME` | package to record (repeatable); overrides config |
