# SAMANTA 2.0.0: technical implementation blueprint

Status: proposal, written 2026-12-22 against the 1.0.0 release candidate
(the working tree after commit 1309fae plus the uncommitted 1.0.0 release
changes). This document describes what exists and what is to be built.
Names under "Proposed" are not implemented until the CHANGELOG says so.

**Implementation status** (updated as milestones land)

| Milestone | State |
| --- | --- |
| M0 baseline | done: 1.0.0 committed on `main` (064557d), tagged `v1.0.0`, published to PyPI; branch `samanta-2.0` created |
| M1 evidence model + snapshot format 2 + API DIFF + BREAK | done: committed (712dc18); CI passed on the pull request. Its deferred export and README/CHANGELOG/API-reference entries were added with M2 |
| M2 COVERAGE + DEPENDENCY GRAPH (+ agent interface, schemas, benchmarks) | done: committed (25fc246). `poetry.lock` and pinned-requirements locks of the original M2 scope are not read (only `uv.lock`, `pylock.toml`); see docs/graph.md. The agent interface, JSON schemas and the three benchmarks were added in this milestone (docs/agent.md, docs/schemas.md, docs/benchmarks.md) |
| M3–M8 (RISK, ADVISOR, SECURITY, AUTO-FIX, CHANGE-MAP, PREDICT, ECOSYSTEM, REGRESSION, UPGRADE pipeline, MCP server) | **done: committed as 2.0.0rc1 (23c135f); the version became 2.0.0 for the final release.** Deviations from this proposal are recorded in each engine's document; the largest: ADVISOR never sets `tested` (it does not install candidates or run tests); AUTO-FIX writes only on explicit approval and covers constraints and documented renames; MCP is implemented with the standard library (no SDK, no extra), read-only, stdio only |

**Contents**

1. Current architecture assessment
2. Existing functionality inventory
3. 2.0.0 feature architecture
4. Engine-to-engine integration design
5. Package and module structure
6. CLI command design
7. Data models and evidence representation
8. Dependency graph architecture
9. Security and offline architecture
10. Testing strategy
11. Documentation structure
12. Technical risks and unresolved questions
13. Implementation sequence and acceptance criteria

---

## 1. Current architecture assessment

SAMANTA 1.0.0 is 9,151 lines of Python in 25 modules, with 4,897 lines of
tests (418 tests). Its only runtime dependency is `packaging`. It has two
layers, which do not share a data model:

**Runtime layer (`samanta/core`, `samanta/storage`)**
- RECORD wraps third-party callables via an import hook (`instrumentation.py`,
  `recorder.py`) and writes JSON tapes, format version 1 (`storage/tape.py`).
- REPLAY re-executes the calls on a tape (`replay.py`). It includes:
  - object lineage;
  - an audit-hook side-effect guard (`effects.py`);
  - optional child-process isolation (`isolation.py`).
- COMPARE diffs outcomes (`comparator.py`).

**Static layer (`samanta/analyzers`)**
- `api_index.py` parses distributions with `ast` only. It produces `Symbol`
  trees (kind, parameters, bases, members, aliases, overloads) and resolves
  dotted names, following re-exports and base classes.
- `releases.py` provides:
  - release listings from the PyPI JSON API or a local directory;
  - in-memory archive reading with size and ratio limits and SHA-256 checks;
  - `Snapshot`, the parsed API of one release;
  - `ApiCache`, a SQLite store of listings and snapshots;
  - `ReleaseHistory`, which loads snapshots lazily and supports offline mode.
- SURFACE (`api_surface.py`) maps project references to dependency APIs.
  Each reference carries file:line and call shapes (number of positional
  arguments, keyword names). It can merge tape observations (`--tape`).
- FLOOR (`dependency_floor.py`) turns SURFACE usage into `ApiRequirement`s
  and binary-searches release history for the lowest version that satisfies
  them all.

**Strengths to keep**
- One static index serves the installed environment and historical releases.
  Every Gen 2 engine that asks "what changed between versions" can be built
  on `ReleaseHistory` plus `ApiIndex` without a second parser.
- Release files are read and never executed. Downloads are verified and
  capped, and snapshots are cached. Offline mode is already a first-class
  path.
- Every report has a JSON form with `kind` and `samanta_version`.
- Uncertainty is already explicit: `found`/`missing`/`unknown` in the index,
  `PARTIALLY_ANALYZABLE`/`UNKNOWN` in FLOOR, unresolved references in SURFACE.

**Weaknesses that 2.0 must address**

