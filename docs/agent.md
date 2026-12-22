# Agent interface

> New in the 2.0 development line (not in 1.0.0).

`samanta agent` gives coding agents and scripts compact, evidence-first
answers about a project's dependencies. The workflow:
1. `inspect` once. It runs SURFACE, the dependency graph, COVERAGE and
   RISK, and saves everything in `.samanta/agent/state.json`. When asked,
   it also runs BREAK, FLOOR, SECURITY, ADVISOR, CHANGE-MAP, ECOSYSTEM
   release activity, REGRESSION and AUTO-FIX planning. PREDICT runs for
   every BREAK target.
2. Ask small questions of the saved state. An agent can fetch one finding,
   one dependency or one page without loading the whole analysis.

```
samanta agent inspect [--break DIST[@[FROM..]TO]]... [--break-all] [--floor]
                      [--tape NAME]... [--no-tapes] [--offline] [--index-url URL | --find-links DIR]
                      [--cache-dir DIR] [--no-cache] [--no-lock] [--exclude GLOB]...
                      [--security] [--import-advisories PATH] [--advise [DIST ...]] [--changes]
                      [--activity] [--regression BASELINE CANDIDATE] [--fixes]
                      [--risk-policy NAME|FILE] [--quiet]
samanta agent summary
samanta agent findings [--dependency DIST] [--file PATH] [--engine E] [--code C] [--certainty C]
                       [--min-severity S] [--changed-since previous|FILE] [--limit N] [--cursor C]
                       [--evidence] [--full]
samanta agent show ID [--no-evidence]
samanta agent dependency DIST
samanta agent graph DIST [--depth N]
samanta agent coverage [--dependency DIST] [--class CLASS] [--file PATH]
samanta agent export
samanta agent schema [KIND]
samanta agent risk [DIST] [--evidence]      # the band; with DIST every factor, its points and findings
samanta agent advice [DIST]                 # recommendation, alternatives, rejected candidates and why
samanta agent security [DIST] [--exposure E]
samanta agent fixes                         # the saved fix plan (never applied by the agent)
samanta agent changes DIST [--file PATH] [--limit N] [--cursor C]
samanta agent regression [DIST]
samanta agent ecosystem [DIST]
samanta agent predict DIST                  # estimates, labelled as such
samanta agent file PATH                     # one source file: its findings (all engines), dependency APIs, unresolved references
```

Each upgrade query answers `not-run`, with a hint naming the `inspect`
flag, when its engine did not run. RISK runs on every `inspect`, so
`agent risk` always has an answer. A dependency with no evidence in any
scored dimension is `UNASSESSED`, never `LOW`.

Every action accepts `--pretty`. Output is always one JSON document on
stdout. It is compact by default, with no spaces after separators and ASCII
only.

## A session

```console
$ samanta agent inspect --break requests@2.31.0..2.32.3 --quiet
{"kind":"agent-inspect","state":".../.samanta/agent/state.json","findings":7,"errors":0}
$ samanta agent summary                     # counts, top 5 actionable findings, engine errors, staleness
$ samanta agent findings --min-severity medium --limit 10
$ samanta agent show 6d9fb6ad               # one finding with its evidence (id prefix, 4+ characters)
$ samanta agent dependency requests         # relation, requirements, coverage, BREAK/FLOOR, findings
```

`--break` targets: `DIST` (installed → newest stable), `DIST@TO` or
`DIST@FROM..TO`. `--break-all` checks every used, installed direct
dependency.

## Findings

Every finding from every engine has the same shape:

| field | meaning |
| --- | --- |
| `id` | 16 hex characters: SHA-256 of engine, code, distribution, subject and the sorted locations. **Stable:** the same finding has the same id in every run, so ids work across `inspect`s |
| `engine`, `code` | which engine reports what; codes are listed in [break.md](break.md), [graph.md](graph.md), [coverage.md](coverage.md) and [floor.md](floor.md) |
| `certainty` | `confirmed`, `possible` or `unknown` ([evidence-model.md](evidence-model.md)) |
| `severity` | `high`, `medium`, `low` or `info` |
| `distribution`, `subject`, `message` | the distribution, the API or relationship concerned, and one sentence |
| `locations` | `file:line` in the project |
| `evidence` | ids into the state's deduplicated evidence table |
| `next` | the next action, one sentence |
| `limitations` | for confirmed findings: what the evidence does not cover |
| `open_questions` | for possible or unknown findings: what would decide them |
| `versions`, `observed_calls` | BREAK findings: the releases compared, and how often the API was recorded (`null` when it is not in the coverage map) |

Lists use a **brief** form: id, code, certainty, severity, distribution,
subject, message, next, at most three locations plus `more_locations`, and
`observed_calls`.
- The brief form omits evidence, limitations, open questions, the engine and
  versions.
- `--full` gives full records, `--evidence` adds the evidence they reference,
  and `show` gives one full finding with its evidence.

Evidence is stored once. Each record (kind, source, detail, data) gets an id
(`e` + 11 hex characters, a hash of its content), and findings refer to
those ids. Two findings citing the same release snapshot share one record.

## Pagination

`findings` returns `total`, `offset`, `returned` and `next_cursor`. Pass the
cursor back with `--cursor` until it is `null`. The default limit is 20 and
the maximum is 500.

A cursor is `OFFSET.TAG`. The tag is a hash of the state and the filters.
**A cursor is refused with `stale-cursor` in two cases:**
- the state changed between pages (`inspect` ran again);
- the filters differ from those of the first page.

