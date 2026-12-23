# SAMANTA

**Dependency intelligence for developers and AI coding agents.**

[![PyPI (stable)](https://img.shields.io/pypi/v/samanta?label=PyPI%20stable)](https://pypi.org/project/samanta/)
[![Python](https://img.shields.io/pypi/pyversions/samanta)](https://pypi.org/project/samanta/)
[![License: MIT](https://img.shields.io/pypi/l/samanta)](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/LICENSE)
[![CI (samanta-2.0)](https://github.com/suvammpatra/SAMANTA/actions/workflows/ci.yml/badge.svg?branch=samanta-2.0)](https://github.com/suvammpatra/SAMANTA/actions/workflows/ci.yml?query=branch%3Asamanta-2.0)

Understand dependency behaviour. Detect breaking changes. Assess upgrade
risk. Identify vulnerabilities. Recommend safer versions. Generate
reviewable fixes.

SAMANTA is an open-source Python toolkit that answers, with evidence, the
questions you ask before and after changing a dependency:
- What does my code actually use?
- What breaks if I upgrade, and where?
- Which known vulnerabilities reach my code?
- Which version should I move to, and why?

It runs locally, has one runtime dependency (`packaging`), never executes
the packages it analyses, and gives every result a certainty, file:line
locations and the evidence behind it. A coding agent can query the same
results as small JSON answers instead of re-investigating the dependency
on every task.

> **Release status.** This page describes **SAMANTA 2.0.0**, prepared on the
> [`samanta-2.0`](https://github.com/suvammpatra/SAMANTA/tree/samanta-2.0)
> branch. Until 2.0.0 is listed on [PyPI](https://pypi.org/project/samanta/),
> `pip install samanta` installs **1.0.0**, which provides RECORD, REPLAY,
> COMPARE, SURFACE and FLOOR only. See [Installation](#installation).

## Contents

- [A first look](#a-first-look)
- [Why dependency upgrades are hard](#why-dependency-upgrades-are-hard)
- [Installation](#installation)
- [Quick start](#quick-start)
- [The engines](#the-engines)
- [Architecture](#architecture)
- [AI agent intelligence](#ai-agent-intelligence)
- [Benchmarks and accuracy](#benchmarks-and-accuracy)
- [Safety, security and limitations](#safety-security-and-limitations)
- [Python API](#python-api)
- [Stability](#stability)
- [Project](#project)

## A first look

A small CLI project uses `click` 8.0.0 and wants to move to 8.1.0. Two of
its lines use APIs that 8.1.0 removed:

```python
@cli.resultcallback()                      # app.py:10
def done(result): ...

width, _ = click.get_terminal_size()       # app.py:18
```

`samanta break` reads both releases (without importing or running them) and
maps the differences to the project's own code:

```console
$ samanta break click --to 8.1.0
SAMANTA break: demo-cli (.../demo-cli)
click 8.0.0 -> 8.1.0  (click-8.0.0-py3-none-any.whl -> click-8.1.0-py3-none-any.whl)
Releases from: https://pypi.org
APIs used: 6 checked, 4 unaffected

CONFIRMED (2)
  high    api-removed         click.core.Group.resultcallback does not exist in 8.1.0
          at app.py:10
  high    api-removed         click.get_terminal_size does not exist in 8.1.0
          at app.py:18

Summary: 2 breaking (2 confirmed, 0 possible), 0 unknown, 2 finding(s) in total
```

`samanta fix` turns the findings it has evidence for into a reviewable
patch. It writes nothing until you apply the plan:

```console
$ samanta fix click --to 8.1.0
SAMANTA fix plan 70c00c4011ad: 1 applicable fix(es), 0 conflict(s), 1 manual item(s)

  [09d8028ecc55] proposed  rename     click.core.Group.resultcallback -> click.core.Group.result_callback
  manual: click.get_terminal_size: no evidence-backed replacement: neither release names a replacement (no deprecation message naming one, no alias of a surviving object)  at app.py:18

--- a/app.py
+++ b/app.py
@@ -7,7 +7,7 @@
     pass
 
 
-@cli.resultcallback()
+@cli.result_callback()
 def done(result):
     pass
 

Nothing was changed. To apply after review: samanta fix --apply 70c00c4011ad
```

The second removal stays a manual item: the static source of neither
release names a replacement, so SAMANTA does not invent one.

These examples, and the others on this page, are real output from SAMANTA
2.0.0rc1 for a small demo project with click 8.0.0 installed. The
`break` example read the releases from PyPI. The others read the same
two PyPI wheels from a local directory (`--find-links`), which the
commands shown omit. Absolute paths are shortened, and `...` marks
omitted output.

## Why dependency upgrades are hard

| Problem | What SAMANTA does about it |
| --- | --- |
| **Version compatibility is not behavioural compatibility.** A resolver accepts a version; that says nothing about whether the calls you make still return the same things. | RECORD captures your real calls into a library. REPLAY re-runs them against the new version, and REGRESSION classifies the differences. |
| **Breaking API changes land in specific source lines.** Release notes describe the library, not your code. | BREAK compares the two releases' APIs and reports only the changes that touch names and call shapes your code uses, with file:line locations. CHANGE-MAP finds the release that made each change. |
| **Transitive dependencies hide risk.** A package you never declared can be the one that conflicts or is vulnerable. | DEPENDENCY GRAPH builds direct and transitive edges from metadata, lock files and imports, labelled with where each edge comes from. ECOSYSTEM shows concentration and what constrains a target version. |
| **Static analysis cannot see everything that runs, and tests do not show what is unused.** | COVERAGE combines SURFACE (static) with RECORD (runtime): it marks each API as used in both, static only or runtime only, and lists the references it could not resolve. |
| **A vulnerability is not the same as exposure.** | SECURITY matches OSV advisories to installed versions and reports how far each one reaches: version affected, package imported, vulnerable API referenced, or called at run time. It does not claim exploitability. |
| **"Is this upgrade safe?" has no single answer.** | RISK scores each dependency with documented rules. Every point cites the findings behind it, and a dependency without evidence is `UNASSESSED`, not `LOW`. ADVISOR explains why each candidate version was chosen or rejected. |
| **AI coding agents repeat the same investigation.** Every new task reads release notes, source and logs again, spending context on what is already known. | The agent layer saves one analysis and answers small questions about it: one finding, one dependency, one page, or what changed since last time. The MCP server exposes the same answers read-only. |

## Installation

SAMANTA needs Python 3.11 to 3.14. Install it **into the environment of the
project you analyse**: RECORD runs your code inside SAMANTA's interpreter,
and the graph, SURFACE and SECURITY read that environment's installed
packages.

**2.0.0 from PyPI.** Once 2.0.0 is listed on
[PyPI](https://pypi.org/project/samanta/#history):

```console
pip install --upgrade samanta
samanta --version        # samanta 2.0.0
```

**2.0.0 from GitHub**, before it is on PyPI. Install from the `samanta-2.0`
branch:

```console
pip install "samanta @ git+https://github.com/suvammpatra/SAMANTA@samanta-2.0"
```

Or from a checkout: `git clone https://github.com/suvammpatra/SAMANTA`,
`git checkout samanta-2.0`, then `pip install .`.

**1.0.0.** `pip install "samanta<2"` keeps the 1.x line. It provides the
first five engines (`init`, `deps`, `record`, `report`, `tapes`, `replay`,
`compare`, `surface`, `floor`) but none of the 2.0 commands.

The only runtime dependency is `packaging>=23.0`. The pytest plugin works
with pytest 7.0 or newer; SAMANTA does not install pytest.

## Quick start

Run these commands from your project's directory. Commands that read
release data use PyPI by default and cache what they read. `--offline`,
`--find-links DIR` and `--index-url URL` change that.

### Record and replay

```console
samanta init                                # samanta.toml, packages detected from pyproject.toml
samanta record --tape before -- python app.py size --count 2   # or: samanta record -- pytest
# ... upgrade the dependency ...
samanta replay before                       # re-run the recorded calls against what is installed now
samanta record --tape after -- python app.py size --count 2
samanta compare before after                # call by call
samanta regression before after             # behaviour changes, explained by BREAK where possible
```

In the demo, replaying the click 8.0.0 tape with click 8.1.0 installed:

```console
$ samanta replay before
...
Package versions changed since recording:
  click: click==8.0.0 -> click==8.1.0

[CHANGED] #6 click.termui:get_terminal_size (target no longer resolves)
    target: expected "callable present", got "unavailable: click.termui:get_terminal_size (module 'click.termui' has no attribute 'get_terminal_size')"

Skipped (not replayed):
     3 x instance method

Summary: 6 matched, 1 changed, 0 nondeterministic, 3 skipped (use --verbose to list them)
```

By default replay skips calls whose recording shows side effects other
than file reads, and it reports every skipped call with the reason.
`--isolate` runs the replay in a child process.

### Graph and coverage

```console
$ samanta graph
3 distributions (2 direct, 1 transitive), 3 active requirements; 0 shared, 0 cycle(s)

  click 8.0.0 [<8.2,>=8.0, runtime]
    colorama 0.4.6
  packaging 26.4 [>=23.0, runtime]

Summary: 0 problem(s)

$ samanta coverage --tape before
click 8.0.0 (direct dependency)
  7 APIs: 6 static+dynamic, 0 static only, 1 dynamic only; 0 unresolved reference(s)
    DYNAMIC_ONLY       click.core.BaseCommand.__call__  static 0, calls 1
    STATIC_AND_DYNAMIC click.get_terminal_size  static 1, calls 1  app.py:18
    ...
```

(Both outputs abridged.) Coverage measures dependency APIs, not test
coverage. "Not observed" means not observed in the given tapes; it does
not mean the code is unused.

### Breaking changes, risk and advice

```console
samanta break click --to 8.1.0             # API changes that affect your code
samanta changes click --to 8.1.0            # ... and the release that introduced each
samanta risk click --to 8.1.0 --tape before # an explained risk band
samanta advise click                        # candidate versions, with reasons for each rejection
samanta predict click --to 8.1.0            # estimates, labelled as such
samanta ecosystem                           # concentration and shared dependencies
samanta floor                               # are the declared minimum versions right?
```

```console
$ samanta risk click --to 8.1.0 --tape before
SAMANTA risk (risk-1, policy default, thresholds medium >= 20, high >= 50)
Project: HIGH (score 50, driven by click)

click -> 8.1.0: HIGH score 50 (confirmed-only 50), confirmed; completeness 67%
    +50  break:api-removed                        confirmed 2 finding(s)
    not assessed: behaviour
    2 estimate(s) (not scored)
```

### Security

```console
samanta security                                          # OSV advisories for the installed versions
samanta security --offline --import-advisories osv.zip    # no network: an imported OSV export
samanta fix --security                                    # constraint edits to the fixed versions, as a reviewable plan
```

Online checks send only the distribution names to `api.osv.dev`. Results
are stored locally (`advisories.sqlite3` in the cache directory).

### One upgrade, every engine

```console
$ samanta upgrade click --to 8.1.0 --tape before
SAMANTA upgrade: click 8.0.0 -> 8.1.0
Verification level: resolvable  (a verification level states which evidence exists; it is never a guarantee that the upgrade is safe)
Risk: HIGH score 50, confirmed; click: HIGH, score 50 (break:api-removed +50); assessed: api, security, constraints; not assessed: behaviour
BREAK: 2 breaking finding(s), 0 unresolved reference(s)
SECURITY: installed affected by 0, target by 0; fixed by the upgrade: none
AUTO-FIX: plan 70c00c4011ad: 1 applicable fix(es), 1 manual item(s) (samanta fix --show 70c00c4011ad)
...
ESTIMATE (2)
  low     estimate-migration-effort     migration effort: small (2 call site(s) in 1 file(s) with breaking findings)
  low     estimate-version-jump         click 8.0.0 -> 8.1.0 is a minor upgrade crossing 1 release(s)
```

Applying a plan is a separate, explicit step:
`samanta fix --apply PLAN` asks for confirmation (or takes `--yes`), checks
file hashes, writes backups, and can be undone with `samanta fix --restore PLAN`.

### Agent interface and MCP

```console
samanta agent inspect --break click@8.1.0 --quiet   # analyse once, save .samanta/agent/state.json
samanta agent summary                                # counts, top findings, staleness
samanta agent show 6372                              # one finding with its evidence
samanta mcp --project .                              # the same queries as a read-only MCP server on stdio
```

See [AI agent intelligence](#ai-agent-intelligence).

Every command has `--help`, and every report is also available as JSON
(`--format json`, or `--output FILE`). Full reference:
[docs/cli.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/cli.md).

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | success, nothing to report at the chosen threshold |
| `1` | something was found: `replay`, `compare` and `regression` differences; `floor` `TOO_LOW`; `break` breaking findings (`--fail-on`, default `confirmed`); `graph` problems (default `high`); `security` vulnerabilities (default: any). `risk`, `upgrade`, `changes` and `ecosystem` return 1 only with an explicit `--fail-on`. |
| `2` | usage or input error, or an analysis that cannot run (agent errors are JSON with a `code` and a `hint`) |
| `3` | internal SAMANTA error |

`record` returns the recorded command's own exit code.

## The engines

Each engine has a command, a Python function and a page of documentation.
All engines report through one evidence model ([below](#architecture)).

| Engine | Command | What it answers | Since | Docs |
| --- | --- | --- | --- | --- |
| **Observation and behaviour** | | | | |
| RECORD | `samanta record -- CMD` | Every call from your code into configured packages: arguments, results, exceptions, warnings, side effects, caller location, pytest test id. Stored as a JSON tape; no pickle. | 1.0 | [architecture](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/architecture.md), [tape format](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/tape-format.md) |
| REPLAY | `samanta replay [TAPE]` | Which recorded calls behave differently against what is installed now. Side-effect guard, `--isolate`, per-test `--context`, JUnit output. | 1.0 | [replay safety](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/replay-safety.md) |
| COMPARE | `samanta compare A B` | Two tapes, call by call. | 1.0 | [cli](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/cli.md) |
| REGRESSION | `samanta regression A [B]` | Behaviour changes between tapes (or a replay with `--replay`), by dependency, explained by BREAK where possible. | 2.0 | [regression](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/regression.md) |
| **Static analysis** | | | | |
| SURFACE | `samanta surface` | The third-party APIs your code names, with locations, checked against the installed version; unresolved references listed, never guessed. | 1.0 | [surface](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/surface.md) |
| FLOOR | `samanta floor` | Whether each declared minimum version provides the APIs you use: `VERIFIED`, `TOO_LOW`, `OVER_TIGHT`, `PARTIALLY_ANALYZABLE`, `UNKNOWN`. | 1.0 | [floor](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/floor.md) |
| BREAK | `samanta break DIST` | Removed APIs, calls that no longer bind, changed defaults and deprecations between two releases, for the names and call shapes you use. | 2.0 | [break](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/break.md) |
| CHANGE-MAP | `samanta changes DIST` | BREAK's changes and metadata changes (`Requires-Python`, requirements) per file, and the release that introduced each. | 2.0 | [change-map](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/change-map.md) |
| **Graph and coverage** | | | | |
| DEPENDENCY GRAPH | `samanta graph` | Direct and transitive dependencies; each edge `declared`, `installed`, `resolved` (lock file) or `inferred`; missing, conflicting, undeclared, duplicate dependencies and cycles. | 2.0 | [graph](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/graph.md) |
| COVERAGE | `samanta coverage` | Each used API as `STATIC_AND_DYNAMIC`, `STATIC_ONLY`, `DYNAMIC_ONLY`; unresolved references counted separately. | 2.0 | [coverage](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/coverage.md) |
| ECOSYSTEM | `samanta ecosystem` | Concentration and shared dependencies, release activity, and what blocks a target version. Facts only, no health score. | 2.0 | [ecosystem and predict](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/ecosystem-and-predict.md) |
| **Upgrade intelligence** | | | | |
| SECURITY | `samanta security` | OSV advisories for installed (or candidate) versions, with exposure and fixed versions; works offline from an imported export. | 2.0 | [security intelligence](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/security-intelligence.md) |
| RISK | `samanta risk [DIST --to V]` | A band (`LOW`, `MEDIUM`, `HIGH`, `UNASSESSED`) per dependency and for the project; every point cites findings. Policies: `default`, `strict`, `security-first`, or a file. | 2.0 | [risk](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/risk.md) |
| ADVISOR | `samanta advise [DIST]` | Candidate versions filtered by Python, constraints and advisories, evaluated with BREAK and RISK; reasons for every rejection. Never installs anything. | 2.0 | [advisor](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/advisor.md) |
| PREDICT | `samanta predict DIST` | Migration effort, version jump and unverified behaviour, as labelled estimates that are never scored. | 2.0 | [ecosystem and predict](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/ecosystem-and-predict.md) |
| AUTO-FIX | `samanta fix` | Reviewable patches: constraint edits and renames a release documents. Applied only with `--apply` and confirmation; backups and `--restore`. | 2.0 | [auto-fix](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/auto-fix.md) |
| UPGRADE | `samanta upgrade DIST` | All of the above for one upgrade, keeping "what is wrong now" apart from "what the upgrade changes". | 2.0 | [upgrade](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/upgrade.md) |

Also: `samanta init`, `deps` (declared dependencies and installed
versions), `report` and `tapes` (tape summaries), and a pytest plugin
(`pytest --samanta-record`) that tags each recorded call with its test.

## Architecture

```mermaid
flowchart TB
    IN["<b>Inputs</b><br/>project source and dependency files · your program or tests<br/>installed distributions · release files (parsed, never executed) · OSV advisories"]
    OBS["<b>Observation and behaviour</b><br/>RECORD → JSON tapes → REPLAY · COMPARE · REGRESSION"]
    STA["<b>Static analysis</b><br/>SURFACE · FLOOR · BREAK · CHANGE-MAP"]
    GRA["<b>Graph, coverage and evidence</b><br/>DEPENDENCY GRAPH · COVERAGE · ECOSYSTEM<br/>Finding model: certainty · locations · evidence · stable id"]
    UPG["<b>Upgrade intelligence</b><br/>SECURITY · RISK · ADVISOR · PREDICT · AUTO-FIX · UPGRADE"]
    AGT[("<b>Agent intelligence layer</b><br/>.samanta/agent/state.json<br/>stable ids · pagination · staleness · changed-since")]
    IFC["<b>Interfaces</b><br/>samanta CLI · Python API · samanta mcp (stdio, read-only)"]

    IN --> OBS
    IN --> STA
    OBS --> GRA
    STA --> GRA
    GRA --> UPG
    UPG --> AGT
    AGT --> IFC
```

- **Observation and behaviour.** RECORD instruments the configured
  packages' public functions and methods, and records only calls that cross
  the boundary from your code. Values are stored with a tagged JSON
  encoding. Decoding never imports a module, and secrets are redacted by
  name and by recognisable value.
- **Static analysis.** SURFACE resolves the names your code uses against
  the installed distribution's source and stubs. FLOOR and BREAK build
  API snapshots of other releases by parsing their files from PyPI, a
  `--find-links` directory or the local cache. Nothing from a release is
  imported or executed.
- **Graph and evidence.** All 2.0 engines report `Finding` records with one
  shape: `engine`, `code`, `certainty` (`confirmed`, `possible`, `unknown`,
  `estimate`), `severity`, `subject`, `locations`, `evidence`,
  `limitations`. A finding's `id` is a hash of engine, code, distribution,
  subject and locations. The same finding has the same id in every run,
  and moving the code it points to gives it a new id. See the
  [evidence model](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/evidence-model.md).
- **Upgrade intelligence.** RISK, ADVISOR, AUTO-FIX and UPGRADE combine
  the other engines' findings. They add rules, not new observations, and
  each rule is documented.
- **Agent layer and interfaces.** `samanta agent inspect` runs the engines
  once and saves a state document. The `samanta agent` queries and the MCP
  tools read that document. The other CLI commands and the Python
  functions run each engine directly. JSON Schemas for every output are
  built in (`samanta agent schema`).

More: [docs/architecture.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/architecture.md).

## AI agent intelligence

An agent working on a project should not have to read release notes,
diff library source and re-derive the same answer on every task. SAMANTA
does that work once and returns small, structured answers on demand. The
aim is to reduce repeated dependency research and context use without
dropping the evidence a decision needs.

**Workflow: inspect once, then ask small questions.**

```console
$ samanta agent inspect --break click@8.1.0 --no-tapes --quiet
{"kind":"agent-inspect","state":".../.samanta/agent/state.json","findings":6,"errors":0}

$ samanta agent findings --engine break
{"kind":"agent-findings","total":2,"offset":0,"returned":2,"next_cursor":null,"findings":[{"id":"12c0e70ad9fe41e4","code":"api-removed","certainty":"confirmed","severity":"high","distribution":"click","subject":"click.core.Group.resultcallback","message":"click.core.Group.resultcallback does not exist in 8.1.0","next":"replace click.core.Group.resultcallback at the listed locations before upgrading click to 8.1.0","locations":["app.py:10"],"observed_calls":0},{"id":"6372460ba299b640",...}],"stale":false}

$ samanta agent show 6372
{"kind":"agent-finding","finding":{"id":"6372460ba299b640","engine":"break","code":"api-removed",...,"locations":["app.py:18"],"evidence":["eb4a7157bc50","ec517576549b","e188076892f7"],...},"evidence":{"e188076892f7":{"kind":"static-usage","source":"project source","detail":"click.get_terminal_size is referenced 1 time(s)"},"eb4a7157bc50":{"kind":"release-snapshot","source":"click 8.0.0 (click-8.0.0-py3-none-any.whl)","detail":"before: click.get_terminal_size is a function () (defined at click.termui.get_terminal_size)",...},"ec517576549b":{"kind":"release-snapshot","source":"click 8.1.0 (click-8.1.0-py3-none-any.whl)","detail":"after: click.get_terminal_size is missing ('get_terminal_size' is not defined in click)",...}},"stale":false}
```

**After an edit** (here `click.get_terminal_size()` was replaced with
`shutil.get_terminal_size()`), every answer says the state is stale and
why. Inspecting again lets the agent ask only for what changed:

```console
$ samanta agent summary
{...,"stale":true,"stale_reasons":["project sources, dependency files or tapes changed since the state was built"],...}

$ samanta agent inspect --break click@8.1.0 --no-tapes --quiet
$ samanta agent findings --changed-since previous
{"kind":"agent-findings","total":1,...,"findings":[{"id":"a3f3c10938f2321a","code":"upgrade-risk",...,"message":"click upgrade to 8.1.0 risk: MEDIUM (score 25)",...}],"resolved":["6372460ba299b640","ac3fadb9e1178891"],"stale":false}
```

The unchanged finding (`12c0e70ad9fe41e4`) kept its id and is not
repeated. The fixed one is listed as resolved, and the re-scored risk
appears as a new finding.

| Capability | How it works |
| --- | --- |
| Compact JSON | One JSON document per answer, compact separators, ASCII only; `--pretty` for people. |
| Stable finding ids | 16 hex characters, a hash of engine, code, distribution, subject and locations. |
| Evidence on demand | Lists are brief (no evidence); `show ID` (a 4+ character prefix) returns one finding with its evidence records, each stored once. |
| Targeted queries | `dependency`, `graph`, `coverage`, `file`, `risk`, `advice`, `security`, `changes`, `regression`, `ecosystem`, `predict`, `fixes`. |
| Pagination | `findings` returns `total`, `offset` and `next_cursor` (default 20, maximum 500). A cursor from another state or other filters is refused (`stale-cursor`), so pages are never silently skipped or repeated. |
| Incremental results | `inspect` reuses an earlier BREAK run only when every input is unchanged (sources, dependency files, tapes, versions, SAMANTA version). |
| Staleness | Every answer except `export` reports `stale` and `stale_reasons`, from file fingerprints, installed versions and the SAMANTA version. |
| Changed-since | `findings --changed-since previous` (or a saved state file) lists new findings and the ids that disappeared. |
| Structured errors | JSON with `code`, `message` and `hint`, exit code 2: `no-state`, `invalid-argument`, `stale-cursor`, `unknown-finding`, `ambiguous-id`, `unknown-dependency`, ... |
| Schemas | `samanta agent schema [KIND]` returns the JSON Schema of every output kind. |
| Read-only by default | No agent action installs, upgrades, edits project files or publishes. `inspect` writes only its state, caches and (with `--fixes`) a fix plan that a person applies. |

### MCP (optional)

`samanta mcp` serves the agent queries as a [Model Context
Protocol](https://modelcontextprotocol.io) server over stdio. It uses only
the standard library, so there is no extra dependency. It exposes 15 tools
(`samanta_summary`, `samanta_findings`, `samanta_show`,
`samanta_dependency`, `samanta_risk`, `samanta_security`, ...). All are
annotated `readOnlyHint`, and each answer is capped by `--max-bytes`
(default 65536) and refused, never truncated, when larger.
`samanta_inspect`, which re-runs the analysis, exists only with
`--allow-inspect`.

```json
{
  "mcpServers": {
    "samanta": {
      "command": "samanta",
      "args": ["mcp", "--project", "/path/to/project"]
    }
  }
}
```

The server was tested with JSON-RPC round trips in process and over a
stdio subprocess, not against a particular MCP client product. Details:
[docs/agent.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/agent.md),
[docs/mcp.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/mcp.md),
[docs/schemas.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/schemas.md).

## Benchmarks and accuracy

All numbers below are from
[docs/benchmarks.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/benchmarks.md):
SAMANTA 2.0.0rc1, measured on one machine (Windows 11, 12 CPUs, CPython
3.13.9). The scripts are in `benchmarks/`, so you can rerun them.

**The accuracy samples are small and hand-picked. They show that the
engines handle these documented changes. They are not estimates of
accuracy on arbitrary projects.**

### BREAK accuracy

28 hand-labelled usage sites in 7 real distributions (packaging, click,
Flask, itsdangerous, Jinja2, MarkupSafe, Werkzeug). Every label is checked
against the release wheels by patterns that import nothing.

| TP | FP | FN | TN | Precision | Recall | F1 |
| --- | --- | --- | --- | --- | --- | --- |
| 13 | 0 | 1 | 14 | 1.000 | 0.929 | 0.963 |

The results are repeatable (identical finding ids in 3 runs). The one false
negative is documented: click 8.1 removed `autocompletion=`, which
`click.option()` forwards through `**attrs` to a class chosen at run time.
Seeing that would need data-flow analysis of the library's function
bodies.

### SECURITY accuracy

16 items in 3 distributions (requests, idna, urllib3) covering 7 fixes. The
labels come from each project's own changelog, not from OSV.

| TP | FP | FN | TN | Precision | Recall | F1 |
| --- | --- | --- | --- | --- | --- | --- |
| 8 | 0 | 0 | 8 | 1.000 | 1.000 | 1.000 |

OSV's data changes over time, so a later run can differ. Exposure
(`api-referenced`, `runtime-observed`) has no ground truth here and is not
measured.

### Token efficiency

Output of the agent layer compared with a baseline: every engine report
the state contains, as standard JSON. Tokens were counted with `tiktoken`
`cl100k_base`, a public tokenizer; Claude's tokenizer is not public, so the
ratios matter more than the absolute counts. This run is the
`pallets` benchmark case (Flask, Werkzeug, Jinja2, itsdangerous,
MarkupSafe) with the upgrade engines:

| Output | Tokens | Share of baseline |
| --- | --- | --- |
| Baseline: all engine reports | 50,318 | 100% |
| `agent export` (the whole state) | 51,220 | 101.8% |
| `agent findings` (first page, brief) | 2,942 | 5.8% |
| `agent summary` | 1,334 | 2.7% |
| `agent dependency werkzeug` | 4,389 | 8.7% |
| `agent risk` | 292 | 0.6% |
| `agent show ID` (one finding with its evidence) | 217 | 0.4% |

Across the four measured runs:
- a summary is 2.7–8.7% of the baseline;
- one dependency is 5.6–10.2%;
- one finding with evidence is 0.4–4.2%.

The savings come from asking narrower questions, not from compressing the
data. The full export is 77–102% of the baseline, so it is meant for
archiving, not as agent context. Every baseline finding is present in the
export, and the agent layer stores each evidence record once (the baseline
repeats 3 to 25 of them).

### Performance

Median of 5 runs on a synthetic project of 201 files with a 20,000-call
tape:

| Step | Median |
| --- | --- |
| SURFACE | 186.5 ms |
| `agent inspect` (no BREAK) | 281.1 ms |
| `agent summary` (including the staleness check) | 18.0 ms |
| `agent inspect` with 2 BREAK targets: cold / cached snapshots / unchanged inputs reused | 378.5 / 107.8 / 43.0 ms |
| SECURITY, offline, 2,000 advisories | 151.6 ms |
| MCP `samanta_summary` | 21.0 ms |

Improvements found by these benchmarks during 2.0:

| Fix | Before | After |
| --- | --- | --- |
| SURFACE in a 415-distribution environment | 2,760 ms | 179 ms |
| `agent inspect` in that environment | 5,809 ms | 285 ms |
| Peak memory importing 2,000 OSV records (bounded reads) | 954 MiB | 5.17 MiB |
| SECURITY check: import sites located once per package instead of once per advisory | 1,450 ms | 160 ms |

## Safety, security and limitations

**What SAMANTA will not do on its own**
- Modify your code or dependency files. AUTO-FIX produces a plan and a
  diff. Writing requires `samanta fix --apply PLAN` with confirmation (or
  `--yes`); files whose hashes changed since planning are refused; backups
  are kept for `--restore`.
- Install, upgrade or publish anything. ADVISOR never installs candidates
  and never claims a version is `tested`.
- Execute package code during static analysis. SURFACE, FLOOR, BREAK,
  CHANGE-MAP and metadata reads parse files. Release downloads and
  archives are size-capped, and archive members with absolute paths, `..`
  or links are ignored.

**What the results mean**
- **Exposure is not exploitability.** SECURITY shows that a vulnerable
  version is installed, imported, referenced or called. It does not analyse
  whether attacker-controlled input reaches the vulnerable path. A package
  with no advisory is "no known vulnerability", never "secure".
- **Unknown stays unknown.** Compiled modules without stubs, names built
  at run time and untyped values give `unknown` findings or unresolved
  references, never guesses. BREAK checks names and signatures, not
  behaviour; use RECORD and REPLAY for behaviour.
- **The risk score is a documented policy, not a measurement.** A band
  covers only the assessed dimensions, and the report lists the ones not
  assessed.
- **Estimates are labelled.** PREDICT's output has certainty `estimate`
  and is never added to a risk score.

**Known constraints**
- Replay runs real code. Its side-effect guard sees only what CPython's
  audit hooks report: native I/O and writes on already-open handles are
  invisible to it. `--isolate` protects against crashes and hangs, not
  malicious code. **Replay is not a sandbox**: replay only tapes you
  trust.
- RECORD does not instrument operator dunders, properties or methods of C
  extension types, and does not see references bound before recording
  started.
- Secret redaction in tapes is heuristic. Review tapes before sharing
  them.
- The graph reflects the environment SAMANTA runs in. `poetry.lock` and
  `Pipfile.lock` are not read.
- The MCP server supports stdio only: no HTTP transport, no resources or
  prompts.
- CPython 3.11–3.14 only. PyPy and free-threaded builds are untested.

Everything is listed, engine by engine, in
[docs/limitations.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/limitations.md).
To report a vulnerability in SAMANTA, see
[SECURITY.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/SECURITY.md).

## Python API

Every engine is also a function. This example is verified against
2.0.0rc1:

```python
import samanta
from samanta.agent import query

report = samanta.analyze_break(".", "click", to_version="8.1.0")
for finding in report.breaking:
    print(finding.certainty, finding.subject, [f"{loc.file}:{loc.line}" for loc in finding.locations])

state = samanta.inspect_project(".", breaks=["click@8.1.0"])
print(query.summary(state)["findings"]["by_engine"])
print(query.risk(state, "click")["dependency"]["band"])

with samanta.record(["click"]) as recorder:      # RECORD, as in 1.x
    run_my_code()
recorder.tape.save("run.json")
print(samanta.replay(samanta.load_tape("run.json")).has_differences)
```

The other entry points are `analyze_surface`, `analyze_floor`,
`build_graph`, `analyze_coverage`, `analyze_security`, `assess_risk`,
`advise`, `analyze_changes`, `analyze_regression`, `analyze_ecosystem`,
`predict_upgrade`, `plan_fixes`, `apply_plan` and `plan_upgrade`. See the
[API reference](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/api-reference.md).

## Stability

From 1.0.0, SAMANTA follows [semantic versioning](https://semver.org/).
These are stable within a major version:
- the Python API in the API reference;
- CLI commands, options and exit codes;
- configuration keys;
- tape format version 1;
- the fields of the JSON reports.

2.0 removes nothing from 1.x:
- every 1.x command, option, exit code, configuration key and Python name
  works as before;
- tapes recorded by 0.1, 0.2 and 1.x load, replay and compare.

Some 1.x analyses report more after upgrading, because the analysis is
more accurate. For example, SURFACE names APIs used through decorators.
These changes are listed in the
[migration guide](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/migration-1-to-2.md).
From 2.0.0, the commands, Python names and JSON added in 2.0 are covered by
this contract too.

Not covered: the wording and layout of text output.

### Tested platforms

GitHub Actions runs the test suite on **Ubuntu, macOS and Windows ×
CPython 3.11, 3.12, 3.13 and 3.14** (12 jobs), plus lint and a job that
builds the wheel, installs it into a clean environment and smoke-tests the
CLI and the pytest plugin.

For 2.0.0, the suite has passed locally:
- Windows 11: 688 passed, 5 skipped, on each of 3.11–3.14;
- Linux (Ubuntu under WSL): 690 passed, 3 skipped, on each of 3.11–3.14.

On GitHub Actions, the last run before the version was set to 2.0.0 passed
all 12 test jobs (macOS included), lint and the wheel job.

The skipped tests are network tests and, on Windows, tests that need
symbolic links. macOS is covered by CI only. The CI badge above shows the
latest run for the `samanta-2.0` branch.

## Project

| | |
| --- | --- |
| Version | 2.0.0 (previous release: 1.0.0); [PyPI release history](https://pypi.org/project/samanta/#history) |
| Python | 3.11, 3.12, 3.13, 3.14 (CPython) |
| Runtime dependencies | `packaging>=23.0` |
| License | [MIT](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/LICENSE) |
| Changes | [CHANGELOG.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/CHANGELOG.md), [2.0.0 release notes](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/releases/2.0.0.md) |
| Roadmap | [docs/roadmap.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/roadmap.md) |
| Issues | [github.com/suvammpatra/SAMANTA/issues](https://github.com/suvammpatra/SAMANTA/issues) |
| Security reports | [SECURITY.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/SECURITY.md) |

### Documentation

| Topic | Pages |
| --- | --- |
| Getting around | [CLI reference](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/cli.md), [configuration](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/configuration.md), [Python API](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/api-reference.md), [architecture](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/architecture.md), [migration from 1.x](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/migration-1-to-2.md) |
| Recording | [tape format](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/tape-format.md), [replay safety](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/replay-safety.md) |
| Analysis | [SURFACE](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/surface.md), [FLOOR](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/floor.md), [BREAK](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/break.md), [graph](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/graph.md), [coverage](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/coverage.md), [CHANGE-MAP](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/change-map.md), [REGRESSION](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/regression.md), [ECOSYSTEM and PREDICT](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/ecosystem-and-predict.md) |
| Upgrades | [SECURITY](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/security-intelligence.md), [RISK](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/risk.md), [ADVISOR](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/advisor.md), [AUTO-FIX](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/auto-fix.md), [UPGRADE](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/upgrade.md) |
| Agents | [agent interface](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/agent.md), [MCP](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/mcp.md), [JSON schemas](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/schemas.md), [evidence model](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/evidence-model.md) |
| Quality | [benchmarks](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/benchmarks.md), [limitations](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/limitations.md), [security audit (0.2)](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/docs/audit-0.2.md) |

Examples: [`examples/`](https://github.com/suvammpatra/SAMANTA/tree/samanta-2.0/examples)
(recording, version drift, pytest, SURFACE and FLOOR, and the
programmatic API).

### Contributing

```console
uv sync                      # .venv with SAMANTA (editable), pytest and ruff
uv run pytest                # the full suite; offline and deterministic by default
uv run ruff check .
```

Every change needs tests, and every fixed bug a regression test that fails
without the fix. A command or option exists only when it works, is tested
and is documented. See
[CONTRIBUTING.md](https://github.com/suvammpatra/SAMANTA/blob/samanta-2.0/CONTRIBUTING.md).

Bug reports and feature requests go to
[GitHub issues](https://github.com/suvammpatra/SAMANTA/issues). Include the
SAMANTA version (`samanta --version`), Python version, platform, the
command, and its output (`--format json` where available). Review tapes
for secrets before attaching them.