| # | Weakness | Where | Consequence for 2.0 |
|---|---|---|---|
| W1 | No shared finding/evidence model. Each engine has its own dataclasses and status vocabulary (`match`/`changed`…, `found`/`missing`…, `VERIFIED`/`TOO_LOW`…). | `replay.py`, `api_surface.py`, `dependency_floor.py` | RISK and ADVISOR cannot consume engine output generically. A common `Finding` is the first thing to build. |
| W2 | `Param` records only *whether* a default exists, not its value. Deprecations are not recorded. | `api_index.Param`, `Symbol` | BREAK cannot report default-value changes or deprecations until the snapshot format is extended (`SNAPSHOT_FORMAT` 1 → 2). |
| W3 | Compiled modules without stubs are opaque (`UNKNOWN`). | `api_index`, `releases._archive_members` | Packages like pandas and numpy are largely compiled. Without an extra source, BREAK and FLOOR will report much of their API as unknown. Mitigation: stub distributions (§12, R1). |
| W4 | No dependency graph. `analyzers/dependency.py` reads only *declared* first-level requirements; transitive dependencies and reverse constraints are unknown. | `dependency.py`, `storage/metadata.py` | ADVISOR, ECOSYSTEM and RISK need the graph. |
| W5 | REPLAY can only check the version installed in the current interpreter. | `replay.py` (in-process design) | Behavioural verification of a *candidate* version needs a second environment. That means installing third-party code, a new trust decision (§9). |
| W6 | `reporting.py` is one 543-line module of per-command formatters. | `reporting.py` | New engines get their own formatter modules (`samanta/reports/`), so `reporting.py` doesn't grow past maintainability. The existing module stays and is re-exported. |
| W7 | `cli.py` is one function-dispatch module (498 lines). | `cli.py` | Adding about 10 commands to one file would make it unreadable. New commands are registered from per-engine modules through a small registry; existing commands are unchanged. |

## 2. Existing functionality inventory

| Engine | Python API | CLI | Output | Tests |
|---|---|---|---|---|
| RECORD | `record`, `Recorder` | `record`, `report`, `tapes`, pytest `--samanta-record` | tape v1, text, JSON `recording` | test_recorder, test_streams_async, test_lineage, test_pytest_plugin |
| REPLAY | `replay`, `ReplayReport` | `replay [--context --junit --isolate --timeout --allow]` | text, JSON, JUnit | test_replay_and_compare, test_replay_safety, test_hardening |
| COMPARE | `compare`, `TapeComparison` | `compare [--strict --junit]` | text, JSON, JUnit | test_replay_and_compare, test_reporting_cli |
| SURFACE | `analyze_surface` | `surface [--tape --format --output]` | text, JSON `surface` | test_surface, test_analysis_integration |
| FLOOR | `analyze_floor` | `floor [--explain --strict --offline --find-links]` | text, JSON `floor` | test_floor, test_network (opt-in) |
| Support | `load_tape`, `Tape` | `init`, `deps` | `samanta.toml`, JSON `dependencies` | test_storage_and_config, test_dependency_analyzer |

**Reusable building blocks:**
- `ReleaseHistory.releases()` and `.snapshot()` give every release of a
  distribution and its parsed API, cached and offline-capable.
- `ApiIndex.resolve()` resolves a dotted name, through aliases, re-exports
  and base classes.
- `api_index.call_compatibility` checks a call shape against a signature.
- `SurfaceReport` lists the APIs a project uses, with file:line locations,
  call shapes and tape observation counts.
- `analyze_project()` lists declared dependencies.
- The `compare_tapes()` and `diff_outcomes()` primitives.
- The `effects` guard and `isolation` child process.

## 3. 2.0.0 feature architecture

2.0 adds a third layer, the **intelligence layer**. Its engines consume
evidence from the runtime and static layers and produce `Finding`s (§7).
Higher engines combine findings. No engine reaches into another engine's
internals; they exchange `Finding` lists and the shared reports.

```
             ┌───────────────────────────── Gen 4 interfaces ─────────────────────────────┐
             │ CLI · Python API · JSON Schemas · SARIF · GitHub Action · static HTML report │
             └───────────────────────────────────────▲────────────────────────────────────┘
 intelligence │  ADVISOR ◄── RISK ◄── PREDICT        │  AUTO-FIX (patches, never applied silently)
 layer        │     ▲         ▲  ▲                   │  REGRESSION (replay/compare × BREAK)
              │  ECOSYSTEM   SECURITY  COVERAGE      │  CHANGE-MAP (BREAK over a release range)
              │     ▲          ▲         ▲           │
 evidence     │  GRAPH      ADVISORY   BREAK ── API DIFF (snapshot × snapshot)
 layer        │     ▲        STORE       ▲
 (1.0, kept)  │  metadata  (OSV)   SURFACE · FLOOR · RECORD · REPLAY · COMPARE
              │              ReleaseHistory · ApiIndex · ApiCache (SQLite) · tapes (JSON)
```

