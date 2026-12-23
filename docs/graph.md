# DEPENDENCY GRAPH

> New in the 2.0 development line (not in 1.0.0).

`samanta graph` builds the project's dependency graph, including both direct and
transitive dependencies. Every relationship records where it comes from.
Every installed version is read from metadata. Nothing is guessed, and no
code from any distribution is imported or executed.

```
samanta graph [--dependency DIST | --why DIST] [--depth N] [--no-lock] [--no-imports]
              [--fail-on {high,medium,low,never}] [--output FILE] [--format {text,json}]
```

```python
import samanta
graph = samanta.build_graph("path/to/project")            # samanta.analyzers.graph.DependencyGraph
graph.paths("urllib3")        # [["<project>", "requests", "urllib3"], ...]  ("why is it here?")
graph.dependents("idna")      # who requires it, transitively ("<project>" included)
graph.allowed("urllib3", "3.0")   # (False, [edges whose specifier excludes 3.0])
```

## What is in the graph

The graph is the project's own graph. It contains the distributions you can
reach from the project's declarations, plus any imported but undeclared
distributions. It is not a picture of the whole environment.

**Nodes** are distributions, identified by their canonical (PEP 503) name.
Each node records:

| field | meaning |
| --- | --- |
| `installed` | the version installed in the environment SAMANTA runs in, or `null` |
| `locked` | the version(s) the lock file pins |
| `direct` | `true` when the project itself declares the distribution |
| `groups` | the declaration groups of a direct dependency: `runtime`, `extra:NAME`, `group:NAME` (PEP 735) or `requirements:FILE` |
| `extras` | the extras requested from it by active requirements |
| `problems` | metadata problems: an invalid installed version, an invalid `Requires-Dist` line |

**Edges** are requirements. Each edge has exactly one `relation`, its
provenance:

| relation | source | what it proves |
| --- | --- | --- |
| `declared` | `pyproject.toml` (`[project.dependencies]`, `[project.optional-dependencies]`, `[dependency-groups]`) and `requirements*.txt` | the project asks for it |
| `installed` | the `Requires-Dist` metadata of an installed distribution | that installed version requires it |
| `resolved` | `uv.lock` (`pylock.toml` contributes resolved versions, and relationships only when it lists them) | the lock resolved it this way |
| `inferred` | SAMANTA: the source imports a distribution the project does not declare (from SURFACE) | the code uses it; **nothing declares it** |

An edge also carries its `specifier`, `marker`, the `extras` it requests,
and the parent's `extra` that brings it in (for example `beta[fast]` requires
`turbo`). It also records `group`, `source` (the file and section, or
`"requests 2.32.3 Requires-Dist"`), `active` and `satisfied`:
- `active` says whether the marker is true for the running interpreter.
  `null` means the marker could not be evaluated.
- `satisfied` says whether the installed child satisfies the specifier.

When two sources support the same relationship, both edges are kept. For
example, a dependency that is declared and also locked has a `declared` edge
and a `resolved` edge.

**Inferred is never shown as declared.** An inferred edge does not make its
child `direct`. The text tree labels it `[INFERRED: imported, not declared]`,
and `--why` prints such a hop as `project -(inferred)-> name`. In JSON and in
`samanta agent dependency` it has `"relation": "inferred"`.

## How it is built

1. **The project's declarations.** Markers are evaluated with
   `packaging.markers` against the running interpreter. Extras are requested
   from the child exactly as written.
2. **Imports the project does not declare.** These come from SURFACE, and are
   skipped with `--no-imports`.
3. **Installed metadata, to a fixed point.** Each reachable distribution's
   `Requires-Dist` lines are parsed. A requirement whose marker is false for
   this interpreter, or that belongs to an extra nobody requested, is skipped
   and counted in `skipped_inactive_requirements`. Requesting a new extra
   re-expands the distribution.
   - Installed distributions are looked up by name, one search of the import
     path per reachable distribution. Metadata of distributions the project
     does not reach is never read.
   - When a distribution is installed more than once on the path, the first
     copy wins, as it does for imports.
4. **A lock file**, unless `--no-lock` is given: `uv.lock` first, then
   `pylock.toml`. Locked edges are followed from the project and from every
   node already in the graph, to a fixed point, so the lock can reach
   distributions that are not installed here.
   - Lock files larger than 50 MB are not read.
   - Malformed lock files are reported in `notes`. They never stop the graph.
5. **Constraint checks.** Every active edge whose child is installed is
   checked: `satisfied` is set from the specifier.

`poetry.lock`, `Pipfile.lock` and `pip-compile` hash files are not read.
Pinned `requirements*.txt` lines are read as declarations.

## Problems (findings)

Graph problems use the shared evidence model ([evidence-model.md](evidence-model.md)).
Most are `confirmed`, because they are facts about the files and the
environment. The two that report something SAMANTA could not read or
evaluate are `unknown`.

| code | certainty | severity | when |
| --- | --- | --- | --- |
| `dependency-missing` | confirmed | high (runtime) / medium (extra, group) | a required distribution is not installed |
| `constraint-violated` | confirmed | high | the installed version does not satisfy an active requirement |
| `dependency-undeclared` | confirmed | medium | the source imports a distribution the project does not declare; the locations are the first use per file |
| `duplicate-installation` | confirmed | medium | the distribution is installed more than once on the path |
| `lock-drift` | confirmed | low | the installed version is not the locked one |
| `dependency-cycle` | confirmed | info | the requirements form a cycle |
| `metadata-invalid` | unknown | low | invalid installed version or `Requires-Dist` line |
| `marker-unevaluable` | unknown | low | a marker could not be evaluated |

`--fail-on` (default `high`) makes the command exit 1 when a confirmed
problem at that severity or higher exists. `never` always exits 0.

## Output

Text output shows:
- a tree (`--depth`, default 3), with a repeated subtree shown once and then
  `(see above)`;
- with `--dependency DIST`: that node, who requires it, what it requires,
  and its transitive dependents;
- with `--why DIST`: every chain of requirements from the project to it,
  shortest first, up to 20.

`--format json` gives one document of kind `graph` (schema:
`samanta agent schema graph`). It contains `project`, `sources`,
`environment`, `stats`, `nodes`, `edges`, `shared` (distributions with more
than one parent) and `cycles`, plus the problem findings and `notes`.
Output is deterministic: nodes and edges are sorted.

## Upgrade impact

`graph.allowed(name, version)` answers whether every active requirement in
the graph would accept `version` of `name`. If not, it lists the edges that
exclude it. `graph.dependents(name)` lists everything that transitively
depends on `name`. Together they show the blast radius of an upgrade before
BREAK analyses the API changes.

## Limitations

- Installed versions describe the environment SAMANTA runs in. Run SAMANTA
  inside the project's environment.
- Markers are evaluated for the running interpreter only. Requirements for
  other platforms are counted as inactive; they are not reported as
  missing.
- Distributions are found by searching the import path for their
  `.dist-info` or `.egg-info` directory by name. A distribution whose
  metadata directory is named differently from its metadata `Name` is not
  found that way.
- `poetry.lock` and `Pipfile.lock` are not read. `pylock.toml` without
  dependency lists contributes versions only.
- An undeclared import is reported only when SURFACE can map it to an
  installed distribution. Imports of distributions that are not installed
  appear in SURFACE's `unmapped_imports`.

Performance: [benchmarks.md](benchmarks.md#performance).
