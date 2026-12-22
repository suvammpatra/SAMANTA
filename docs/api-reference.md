# Python API reference

Everything below is importable from the top-level package. The names are
loaded on first use, so `import samanta` stays cheap:

```python
import samanta

samanta.record, samanta.Recorder        # RECORD
samanta.replay, samanta.ReplayReport    # REPLAY
samanta.compare, samanta.TapeComparison # COMPARE
samanta.Tape, samanta.load_tape         # tapes
samanta.analyze_surface                 # SURFACE
samanta.analyze_floor                   # FLOOR
samanta.analyze_break                   # BREAK              (2.0 development line)
samanta.build_graph                     # DEPENDENCY GRAPH   (2.0 development line)
samanta.analyze_coverage                # COVERAGE           (2.0 development line)
samanta.inspect_project                 # agent state        (2.0 development line)
samanta.analyze_security                # SECURITY           (2.0 development line)
samanta.analyze_changes                 # CHANGE-MAP         (2.0 development line)
samanta.analyze_regression              # REGRESSION         (2.0 development line)
samanta.analyze_ecosystem               # ECOSYSTEM          (2.0 development line)
samanta.predict_upgrade                 # PREDICT            (2.0 development line)
samanta.assess_risk                     # RISK               (2.0 development line)
samanta.advise                          # ADVISOR            (2.0 development line)
samanta.plan_fixes, samanta.apply_plan  # AUTO-FIX           (2.0 development line)
samanta.plan_upgrade                    # upgrade pipeline   (2.0 development line)
samanta.__version__
```

The 2.0 names are new on the `samanta-2.0` branch (release candidate
`2.0.0rc1`) and are not in 1.0.0. Until 2.0.0 is released they may still
change. They are documented in the 2.0 section at the end of this page.
Every 1.0 name keeps its signature and behaviour.

Everything listed here is the stable public API of 1.x and follows semantic
versioning (see "Stability" in the README). Anything not listed here is
internal and may change in any release. Every report object has `to_dict()`, which returns the same JSON
structure the CLI prints with `--format json`. Each has a `"kind"` field
(`recording`, `replay`, `comparison`, `surface` or `floor`) and
`samanta_version`.

## RECORD

```python
samanta.record(packages, **options) -> Recorder
samanta.Recorder(
    packages: Iterable[str],                 # top-level import names, e.g. ["requests", "packaging"]
    *,
    project_roots: Iterable[path] | None = None,   # first-party code; default: the current directory
    limits: SerializerLimits | None = None,        # samanta.core.serializer.SerializerLimits
    capture_warnings: bool = True,
    capture_effects: bool = True,
    max_calls: int = 100_000,
    command: list[str] | None = None,              # stored in the tape metadata
)
```

`Recorder` is a context manager: `start()` on enter, `stop()` on exit.
`recorder.tape` is the `Tape` afterwards, and `recorder.running` tells whether
it is still recording. Only calls from code under `project_roots` into
`packages` are recorded. Package names that are not valid import names, are
part of the standard library, or are `samanta` itself are refused with
`samanta.core.recorder.RecordingError`.

```python
with samanta.record(["packaging"], project_roots=["src"]) as recorder:
    run_my_code()
recorder.tape.save(".samanta/tapes/run.json")
```

## Tapes

```python
samanta.load_tape(path) -> Tape           # raises samanta.storage.tape.TapeFormatError on bad input
Tape(metadata: dict, calls: list[dict], ...)
tape.save(path)
tape.calls                                # list of call records (docs/tape-format.md)
tape.metadata                             # packages, versions, limits, platform, ...
```

Loading validates the whole structure. Package names must be valid
non-stdlib import names, nesting is limited to 256 levels, limits are capped,
and redaction patterns must pass the regex safety check. Every problem is a
`TapeFormatError` that names the field.

## REPLAY