| Engine | Responsibility | Built from | Produces |
|---|---|---|---|
| **API DIFF** (internal) | Structural diff of two `Snapshot`s: added, removed, kind-changed, signature-changed, default-changed, deprecated | `releases.Snapshot`, `ApiIndex` | `ApiChange` list |
| **BREAK** | Project-relevant impact of the API diff between two versions | API DIFF + SURFACE usage + `call_compatibility` | `Finding`s with certainty `confirmed`/`possible`/`unknown`, mapped to file:line |
| **CHANGE-MAP** | Which release introduced each change, over a version range | API DIFF on adjacent releases, cached; binary search for the introducing release | timeline of `ApiChange`s by version |
| **COVERAGE** | Static vs dynamic evidence per API | SURFACE (static refs, unresolved) + tapes (observed calls) + REPLAY contexts | per-API state: `static+observed`, `static-only`, `observed-only`, `unresolved` |
| **DEPENDENCY GRAPH** | Direct and transitive dependencies, constraints, reverse edges | installed metadata, lock files, declared deps, release `requires_dist` | `DependencyGraph` (§8) |
| **SECURITY** | Advisories affecting installed or candidate versions, plus exposure level | Advisory store (OSV) + GRAPH + SURFACE + tapes | `Finding`s with exposure `installed`/`imported`/`referenced`/`observed`/`unknown` |
| **REGRESSION** | Behavioural differences, explained against API changes | REPLAY/COMPARE results + BREAK findings for the same API | `explained` / `unexplained` behavioural changes |
| **ECOSYSTEM** | Constraint conflicts, upper caps that block upgrades, shared transitive pins | GRAPH + release metadata | blocker findings |
| **PREDICT** | Estimated impact where nothing was verified, always labelled `estimate` | CHANGE-MAP history (API churn per release, past breaking changes in minor releases), COVERAGE gaps | estimate findings with stated basis |
| **RISK** | Deterministic, explainable upgrade risk score | Findings from all of the above | score + factors + list of unassessed areas |
| **ADVISOR** | Recommended versions with reasons | ReleaseHistory candidates filtered by GRAPH constraints, BREAK, SECURITY, FLOOR, REGRESSION; ranked by RISK | recommendations, each with a verification level |
| **AUTO-FIX** | Reviewable patches: constraint updates and deterministic API migrations | BREAK rename evidence, ADVISOR, FLOOR; AST positions from SURFACE | unified diffs; application only with explicit approval |

### Verification levels (used by ADVISOR and RISK)

A recommendation states the strongest evidence it has, and no more:

1. `resolvable`: satisfies all known constraints (GRAPH). Says nothing
   about behaviour.
2. `api-compatible`: BREAK found no confirmed or possible break in the
   project's *resolved* usage, and lists the unresolved usage.
3. `replayed`: tapes replayed against that version in a separate
   environment, with no unexplained changes. The result is only as good
   as COVERAGE.
4. `tested`: the project's tests passed in that environment. SAMANTA reports
   that they passed and does not interpret it further.

An installed version, or a successful installation, never raises a version
above level 1.

## 4. Engine-to-engine integration design

The integration workflow becomes one command (`samanta upgrade`) and one
API (`samanta.plan_upgrade`). Each stage can also be run on its own.

```
analyze      SURFACE(project, tapes) ──► usage            GRAPH(env, lock) ──► graph
detect       BREAK(usage, from=installed, to=target) ──► break findings
             CHANGE-MAP (only with --explain/--history)
measure      COVERAGE(usage, tapes) ──► coverage findings, gaps
assess       FLOOR(usage) · SECURITY(graph, usage) · ECOSYSTEM(graph, target)
             REGRESSION(tapes, replay results if provided)
             PREDICT(history, coverage) ──► estimates
score        RISK(all findings) ──► score, factors, unassessed
recommend    ADVISOR(candidates, findings, risk) ──► recommendations
fix          AUTO-FIX(findings) ──► patches (written to .samanta/fixes, not applied)
validate     optional, explicit: build candidate env (wheels only) → replay/test → REGRESSION
```

**Rules**
- **Stage outputs are data.** Each stage returns a report with `to_dict()`.
  The `upgrade` report embeds stage reports by reference (their `kind` plus
  finding ids), so a stage can be re-run and diffed on its own.
- **No hidden I/O between stages.** Network access happens only in
  `ReleaseHistory`, the advisory store and the optional candidate
  environment. Each of these takes an `offline` flag, and each records what
  it fetched (`downloads`, `advisory_db_age`).
