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
samanta.__version__
```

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

## Configuration

```python
from samanta.config import load_config
config = load_config(".")      # SamantaConfig; raises ConfigError on invalid settings
```

Keys: [configuration.md](configuration.md).
