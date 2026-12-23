# CLI reference

All commands find the project directory by walking up from the current
directory to the first one containing `samanta.toml` (or, failing that,
`pyproject.toml`). Tapes live in `tape_dir` (default `.samanta/tapes`).

Exit codes:

| code | meaning |
| --- | --- |
| `0` | success |
| `1` | differences found (`replay`: a call `CHANGED`, `ERROR`, `TIMEOUT` or `CRASHED`; `compare`: any difference; `floor`: a dependency `TOO_LOW`, or with `--strict` any dependency not `VERIFIED`; `break`: a breaking finding at the `--fail-on` certainty; `graph`: a confirmed problem at the `--fail-on` severity; `coverage --fail-on-unobserved-breaks`: an API with breaking findings no tape observed; `security`: a vulnerability at or above the `--fail-on` exposure; `regression`: a regression (by default any; `--fail-on unexplained`); `changes`, `ecosystem`, `risk`, `upgrade`: only with an explicit `--fail-on`) |
| `2` | usage, configuration or input error (unknown option, invalid `samanta.toml`, unreadable or malformed tape); every `samanta agent` error, printed as JSON |
| `3` | internal SAMANTA error, printed with a traceback (please report it); also `record` when the tape could not be saved |
| `130` | interrupted (Ctrl+C) |

`record` otherwise returns the recorded command's own exit code.

A tape argument can be a file path, a name in `tape_dir` (with or without
`.json`), or omitted for the most recently modified tape.

**Machine-readable output.** `deps`, `report`, `replay`, `compare`, `surface`,
`floor`, `break`, `graph`, `coverage`, `security`, `changes`, `regression`,
`ecosystem`, `predict`, `risk`, `advise`, `fix` and `upgrade` accept
`--format json`. Stdout then carries exactly one JSON document, and messages
such as "wrote replay.json" go to stderr, so the output can be piped. Every
document has a `kind` field (`dependencies`, `recording`, `contexts`,
`replay`, `comparison`, `surface`, `floor`, `break`, `graph`, `coverage`,
`security`, `change-map`, `regression`, `ecosystem`, `predict`, `risk`,
`advice`, `fix-plan`, `upgrade`) and `samanta_version`. `samanta agent`
always prints JSON ([agent.md](agent.md)); `samanta mcp` speaks JSON-RPC
([mcp.md](mcp.md)). JSON Schemas for the 2.0 documents are in
[schemas.md](schemas.md).

**Shared options of the 2.0 upgrade commands.** Release data:
`--offline` (cached data only, never contact an index or OSV), `--refresh`,
`--index-url URL` (HTTPS), `--find-links DIR` (a directory of wheels and
sdists instead of an index), `--cache-dir DIR`, `--no-cache`. Advisories:
`--import-advisories PATH` (an OSV export: a JSON file, a directory of JSON
files or a zip; repeatable) and `--advisories-sha256 HEX` (refuse the file
unless it has this hash). Output: `--exclude GLOB`, `--output FILE` / `-o`
(also write the JSON report), `--verbose` / `-v` (evidence and limitations
of every finding), `--format {text,json}`. Each command lists which of
these it takes.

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

## samanta security

> New in the 2.0 development line (not in 1.0.0).

```
samanta security [--dependency DIST] [--fail-on {version-affected,imported,api-referenced,runtime-observed,never}]
                 [--tape NAME]... [--offline] [--refresh] [--cache-dir DIR]
                 [--import-advisories PATH]... [--advisories-sha256 HEX]
                 [--exclude GLOB] [--output FILE] [-v] [--format {text,json}]
```

Checks the installed versions of the project's dependencies against OSV
advisories (which include the PyPA advisory database).
* Online, it queries `https://api.osv.dev` per distribution, HTTPS only.
  With `--offline`, it uses only the local store, filled by earlier runs or
  by `--import-advisories`.
* Each vulnerability has an exposure: `version-affected` (the installed
  version is in the affected range), `imported`, `api-referenced` (the
  project references a function the advisory names) or `runtime-observed`
  (a tape recorded a call to it).
* Each has a remediation: the fixed versions, and whether the project's
  own constraint blocks them.
* Exposure is not exploitability; SAMANTA never claims a vulnerability is
  or is not exploitable.
* Exit 1 when a vulnerability at or above the `--fail-on` exposure exists
  (default `version-affected`, so any).

Full description: [security-intelligence.md](security-intelligence.md).

## samanta changes

> New in the 2.0 development line (not in 1.0.0).