```python
samanta.replay(
    tape: Tape,
    *,
    include: Sequence[str] = (),             # fnmatch on targets, e.g. "packaging.version:*"
    exclude: Sequence[str] = (),
    check_determinism: bool = False,         # run stateless calls twice
    strict: bool = False,                    # compare private state too
    allow: Iterable[str] = {"file-read", "native"},   # side-effect categories allowed during replay
    isolate: bool = False,                   # child process
    timeout: float | None = None,            # per call; needs isolate=True
    contexts: Sequence[str] = (),            # pytest node ids or fnmatch patterns
) -> ReplayReport
```

`ReplayReport.results` holds `ReplayedCall` objects with these fields:

* `call_id`, `target`, `status`;
* `reason`, `differences`;
* `context`, the pytest node id;
* `notes`.

`status` is one of the lowercase strings `"match"`, `"changed"`,
`"nondeterministic"`, `"blocked"`, `"error"`, `"timeout"`, `"crashed"` and
`"skipped"`. They are also available as constants in `samanta.core.replay`
(`MATCH`, `CHANGED`, ...). The text report prints them in uppercase.

`ReplayReport` also has `has_differences`, `count(status)`,
`package_changes`, `allowed_effects`, `isolated` and `notes`. In
`to_dict()`, `summary` holds the count of each status.

`contexts` selects calls recorded in matching tests. Calls that *produced*
the objects those calls use are replayed too, transitively. When nothing
matches, `ValueError` is raised; its message lists the contexts the tape
has.

## COMPARE

```python
samanta.compare(baseline: Tape, candidate: Tape, *, strict: bool = False) -> TapeComparison
```

Calls are aligned by target and arguments. The result lists changed calls,
calls only in one tape, and package version changes.

## Reports as text and JUnit XML

`samanta.reporting` renders the same text the CLI prints:

| Function | Input |
| --- | --- |
| `recording_report(tape, verbose=False)` | a `Tape` |
| `replay_report(report, verbose=False)` | a `ReplayReport` |
| `comparison_report(comparison)` | a `TapeComparison` |
| `surface_report(report, verbose=False)` | a `SurfaceReport` |
| `floor_report(report, explain=set(), verbose=False)` | a `FloorReport` |
| `replay_junit(report)`, `comparison_junit(comparison)` | JUnit XML documents (strings) |
| `recording_summary(tape)`, `contexts_summary(tape)` | dicts / lists for JSON output |

## SURFACE

```python
from samanta.analyzers.api_surface import analyze_surface

analyze_surface(
    project_dir,
    *,
    paths: Sequence[path] = (),              # default: the whole project
    exclude: Sequence[str] = (),             # fnmatch on relative paths
    tapes: Iterable[Tape] = (),              # merged as observed usage
    check_installed: bool = True,            # look APIs up in the installed distributions
) -> SurfaceReport
```

`SurfaceReport` has the following attributes:

* `dependencies`: `{distribution: DependencySurface}`, each with `apis`
  (`{name: ApiUsage}`), `unresolved`, `coverage` and `declared`;
* `coverage`, `unused_declared`, `undeclared`;
* `unmapped_imports`, `file_errors`, `notes`.

Fields and semantics: [surface.md](surface.md).

The static index can also be used directly:

```python
from samanta.analyzers.api_index import ApiIndex, installed_source

index = ApiIndex(installed_source("packaging"))      # None if not installed / no RECORD
resolution = index.resolve("packaging.version.Version.release")
resolution.status, resolution.kind, resolution.canonical   # "found", "property", "packaging.version.Version.release"
```

## FLOOR

```python
from samanta.analyzers.dependency_floor import analyze_floor

analyze_floor(
    project_dir,
    *,
    history: ReleaseHistory | None = None,   # custom release source + cache (tests, mirrors)
    index_url: str = "https://pypi.org",
    find_links: path | None = None,          # local directory of wheels/sdists instead of an index
    offline: bool = False,
    refresh: bool = False,
    cache_dir: path | None = None,
    use_cache: bool = True,
    dependencies: Iterable[str] = (),        # only these distributions
    paths=(), exclude=(), tapes=(),          # as for analyze_surface
    explain: Iterable[str] = (),             # search each API's introduction version for these
    check_removals: bool = True,
) -> FloorReport
```