- **One context object (`AnalysisContext`).** It is created once per run and
  holds:
  - project dir and config;
  - `ReleaseHistory`, `ApiCache` and advisory store;
  - the `offline` flag;
  - the clock (for reproducible timestamps in tests).

  Engines take it as their first argument. Today `analyze_floor` builds its
  own history; it keeps its signature and builds a context internally (no
  API break).
- **Determinism.** Engines sort their outputs, finding ids are content
  hashes, and RISK weights are constants in code with a version number in
  the report. The same inputs (cache contents, advisory DB snapshot, tapes)
  give byte-identical JSON apart from the `generated` timestamp, and
  `--reproducible` removes that too.

## 5. Package and module structure

Existing modules stay where they are, and public import paths are unchanged.
New modules (★):

```
samanta/
  __init__.py            + analyze_break, analyze_coverage, build_graph, analyze_security, plan_upgrade, ... (lazy)
  cli.py                 unchanged commands; ★ registers new commands from samanta/commands/
  config.py              ★ new optional keys: [tool.samanta.advisories], [tool.samanta.upgrade]
  reporting.py           unchanged (1.x formatters)
  ★ evidence.py          Finding, Evidence, Location, certainty/severity constants, finding ids, AnalysisContext
  ★ commands/            one module per new CLI command (argparse setup + handler), thin
  ★ reports/             text/JSON/SARIF/HTML formatters for 2.0 reports
  core/                  unchanged (RECORD/REPLAY/COMPARE)
  analyzers/
    api_index.py         ★ Param.default (source text), Symbol.deprecated; SNAPSHOT_FORMAT 2
    releases.py          ★ Release.requires_dist (from PyPI per-version JSON / wheel METADATA, read-only)
    ★ api_diff.py        API DIFF: Snapshot × Snapshot → ApiChange list (pure function)
    ★ breaking.py        BREAK: ApiChange × SurfaceReport → Findings
    ★ change_map.py      CHANGE-MAP
    ★ graph.py           DEPENDENCY GRAPH: installed metadata, uv.lock, pylock.toml, poetry.lock, pinned requirements
    ★ advisories.py      advisory store (SQLite table in the same cache dir), OSV parsing and validation
    api_surface.py, dependency_floor.py, dependency.py   unchanged except for emitting Findings via adapters
  ★ upgrade/
    coverage.py          COVERAGE
    security.py          SECURITY exposure analysis
    regression.py        REGRESSION
    ecosystem.py         ECOSYSTEM
    predict.py           PREDICT (estimates only)
    risk.py              RISK (weights table, versioned)
    advisor.py           ADVISOR
    fix.py               AUTO-FIX (patch generation, approval, backups, validation)
    candidate_env.py     optional candidate environment (venv + pip --only-binary=:all:), explicit opt-in
    plan.py              the `upgrade` pipeline
  integrations/
    pytest_plugin.py     unchanged
  ★ schemas/             JSON Schema files for every --format json document (shipped in the wheel)
action.yml               ★ GitHub Action (composite; runs the installed CLI, uploads SARIF)
```

Why `upgrade/` is separate from `analyzers/`: analyzers turn *code and
metadata* into facts. `upgrade/` turns *facts* into judgements. Judgement
code must never read archives or the network directly. Keeping the two
apart makes that rule checkable in review and testable with fakes.

## 6. CLI command design

The existing commands, options, exit codes and JSON fields are unchanged.
New commands follow the same conventions:
- `--format {text,json}` (and `sarif` where it applies) with `--output FILE`;
- `--offline`, `--index-url`, `--find-links`, `--cache-dir`, as in FLOOR;
- exit codes 0 = nothing found, 1 = findings at or above the threshold,
  2 = usage error or analysis could not run.