```
samanta changes DIST [--from VERSION] [--to VERSION] [--all] [--api NAME] [--file PATH]
                [--fail-on {breaking,never}] [release options] [--exclude GLOB] [--output FILE] [-v]
                [--format {text,json}]
```

CHANGE-MAP: which APIs change between two releases and which source lines
use them, grouped by file. It includes metadata changes (`Requires-Python`,
`Requires-Dist`).
* `--all` also lists changed APIs the project does not use.
* `--api` and `--file` filter the map.
* Exit 1 with `--fail-on breaking` when a breaking change affects the
  project (the default, `never`, always exits 0).

Full description: [change-map.md](change-map.md).

## samanta regression

> New in the 2.0 development line (not in 1.0.0).

```
samanta regression BASELINE [CANDIDATE] [--replay [--isolate]] [--break-report FILE]... [--strict]
                   [--fail-on {unexplained,any,never}] [--output FILE] [-v]
                   [--format {text,json}]
```

Behaviour regressions between two tapes (for example the test suite
recorded before and after an upgrade). Give either CANDIDATE or `--replay`.
With `--replay`, the candidate is a fresh replay of the baseline against
what is installed now. It uses the default replay safety settings, and
`--isolate` runs it in worker processes. Replay is not a sandbox: see
[replay-safety.md](replay-safety.md).
* `--strict` also compares private attributes (names starting with `_`)
  of recorded objects.
* `--break-report FILE` (from `samanta break -o FILE`) marks a regression
  as explained when a BREAK finding accounts for it.
* Exit 1 on any regression (default), on unexplained ones only
  (`--fail-on unexplained`), or never.

Full description: [regression.md](regression.md).

## samanta ecosystem

> New in the 2.0 development line (not in 1.0.0).

```
samanta ecosystem [--target DIST==VERSION]... [--dependency DIST] [--no-activity] [--fail-on {blocked,never}]
                  [release options] [--output FILE] [-v] [--format {text,json}]
```

Ecosystem facts from the dependency graph and release listings:
* shared dependencies and concentration;
* release activity of the direct dependencies, from the release listings
  (`--no-activity` skips them);
* with `--target`, the declared and installed constraints that would block
  that version.

There is no health score. Where there is no data, the report says so.
Exit 1 with `--fail-on blocked` when a target is blocked.

Full description: [ecosystem-and-predict.md](ecosystem-and-predict.md).

## samanta predict

> New in the 2.0 development line (not in 1.0.0).

```
samanta predict DIST [--from VERSION] [--to VERSION] [--history N] [--tape NAME]... [release options]
                [--exclude GLOB] [--output FILE] [-v] [--format {text,json}]
```

Labelled estimates for one upgrade: version jump, migration effort, and
behaviour the tapes do not cover. They are derived from BREAK and from
the last `--history N` releases (0–50).
* Every finding has certainty `estimate`, with its basis stated.
* RISK lists estimates but never scores them.

Full description: [ecosystem-and-predict.md](ecosystem-and-predict.md).

## samanta risk

> New in the 2.0 development line (not in 1.0.0).

```
samanta risk [DIST] [--to VERSION] [--from VERSION] [--policy NAME|FILE] [--compare FILE]
             [--fail-on {low,medium,high,never}] [--tape NAME]... [--baseline TAPE --candidate TAPE]
             [--no-security] [release options] [advisory options] [--exclude GLOB] [--output FILE] [-v]
             [--format {text,json}]
```

A deterministic, explained risk band (`LOW`, `MEDIUM`, `HIGH`, or
`UNASSESSED` when no scored dimension has evidence).
* With DIST, it assesses that upgrade, running BREAK, ECOSYSTEM, SECURITY
  and, with tapes, REGRESSION.
* Without DIST, it re-scores the findings in the agent state
  (`samanta agent inspect` first).
* Every point comes from a named rule and the findings behind it.
* `--policy` selects `default`, `strict`, `security-first` or a JSON policy
  file; a policy changes the scoring, never the evidence.
* `--compare FILE` compares with an earlier `samanta risk -o FILE`.
* Exit 1 with `--fail-on BAND` when a dependency is at or above BAND.

Full description: [risk.md](risk.md).

## samanta advise

> New in the 2.0 development line (not in 1.0.0).

```
samanta advise [DIST ...] [--policy {newest-safe,least-change}] [--evaluate N] [--pre]
               [--risk-policy NAME|FILE] [--python X.Y] [--no-security] [release options]
               [advisory options] [--exclude GLOB] [--output FILE] [-v] [--format {text,json}]
```

ADVISOR recommends upgrade versions for installed direct dependencies (or
the named ones). It considers:
* declared constraints and `Requires-Python`;
* the transitive requirements of each candidate;
* BREAK, SECURITY and RISK.