`FloorReport.dependencies` maps each distribution name to a `DependencyFloor`
with these fields:

* `status` (one of `VERIFIED`, `TOO_LOW`, `OVER_TIGHT`,
  `PARTIALLY_ANALYZABLE`, `UNKNOWN`) and `summary`;
* `declared_floor`, `inferred_floor`, `inferred_exact`;
* `requirements`: `ApiRequirement` objects with `observations` per version;
* `binding`, `failing_at_declared`, `removals`;
* `versions_inspected`, `unusable_versions`, `coverage`, `notes`.

Semantics: [floor.md](floor.md).

Release sources live in `samanta.analyzers.releases`:

* `PyPIIndex(index_url, fetch=None)`. `fetch(url, limit) -> bytes` can be
  replaced, for example by a test double or a proxy-aware fetcher. It must
  return the bytes or raise `ReleaseError`.
* `LocalDirectory(directory)`.
* `ApiCache(directory=None)`, a SQLite cache and context manager.
* `ReleaseHistory(source, cache, offline=False, refresh=False)`.
* `snapshot_from_archive(distribution, version, filename, data, roots)`
  parses a wheel or sdist held in memory. It never extracts or executes
  anything.

## 2.0 development line

### BREAK

```python
samanta.analyze_break(
    project_dir, distribution, *,
    from_version: str | None = None,         # default: the installed version
    to_version: str | None = None,           # default: the newest stable, non-yanked release
    history=None, index_url="https://pypi.org", find_links=None, offline=False, refresh=False,
    cache_dir=None, use_cache=True, paths=(), exclude=(), tapes=(),
    all_changes: bool = False,               # also list every public API change (library_changes)
    surface: SurfaceReport | None = None,    # reuse a SURFACE report
    remap: bool | None = None,               # map usage again against the baseline release (default: True unless surface given)
) -> BreakReport                             # .findings, .breaking, .fails(level), .to_dict() (kind "break")
```

Raises `samanta.analyzers.breaking.BreakError` when the analysis cannot run.
Details: [break.md](break.md).

### DEPENDENCY GRAPH

```python
samanta.build_graph(
    project_dir, *,
    surface: SurfaceReport | None = None,    # adds inferred edges for imported but undeclared distributions
    use_lock: bool = True,                   # read uv.lock / pylock.toml
    distributions=None,                      # replace the installed environment (an iterable of importlib.metadata distributions)
    environment: dict[str, str] | None = None,   # marker environment (default: the running interpreter)
) -> DependencyGraph
```

`DependencyGraph` has `nodes` (name → `Node`), `edges` (`Edge`),
`findings` and `notes`, plus these queries:
- `out_edges(name)`, `in_edges(name)`;
- `dependencies(name)`, `dependents(name)`;
- `paths(name)`, `constraints(name)`, `allowed(name, version)`;
- `shared()`, `cycles()`, `subgraph(name, depth)` and `stats()`;
- `to_dict()` (kind `graph`) and `DependencyGraph.from_dict(data)`.

Details: [graph.md](graph.md).

### COVERAGE

```python
samanta.analyze_coverage(
    project_dir, *,
    tapes=(),                                # Tape objects (ignored when surface is given: it already merged its tapes)
    surface: SurfaceReport | None = None,
    graph: DependencyGraph | None = None,    # adds relation: direct / transitive / undeclared
    breaks=(),                               # BreakReport objects or their to_dict() documents
    paths=(), exclude=(),
) -> CoverageReport                          # .dependencies[name].apis / .unresolved / .metrics(), .totals(), .findings, .to_dict()
```

Class constants (`STATIC_AND_DYNAMIC`, `STATIC_ONLY`, `DYNAMIC_ONLY`,
`UNRESOLVED`) are in `samanta.upgrade.coverage`. The metric definitions are
in [coverage.md](coverage.md).

### Agent state and queries