| Command | Purpose | Key options |
|---|---|---|
| `samanta break DIST [--from V] [--to V]` | Breaking changes between two versions, mapped to the project's usage. `--from` defaults to the installed version, `--to` to the newest stable release. | `--all-changes` (also list changes the project does not use), `--fail-on {confirmed,possible}` |
| `samanta changes DIST --from V --to V` | CHANGE-MAP: the release that introduced each change | `--api NAME` |
| `samanta coverage` | Static vs observed usage per API | `--tape T...`, `--dependency D` |
| `samanta graph` | Dependency graph | `--source {env,lock,declared}`, `--why DIST`, `--format {text,json,dot}` |
| `samanta advisories update` | Refresh the local advisory store | `--from-file osv-PyPI.zip` (offline import), `--max-age` |
| `samanta security` | Advisories affecting the environment or a candidate, with exposure | `--candidate DIST==V`, `--fail-on {referenced,installed}` |
| `samanta regression --baseline TAPE [--candidate TAPE]` | Behavioural changes explained or unexplained by BREAK | `--junit` |
| `samanta ecosystem` | Constraint conflicts and upgrade blockers | `--target DIST==V` |
| `samanta predict DIST --to V` | Estimates, labelled as such | |
| `samanta risk DIST --to V` | Explained risk score | `--max-score N` |
| `samanta advise [DIST]` | Recommended versions | `--policy {newest-safe,least-change}` |
| `samanta fix DIST --to V` | Write patches to `.samanta/fixes/` | `--apply` (needs confirmation or `--yes`), `--validate` |
| `samanta upgrade DIST --to V` | The full pipeline (§4) | `--verify` (candidate env + replay; explicit opt-in), `--format sarif` |

## 7. Data models and evidence representation

The shared model, in `samanta/evidence.py`, is plain dataclasses with
`to_dict`/`from_dict`. It uses only the standard library and `packaging`.

```python
@dataclass(frozen=True)
class Location:
    file: str            # project-relative, '/' separators
    line: int
    column: int | None = None

@dataclass(frozen=True)
class Evidence:
    kind: str            # release-snapshot | installed-index | static-usage | tape | replay | advisory | graph | heuristic
    source: str          # e.g. "datakit 2.0 (datakit-2.0-py3-none-any.whl, sha256 ab12…)", "OSV PYSEC-2023-74 (db 2026-12-20)"
    detail: str          # one human sentence; never a bare value
    data: dict[str, Any] = field(default_factory=dict)   # machine-readable specifics

@dataclass
class Finding:
    engine: str          # break | coverage | security | floor | regression | ecosystem | predict | risk | advisor
    code: str            # stable kebab-case code, e.g. api-removed, keyword-removed, default-changed, vulnerable-version
    certainty: str       # confirmed | possible | unknown | estimate
    severity: str        # high | medium | low | info   (fixed per code; documented table)
    distribution: str
    subject: str         # API dotted name, advisory id, or distribution
    message: str
    locations: list[Location]
    evidence: list[Evidence]
    limitations: list[str]
    id: str              # sha256 over (engine, code, distribution, subject, sorted locations)[:16]
```

**Vocabulary**

| Certainty | Meaning | Example |
|---|---|---|
| `confirmed` | Both sides were analysed and the project's resolved usage is affected | `fetch(timeout=…)` used at app.py:12; `timeout` absent from `fetch` in 3.0 |
| `possible` | The change is real, but whether it affects the project depends on runtime values or unresolvable code | default of `retries` changed from `3` to `0`; the project calls `fetch` without `retries` |
| `unknown` | Not determinable from the evidence | `pandas._libs` is compiled without stubs |
| `estimate` | PREDICT output only. Never mixed into confirmed counts | "3 of the last 4 minor releases removed public APIs" |

**Rules**
- A `Finding` without `evidence` is a bug; a test enforces this for every
  engine.
- `unknown` is never silently dropped, and RISK counts it separately.

**JSON documents**
- Every new report keeps the 1.x envelope: `kind`, `samanta_version`. It
  adds `schema_version`, `generated`, `offline`, `sources` (what was read,
  with age), `findings`, `unassessed` and `notes`.
- A JSON Schema per `kind` ships in `samanta/schemas/`. A test validates
  every CLI JSON output against its schema.

**Existing engines** get adapters (`floor_findings(report)`,
`replay_findings(report)`, `surface_findings(report)`). Their own JSON
documents do not change.

**Snapshot format 2**
- `Param.default`: the default's source text, via `ast.unparse`, truncated
  to 200 characters, or `None`.
- `Symbol.deprecated`: `{"via": "decorator|warn", "detail": str}`, set by:
  - a `@deprecated(...)` decorator (`warnings.deprecated` or
    `typing_extensions.deprecated`);
  - a `warnings.warn(..., DeprecationWarning|PendingDeprecationWarning|FutureWarning)`
    at the top level of the function body.
- Both fields are optional in `to_dict`. `SNAPSHOT_FORMAT` becomes 2, so
  cached v1 snapshots are re-parsed. That invalidation is what the constant
  exists for.

## 8. Dependency graph architecture