`--evaluate N` (1–20) bounds how many candidates are analysed (up to 2N
when rejected ones are replaced). Unless `--offline` or `--no-security`, the
advised distributions' advisories are refreshed from OSV first. Every
recommendation states its verification level, and every rejected candidate
the reason. ADVISOR never installs anything, and never reports an upgrade
as tested or safe.

Full description: [advisor.md](advisor.md).

## samanta fix

> New in the 2.0 development line (not in 1.0.0).

```
samanta fix DIST... [--to VERSION] [--validate] [release options] [--output FILE] [--format {text,json}]
samanta fix --security [advisory options] [--validate]
samanta fix --list | --show PLAN
samanta fix --apply PLAN [--only FIX]... [--yes]
samanta fix --restore PLAN [--force] [--yes]
```

AUTO-FIX plans reviewable edits as a unified diff:
* renames of removed APIs, where a release names the replacement;
* declared constraints that exclude the target;
* security floors.

Ambiguous cases are listed as manual items, not guessed. Plans are saved
under `.samanta/fixes/<id>/` and nothing is changed.
* `--validate` applies the plan to a copy and checks each fix.
* `--apply` checks first that the plan is not already applied and that no
  file changed since planning, then shows the diff of the chosen fixes
  (`--only`). It needs `--yes` or an interactive confirmation; without a
  terminal and without `--yes`, it refuses with exit 2. It backs files up
  before writing.
* `--show` prints the plan with the diff saved when it was made.
* `--restore` puts the backed-up files back, but refuses files edited after
  the application unless `--force`.

Full description: [auto-fix.md](auto-fix.md).

## samanta upgrade

> New in the 2.0 development line (not in 1.0.0).

```
samanta upgrade DIST [--to VERSION] [--from VERSION] [--tape NAME]... [--baseline TAPE --candidate TAPE]
                [--changes] [--history N] [--policy NAME|FILE] [--advisor-policy {newest-safe,least-change}]
                [--no-security] [--no-fixes] [--fail-on {low,medium,high,never}] [release options]
                [advisory options] [--exclude GLOB] [--output FILE] [-v] [--format {text,json}]
```

The whole pipeline for one upgrade, as one report: BREAK, optional
CHANGE-MAP, ECOSYSTEM, SECURITY of the installed and target versions,
optional REGRESSION, PREDICT, RISK and a saved (never applied) fix plan.
* Without `--to`, ADVISOR picks the target.
* The report states its verification level.
* Exit 1 with `--fail-on BAND`.

Full description: [upgrade.md](upgrade.md).

## samanta mcp

> New in the 2.0 development line (not in 1.0.0).

```
samanta mcp [--project DIR] [--allow-inspect] [--max-bytes N]
```

A Model Context Protocol server over stdio (JSON-RPC 2.0, standard library
only).
* Its tools are read-only queries of the agent state, the same as the
  `samanta agent` actions.
* `samanta_inspect`, which runs the engines, is offered only with
  `--allow-inspect`.
* Responses over `--max-bytes` (1 KiB to 16 MiB, default 64 KiB) become a
  `response-too-large` tool error.

Full description: [mcp.md](mcp.md).

## samanta agent

> New in the 2.0 development line (not in 1.0.0).

```
samanta agent inspect [--break DIST[@[FROM..]TO]]... [--break-all] [--floor] [--tape NAME]... [--no-tapes]
                      [--offline] [--index-url URL | --find-links DIR] [--cache-dir DIR] [--no-cache]
                      [--no-lock] [--exclude GLOB]... [--security] [--import-advisories PATH]
                      [--advise [DIST ...]] [--changes] [--activity] [--regression BASELINE CANDIDATE]
                      [--fixes] [--risk-policy NAME|FILE] [--quiet]
samanta agent {summary | findings | show ID | dependency DIST | graph DIST | coverage | export | schema [KIND]} [--pretty]
samanta agent {risk [DIST] [--evidence] | advice [DIST] | security [DIST] [--exposure E] | fixes
               | changes DIST [--file PATH] [--limit N] [--cursor C] | regression [DIST] | ecosystem [DIST]
               | predict DIST | file PATH} [--pretty]
```

Compact JSON for coding agents and scripts:
- `inspect` runs the engines once and saves `.samanta/agent/state.json`.
  RISK always runs; the other upgrade engines run when their flag is
  given.
- The other actions answer small questions from it (paginated findings,
  one finding with its evidence, one dependency, one dependency's risk
  factors, one file), each with a `stale` flag.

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