```python
samanta.inspect_project(
    project_dir=".", *,
    breaks=(),                               # "DIST", "DIST@TO", "DIST@FROM..TO" or BreakTarget
    break_all=False, floor=False,
    tapes=None,                              # None: every tape in tape_dir; [] for none
    offline=False, index_url=None, find_links=None, cache_dir=None, use_cache=True,
    exclude=(), use_lock=True,
    previous: dict | None = None,            # a previous state: unchanged BREAK runs are reused
) -> dict                                    # the agent-state document

from samanta.agent import save_state, load_state, staleness, query, AgentError
query.summary(state); query.findings(state, ...); query.show(state, id_prefix)
query.dependency(state, name); query.graph(state, name, depth=1); query.coverage(state, ...); query.export(state)
```

`inspect_project` also takes these keyword arguments for the upgrade
engines. RISK always runs; each of the others runs only when asked:

```python
    security=False, advisories=(),           # SECURITY (advisories: OSV exports to import first; implies security)
    advise=False,                            # ADVISOR: True for every direct dependency, or an iterable of names
    changes=False,                           # CHANGE-MAP for every BREAK target
    release_activity=False,                  # ECOSYSTEM release activity (reads release lists)
    regression=None,                         # (baseline Tape, candidate Tape): REGRESSION
    fixes=False,                             # plan fixes (saved under .samanta/fixes/, never applied)
    risk_policy=None, risk_overrides=None,   # RISK policy name/dict/file and per-rule point overrides
    python_version=None,                     # "X.Y" for Requires-Python checks (default: the running interpreter)
```

The 2.0 queries read those results:
- `query.risk(state, dep=None, evidence=False)`;
- `query.advice(state, dep=None)`;
- `query.security(state, dep=None, exposure=None)`;
- `query.fixes(state)`;
- `query.changes(state, dep, file=None, limit=..., cursor=None)`;
- `query.regression(state, dep=None)`;
- `query.ecosystem(state, dep=None)`;
- `query.predict(state, dep)`;
- `query.file(state, path)`.

Each query returns a JSON-ready dict and raises `AgentError`, which has
`code`, `message`, `hint` and `to_dict()`. JSON Schemas are in
`samanta.schemas` (`schema(kind)`, `validate(doc, schema)`). Details:
[agent.md](agent.md) and [schemas.md](schemas.md). The MCP server is
`samanta.agent.mcp.McpServer(project_dir, allow_inspect=False,
max_bytes=65536)` with `handle(message)` and `serve(stdin, stdout)`; see
[mcp.md](mcp.md).

### SECURITY

```python
samanta.analyze_security(
    project_dir, *,
    graph=None, surface=None, tapes=(),      # reuse earlier results; tapes give runtime-observed exposure
    packages: Sequence[str] | None = None,   # default: every installed distribution in the graph
    versions: dict[str, str] | None = None,  # check these versions instead of the installed ones (candidates)
    store: AdvisoryStore | None = None, cache_dir=None,
    offline=False, refresh=False,
    import_paths=(),                         # OSV exports (JSON file, directory or zip) imported first
    exclude=(),
) -> SecurityReport                          # .findings, .packages, .to_dict() (kind "security")
```

`samanta.analyzers.advisories` holds the OSV layer:
- `AdvisoryStore(directory=None)`, a context manager with
  `import_osv(path, expected_sha256=None) -> ImportResult`;
- `parse_osv`, `evaluate`, `group_aliases`, `cvss3_base_score`,
  `fetch_osv`, `read_osv_documents`;
- `AdvisoryError`.

Details: [security-intelligence.md](security-intelligence.md).

### CHANGE-MAP, REGRESSION, ECOSYSTEM, PREDICT

```python
samanta.analyze_changes(project_dir, distribution, *, from_version=None, to_version=None, history=None,
                        index_url="https://pypi.org", find_links=None, offline=False, cache_dir=None, use_cache=True,
                        all_apis=False, apis=(), surface=None, graph=None, break_findings=(), exclude=(),
                        python_version=None) -> ChangeMap                    # kind "change-map"
samanta.analyze_regression(project_dir, baseline: Tape, *, candidate: Tape | None = None,
                           replay: ReplayReport | None = None,              # exactly one of candidate / replay
                           breaks=(),                                       # BreakReport objects or "break" documents
                           surface=None, strict=False) -> RegressionReport  # kind "regression"
samanta.analyze_ecosystem(project_dir, *, graph=None, surface=None, history=None,
                          targets=(),                                       # "DIST==VERSION" or (dist, version)
                          activity=True, packages=None, python_version=None, now=None) -> EcosystemReport
samanta.predict_upgrade(distribution, *, from_version=None, to_version=None, breaking=None, coverage=None,
                        graph=None, history=None, window=0, apis=()) -> PredictReport   # findings have certainty "estimate"
```