```python
@dataclass
class Node:
    name: str                 # canonical distribution name
    version: str | None       # installed or locked version
    source: str               # env | uv.lock | pylock.toml | poetry.lock | requirements | declared
    direct: bool              # declared by the project

@dataclass
class Edge:
    parent: str               # canonical name, or "<project>"
    child: str
    specifier: str            # as written, e.g. ">=1.5,<3"
    marker: str | None        # environment marker, as written
    active: bool | None       # marker evaluated for the target environment; None = not evaluable
    extra: str | None

class DependencyGraph:
    nodes: dict[str, Node]; edges: list[Edge]
    def dependents(self, name) -> list[Edge]       # reverse edges = constraints on `name`
    def allowed(self, name, version) -> tuple[bool, list[Edge]]   # does `version` satisfy every active constraint?
    def paths(self, name) -> list[list[str]]       # "why is X installed"
```

**Sources**, used in this order and always named in the report:
1. **Lock files.** Parsed with `tomllib` only, never executed:
   - `pylock.toml` (PEP 751);
   - `uv.lock`;
   - `poetry.lock`;
   - `requirements*.txt` with `==` pins.
2. **The installed environment**, through `importlib.metadata`: `Requires-Dist`
   for every distribution, with markers evaluated by `packaging.markers` for
   the running interpreter.
3. **Declared dependencies**: `analyzers/dependency.py`, unchanged.
4. **Candidate metadata**, for hypothetical upgrades: `requires_dist` from
   the PyPI per-version JSON, or from the wheel's `METADATA` read from the
   archive already downloaded for its snapshot. Cached with the snapshot.

**Not in scope for 2.0: dependency resolution.** SAMANTA does not run a
resolver. ADVISOR checks a candidate against the graph's existing reverse
constraints, lists the candidate's new or changed requirements, and reports
"may require changes to: numpy>=2.0 (installed 1.26.4)". It does not claim
that an environment exists. Resolution stays with pip or uv (open question
Q3).

## 9. Security and offline architecture

**Untrusted inputs**

| Input | Validation (new items ★) |
|---|---|
| tapes | existing: structure, package names, regex limits, JSON depth |
| release archives | existing: size/ratio/member caps, SHA-256, in-memory read, `ast` only |
| ★ lock files | size cap; `tomllib` parse; names validated with `canonicalize_name`; versions with `Version`; unknown keys ignored; paths in lock entries never opened |
| ★ advisory data | size cap per record and per import; schema validation of the fields used; `affected.ranges` parsed with `packaging`; no URL in an advisory is fetched; text fields length-capped and control characters stripped before display |
| ★ PyPI `requires_dist` | parsed with `packaging.requirements.Requirement`; unparsable entries reported, not guessed |
| ★ patches (AUTO-FIX) | target files must resolve inside the project root (no symlink escape); file hash checked between plan and apply; backups written first; no file outside `.samanta/` is written without `--apply` |

**Execution boundary.** Analysis never executes third-party code. The single
exception is the explicit `--verify` / `candidate_env.py` path:
- It creates a venv in `.samanta/envs/`, installs with
  `--only-binary=:all:` (no sdist build scripts), and runs replay or tests
  there.
- The CLI and docs say plainly that this executes the dependency's code, as
  installing it normally would.
- It is never enabled by default or by `upgrade` without the flag.

