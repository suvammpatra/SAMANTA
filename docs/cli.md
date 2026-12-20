# CLI reference

All commands find the project directory by walking up from the current
directory to the first one containing `samanta.toml` (or, failing that,
`pyproject.toml`). Tapes live in `tape_dir` (default `.samanta/tapes`).

Exit codes:

| code | meaning |
| --- | --- |
| `0` | success |
| `1` | differences found (`replay`: a call `CHANGED`, `ERROR`, `TIMEOUT` or `CRASHED`; `compare`: any difference) |
| `2` | usage, configuration or input error (unknown option, invalid `samanta.toml`, unreadable or malformed tape) |
| `3` | internal SAMANTA error, printed with a traceback (please report it); also `record` when the tape could not be saved |
| `130` | interrupted (Ctrl+C) |

`record` otherwise returns the recorded command's own exit code.

A tape argument can be a file path, a name in `tape_dir` (with or without
`.json`), or omitted for the most recently modified tape.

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
samanta deps [--json]
```

Lists every declared dependency with its group (`runtime`,
`extra:<name>`, `group:<name>` for PEP 735 dependency groups, including
`include-group`, `requirements:<file>`), specifier, installed version,
status (`ok`, `version-mismatch`, `not-installed`, `marker-excluded`,
`unknown`) and import names. Lines that could not be interpreted (pip
options such as `-r`, invalid requirements) are listed under "Not
interpreted".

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
samanta report [TAPE] [-v]
```

Shows command, Python and package versions, call counts (raised, with
warnings, incomplete, replayable), a per-target table, how many calls
performed each kind of side effect, why calls are not replayable,
instrumentation coverage and recording errors. `-v` lists every
item that could not be instrumented.

## samanta tapes

Lists tapes in `tape_dir`, oldest first, with creation time, call count and
packages.

## samanta replay

```
samanta replay [TAPE] [--include PATTERN ...] [--exclude PATTERN ...]
               [--allow CATEGORY ...] [--isolate] [--timeout SECONDS]
               [--check-determinism] [--strict] [--json FILE] [-v]
```

Re-executes replayable calls against the installed packages and compares
outcomes: return value or exception, warnings, side-effect categories and,
for method calls, the object's state afterwards. Patterns are `fnmatch`
patterns on targets, e.g. `--include "requests.*"` or
`--exclude "*:Session.*"`.

`--allow CATEGORY` (repeatable) permits a kind of side effect besides file
reads, which are always allowed: `file-write`, `network`, `subprocess`,
`database`, `environment`, or `all`. Calls whose recording shows a category
that is not allowed are skipped; operations of a disallowed category
attempted during replay are blocked. See [replay-safety.md](replay-safety.md).

`--isolate` replays in a child process; `--timeout SECONDS` (requires
`--isolate`) stops a call that runs longer. See "Process isolation" in
[architecture.md](architecture.md).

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

By default only calls that are not `MATCH` or `SKIPPED` are listed, followed
by skip reasons grouped and counted; `-v` lists every call. `--strict` also
compares private attributes of returned objects. `--json` writes the full
report.

**Replay executes real calls.** See the README's limitations section.

## samanta compare

```
samanta compare BASELINE CANDIDATE [--strict] [--json FILE]
```

Pairs calls with identical target and arguments (n-th occurrence with n-th
occurrence), diffs their outcomes, and lists calls present in only one tape.
It also reports package versions that differ between the two tapes.

## pytest options

Provided by the plugin installed with SAMANTA; inactive unless used:

| option | meaning |
| --- | --- |
| `--samanta-record` | record the session into a tape |
| `--samanta-tape NAME` | tape name (default timestamped) |
| `--samanta-package NAME` | package to record (repeatable); overrides config |