`history` is a `samanta.analyzers.releases.ReleaseHistory`. Pass one to
share release data between calls. Details:
- [change-map.md](change-map.md);
- [regression.md](regression.md);
- [ecosystem-and-predict.md](ecosystem-and-predict.md).

### RISK and ADVISOR

```python
samanta.assess_risk(
    findings,                                # Finding objects or their dicts, from any engine
    *,
    assessed: Mapping[str, Iterable[str]],   # distribution -> dimensions that have evidence ("api", "behaviour", "security", "constraints", ...)
    policy=None,                             # "default", "strict", "security-first", a policy dict, or None
    overrides=None,                          # {"rule": points}: replaces the rule's points (its cap rises to match if lower)
    targets=None,                            # distribution -> {"from": .., "to": ..}: score the upgrade, not the current state
    previous=None,                           # an earlier risk document: adds .comparison
) -> RiskReport                              # .dependencies[name] (band, score, factors, ...), .findings, .to_dict() (kind "risk")

samanta.advise(project_dir, distributions=None, *, graph=None, surface=None, coverage=None, history=None,
               store=None, policy="newest-safe",       # or "least-change"
               evaluate_limit=3, python_version=None, include_prereleases=False,
               regressions=(), risk_policy=None, exclude=()) -> AdviceReport    # kind "advice"
```

`samanta.upgrade.risk` also exports:
- `load_policy(policy, overrides)`, which raises `PolicyError`;
- `compare_risk(previous, current)`;
- `band_of`, `POLICIES` and `DEFAULT_POLICY`.

Details: [risk.md](risk.md) and [advisor.md](advisor.md).

### AUTO-FIX and the upgrade pipeline

```python
samanta.plan_fixes(project_dir, *, break_reports=(), history=None,
                   upgrades: Mapping[str, str] | None = None,   # distribution -> target version (constraint fixes)
                   security=None,                               # a SecurityReport (security floor fixes)
                   findings=()) -> FixPlan                      # .fixes, .manual, .diff(), .to_dict() (kind "fix-plan")
samanta.apply_plan(plan, *, approved=False, fix_ids=None) -> dict   # raises FixError unless approved=True

from samanta.upgrade.fix import save_plan, load_plan, validate_plan, restore_backup, FixError
restore_backup(project_dir, plan_id, *, approved=False, force=False) -> dict

samanta.plan_upgrade(project_dir, distribution, *, to_version=None, from_version=None, history=None, store=None,
                     tapes=(), baseline=None, candidate=None, changes=False, history_window=0,
                     risk_policy=None, risk_overrides=None, advisor_policy="newest-safe", offline=False,
                     plan_fixes_too=True, exclude=(), python_version=None) -> UpgradePlan   # kind "upgrade"
```

`apply_plan` and `restore_backup` are the only 2.0 functions that write
project files. Both need `approved=True`, and both check file hashes before
writing. Details: [auto-fix.md](auto-fix.md) and [upgrade.md](upgrade.md).

### Evidence model

`samanta.evidence.Finding`, `Evidence` and `Location` are the shared
finding model of every 2.0 engine (and the agent's FLOOR adapter). A
`Finding` has an optional `data` dict with engine-specific facts (for
example a vulnerability's exposure, or a risk band). `data` is not part of
the finding id. See [evidence-model.md](evidence-model.md).

## Configuration

```python
from samanta.config import load_config
config = load_config(".")      # SamantaConfig; raises ConfigError on invalid settings
```

Keys: [configuration.md](configuration.md).