**Advisories**
- Source: [OSV](https://osv.dev), which aggregates PyPA (PYSEC) and GitHub
  (GHSA) advisories.
- Online: the `querybatch` API, by package and version. Bulk: the published
  `PyPI/all.zip` export, which can also be imported from a file for
  air-gapped use.
- Store: an `advisories` table in the existing cache directory, with fetch
  time and source recorded.
- Reports always show the store's age. With no store, SECURITY reports
  `unknown` ("no advisory data"), never "no vulnerabilities".

**Offline-first**
- SURFACE, COVERAGE, GRAPH (env and lock sources), REGRESSION, RISK and
  AUTO-FIX planning work with no network access.
- BREAK, CHANGE-MAP, FLOOR, ADVISOR and PREDICT work offline from the
  snapshot cache or `--find-links`.
- SECURITY works offline from the advisory store.
- Tests prove this (§10).

## 10. Testing strategy

**Rule zero.** Before any existing module is modified, the full 1.0 suite
(418 tests) must pass on the branch. It runs in every CI job, unchanged.
No existing test may be weakened.

| Layer | What | How |
|---|---|---|
| Unit, per engine | Every `ApiChange` kind, every finding code, every certainty | **Synthetic release fixtures** written as wheels in a `--find-links` directory, as in `tests/test_floor.py`. For BREAK, `tests/test_break.py` has a `netkit` 1.0 → 2.0 series with one change of each kind: removal, addition, new required parameter, removed keyword, default change, deprecation by `warnings.warn`, kind change function → class, signature-changing decorator, compiled-only module. Rename-via-alias fixtures come with AUTO-FIX (M6). |
| Golden outputs | JSON documents byte-identical with `--reproducible` | `tests/golden/*.json`, regenerated only by an explicit script |
| Schemas | Every `--format json` output validates | `samanta/schemas/*.json`, checked by a stdlib-only validator test (no runtime dependency) |
| Integration | Pipeline end to end: synthetic project + releases dir + tape + advisory fixture → `samanta upgrade` | `tests/test_upgrade_pipeline.py` |
| Offline proof | No socket opened in offline mode | fixture that patches `socket.socket.connect` to fail; runs every command with `--offline` |
| Adversarial | Hostile advisory JSON (deep, huge, wrong types, ReDoS-shaped strings), hostile lock files, patch targets via symlink and `..`, concurrent cache writers | `tests/test_security_2.py` |
| Compatibility | 1.0 tape fixture, 0.1 tape fixture; snapshot v1 cache entries are invalidated, not misread; every 1.x CLI JSON field still present | `tests/test_compatibility.py` (extended) |
| Real-world (opt-in) | BREAK `packaging` 21.3 → 22.0 (known removal: `LegacyVersion`); SECURITY on `requests==2.30.0` (OSV PYSEC/GHSA for CVE-2023-32681) | `-m network`, never in default CI |
| Platforms | Ubuntu/macOS/Windows × 3.11–3.14, as today, plus the wheel smoke test extended to each new command | `ci.yml` matrix unchanged |

## 11. Documentation structure

New pages:
- `docs/break.md`, `docs/change-map.md`, `docs/coverage.md`, `docs/graph.md`
- `docs/security-intelligence.md`, `docs/regression.md`
- `docs/ecosystem-and-predict.md`, `docs/risk.md` (the full weights table)
- `docs/advisor.md`, `docs/auto-fix.md`, `docs/upgrade.md` (the pipeline)
- `docs/evidence-model.md` (the `Finding` model and the certainty and
  severity tables)
- `docs/github-action.md`
- `docs/migration-1-to-2.md`

Updated pages:
- `docs/architecture.md`, with a third-layer section
- `docs/cli.md`, `docs/api-reference.md` (new stable names)
- `docs/configuration.md`, `docs/limitations.md` (one section per engine)
- `SECURITY.md`, which gets the execution-boundary statement
- README, CHANGELOG, `docs/releases/2.0.0.md`

Each engine page has the same sections: purpose, quick example, what it
reads (and whether it uses the network), output fields, certainty rules,
limitations, troubleshooting.

## 12. Technical risks and unresolved questions

**Risks**

| # | Risk | Likelihood / impact | Mitigation |
|---|---|---|---|
| R1 | Compiled packages (pandas, numpy, pydantic-core) are mostly opaque to `ast`. BREAK and FLOOR would answer `unknown` for much of the API users care most about. | high / high | Stub companions: also snapshot `pandas-stubs`, `types-*` and typeshed-style distributions, and record that the evidence came from stubs (stubs can lag the runtime). Report the opaque share per dependency. Never infer from absence in an opaque module. |
| R2 | Rename detection for AUTO-FIX gives false positives | medium / high | Only *evidence-backed* renames are auto-fixable: an alias in the old or new version that points to the same canonical object, or a deprecation message naming the replacement that resolves to an API with a compatible signature. Everything else is "manual". |
| R3 | Download volume for CHANGE-MAP over long histories | medium / medium | Binary search per change (as FLOOR does); snapshot cache; `--max-releases`; progress reporting |
| R4 | `--verify` executes third-party code | certain when used / high | Explicit opt-in, wheels only, separate venv, documented. Never part of default or offline runs. |
| R5 | Risk scores read as authoritative | medium / high | Score shown with its factors and its "unassessed" list. The band is `UNASSESSED` when the evidence completeness is below a threshold. Weights are versioned and documented. |
| R6 | Advisory symbol data is sparse for PyPI. Most advisories name only package and version ranges. | high / medium | Exposure levels (§9) make "referenced" a strict subset, reported only when the advisory names symbols that SURFACE resolves. To be measured on the real OSV PyPI export in M3 before any claim. |
| R7 | Scope: 12 new engines in one major release | high / high | §13 orders the work so each milestone ships a usable, tested slice. M1–M5 are the minimum for a coherent 2.0. Gen 4 surfaces beyond CLI/API/SARIF/Action/HTML are not 2.0.0 work (Q5). |
| R8 | OSV data licensing and attribution | low / medium | Data is fetched by the user at runtime, never shipped in the wheel. Attribution in reports and docs; terms checked in M3. |

**Unresolved questions** (decisions for the maintainer; my recommendation is
in brackets)

- **Q1.** 1.0.0 is not yet committed or published. Publish 1.0.0 before 2.0
  work lands on `main`? [Yes. It is the stable baseline that 2.0 promises
  compatibility with.]
- **Q2.** Should 2.0.0 break anything in the 1.x contract, or only add?
  Under semantic versioning, an additive release would be 1.x.
  [Additive only. Use the major version for the product change, and list
  in the migration guide that nothing was removed.]
- **Q3.** Delegate resolution to `uv pip compile` / `pip install --dry-run
  --report` when available, as optional evidence for ADVISOR? [Yes, as an
  optional `resolver` evidence source, labelled as such; not required.]
- **Q4.** May SAMANTA take a runtime dependency on a JSON Schema validator?
  [No. Keep `packaging` as the only dependency. Schemas are validated in
  tests with a small stdlib validator for the subset used.]
- **Q5.** Gen 4 scope for 2.0.0. [In: CLI, Python API, JSON Schemas, SARIF,
  GitHub Action, static HTML report. Out, as separate repositories after
  2.0: VS Code extension and the optional cloud service; 2.0 freezes the
  JSON contracts they would consume.]
- **Q6.** Should AI-generated explanations ever be included? [Not in 2.0.
  The deterministic core comes first. A future optional plugin may add
  text, but never changes findings.]

## 13. Implementation sequence and acceptance criteria

All work happens on a `samanta-2.0` branch, after 1.0.0 is committed on
`main`. A milestone is done only when its criteria are met *and* the full
suite passes on Windows and Linux locally and on the 12-job CI.

| M | Scope | Acceptance criteria (measurable) |
|---|---|---|
| **M0** | Baseline: commit 1.0.0, create the branch, this blueprint | 418 tests pass; CI 12/12 green on the branch head |
| **M1** | `evidence.py`; snapshot format 2 (defaults, deprecations); API DIFF; **BREAK** + `samanta break` + Python API + docs | One test per `ApiChange` kind and per certainty; synthetic `datakit` 1.0→3.0 gives the documented expected findings exactly (golden JSON); works offline from cache (socket guard test); cached v1 snapshots are re-parsed (test); `docs/break.md` |
| **M2** | **COVERAGE**; **DEPENDENCY GRAPH** (env + uv.lock + pylock.toml + poetry.lock + pinned requirements) + `graph --why` | Coverage states exactly match fixture tapes and sources; graph from each lock-file fixture equals the expected nodes and edges; hostile lock-file tests; offline |
| **M3** | Advisory store + **SECURITY** | OSV fixture import; affected-range evaluation against 20+ version cases; exposure levels; "no data" yields `unknown`; offline from store; opt-in real check on `requests==2.30.0`; R6 measured and documented |
| **M4** | **CHANGE-MAP**, **REGRESSION** | Introducing release found for every fixture change with ≤ ⌈log₂ n⌉+2 snapshots each; regression marks changed calls as explained when a BREAK finding names the same API, unexplained otherwise |
| **M5** | **ECOSYSTEM**, **PREDICT**, **RISK**, **ADVISOR**, `samanta upgrade` | RISK: weights table documented; same inputs give an identical score (property test); unknowns appear in `unassessed` and never lower the score. ADVISOR: every recommendation carries a verification level and evidence; no recommendation above `resolvable` without BREAK evidence. Pipeline integration test |
| **M6** | **AUTO-FIX** | Patches are unified diffs; no write outside `.samanta/` without `--apply`; apply refuses changed files (hash), symlinks and paths outside the root; backups restore byte-identical; constraint edits keep TOML formatting; rename fixes only with R2 evidence; `--validate` re-runs SURFACE/BREAK on the patched copy |
| **M7** | Gen 4: JSON Schemas, SARIF, `action.yml`, static HTML report | Every JSON output validates; SARIF validates against the 2.1.0 schema subset; the Action runs in this repo's CI on the example project |
| **M8** | Hardening and release: adversarial suite, offline proof for all commands, docs complete, migration guide, wheel/sdist clean-env tests, `docs/releases/2.0.0.md` | Every §8 release requirement in the 2.0 directive met; zizmor clean; no `TODO` in shipped code; 2.0.0 tagged only on explicit approval |

**Highest-priority work: M1.** BREAK is the engine every other Gen 2
engine consumes:
- RISK, ADVISOR, REGRESSION and AUTO-FIX all need its findings;
- CHANGE-MAP is BREAK run over a release range.

It also has the best foundation: `ReleaseHistory`, snapshots, the cache and
`call_compatibility` already exist and are tested. M1's only change to
existing code is additive. It adds two optional fields to the snapshot
parser and bumps the snapshot format; tape format, public APIs and CLI are
untouched.