An agent therefore never silently skips or repeats findings. A cursor past
the end is `invalid-argument`.

## Changes and staleness

- **Changes.** `findings --changed-since previous` lists only the findings
  that are new since the previous `inspect`, kept as
  `.samanta/agent/previous.json`. It also lists the ids that disappeared in
  `resolved`. `--changed-since FILE` compares with any saved state.
- **Staleness.** Every answer except `export` says whether the state still
  describes the project (`stale`, plus `stale_reasons` when stale). The
  check compares:
  - a fingerprint (path, size, modification time) of the source files,
    `pyproject.toml`, `requirements*.txt`, lock files and tapes;
  - the installed versions of the graph's distributions;
  - the SAMANTA version.
- **Reuse.** `inspect` reuses a BREAK run from the previous state only when
  everything that could change it is identical: the distribution, both
  versions, the input fingerprint (sources, dependency files, tapes,
  including tapes passed directly), the SAMANTA version and the release
  index format. Anything else runs BREAK again. Reused runs are marked
  `"reused": true` in `engines.break`.

## Errors and exit codes

Errors are JSON too, with exit code 2:

```json
{"kind":"error","error":{"code":"unknown-finding","message":"no finding with id 'zzzz'","hint":"list ids with: samanta agent findings"}}
```

| code | when |
| --- | --- |
| `no-state` | no `.samanta/agent/state.json` yet (run `inspect`) |
| `invalid-state` | the state file is too large (> 200 MB), not JSON, not a state, another schema version, or has wrong field types |
| `invalid-argument` | a bad option value: limit, cursor, depth, certainty, severity, engine, finding code, class, `--tape` with `--no-tapes` |
| `stale-cursor` | the cursor belongs to another state or other filters |
| `unknown-finding`, `ambiguous-id` | `show` with an id that matches nothing, or several findings |
| `unknown-dependency` | a distribution not in the graph or the usage |
| `invalid-config` | the project's `[tool.samanta]` configuration is invalid |

Exit codes:
- 0: success.
- 2: any error above.
- 3: an internal error (a SAMANTA bug, printed with a traceback).

If an engine fails during `inspect`, it does not fail the command. For
example, BREAK without release data while `--offline` reports
`release-data-unavailable` in the state's `errors`, and the other engines
still run.

## Read-only by default

- No agent action installs, upgrades, edits project files or publishes
  anything. AUTO-FIX plans are saved, never applied. Applying one is a
  separate, explicitly approved `samanta fix --apply PLAN --yes`.
- `inspect` writes only the following:
  - `.samanta/agent/state.json`, rotating the previous one to
    `previous.json` atomically;
  - the release snapshot cache;
  - with `--security`, the advisory store;
  - with `--fixes`, the plan under `.samanta/fixes/<id>/`.
- The network is used only for these, and never with `--offline`:
  - BREAK, FLOOR, ADVISOR, CHANGE-MAP and `--activity` fetch release files
    or listings (also not with `--find-links`);
  - SECURITY queries `https://api.osv.dev`.
- Release files are parsed, never executed.
- Queries read the state file only. The state file is size-checked and
  validated before use.

## JSON schemas

`samanta agent schema` lists the output kinds. `samanta agent schema KIND`
prints a JSON Schema (draft 2020-12). See [schemas.md](schemas.md) for the
list, the versioning policy and validation from Python.

## Python API

```python
from samanta.agent import inspect_project, save_state, load_state, query
state = inspect_project(".", breaks=["requests@2.31.0..2.32.3"], tapes=None)  # None: every tape in tape_dir
save_state(state, ".")
query.summary(state)
query.findings(state, min_severity="medium", limit=10)
query.show(state, "6d9fb6ad")
query.dependency(state, "requests")
query.graph(state, "requests", depth=1)
query.coverage(state, dependency="requests", classification="STATIC_ONLY")
query.risk(state, "requests", evidence=True)
query.file(state, "src/app.py")
```

The other 2.0 queries are `advice`, `security`, `fixes`, `changes`,
`regression`, `ecosystem` and `predict` ([api-reference.md](api-reference.md)).

Every query function returns a JSON-ready dict and raises
`samanta.agent.AgentError` (with `code`, `message`, `hint` and `to_dict()`)
on bad input. The CLI adds the `stale` flag. The Python functions leave it
to `samanta.agent.staleness(state)`.

## Size

Measured sizes are in [benchmarks.md](benchmarks.md#token-efficiency). The
table compares each output with reading every engine's own JSON report. It
covers the two real benchmark projects, each run with and without the
upgrade engines (SAMANTA 2.0.0rc1, `tiktoken` `cl100k_base`):

| output | share of the baseline's tokens |
| --- | --- |
| summary | 2.7–8.7% |
| one dependency | 5.6–10.2% |
| one finding with evidence | 0.4–4.2% |
| the risk overview (`risk`) | 0.6–1.5% |
| the whole state (`export`) | 77–102% |

`export` retains every baseline finding, location and evidence record. It
is not meant as agent context: ask the narrower queries instead.

## MCP (Model Context Protocol)

`samanta mcp` serves the same queries as MCP tools over stdio:
- It uses JSON-RPC 2.0 and only the standard library, with no extra
  dependency or package extra.
- It is read-only. `samanta_inspect` is offered only with
  `--allow-inspect`.
- Each response is capped (`--max-bytes`). A larger answer is a
  `response-too-large` tool error with a hint to filter or page, never a
  truncated document.

Tested with protocol round trips in process and over a real stdio
subprocess. It was not tested against named MCP client products. See
[mcp.md](mcp.md).
