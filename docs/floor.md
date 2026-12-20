# FLOOR: are the declared minimum versions right?

`samanta floor` checks every declared dependency's lower bound against the
APIs your code uses. It answers questions like these:

* With `requests>=2.0`, does 2.0 have everything the code calls?
* Does the code pass `sep=` to `read_table`, which only exists since 1.3?
* Could the floor go lower?

Every verdict comes with evidence: the API, its file:line, and what each
inspected release says about it.

```console
$ samanta floor --find-links ../wheels
SAMANTA floor: proj (/work/proj)
Releases from: /work/wheels
Release files read: 5

dependency  declared  declared floor  inferred floor  status   coverage
----------  --------  --------------  --------------  -------  --------
datakit     >=1.0     1.0             1.3             TOO_LOW  100.0%

datakit: TOO_LOW - 2 used API(s) are missing or incompatible in 1.0 (datakit.frame.Frame.groupby: 'groupby' is not defined on datakit.frame.Frame or its indexed base classes; datakit.read_table: the call at app.py:3 does not fit: no parameter named 'sep'); inferred floor 1.3
  datakit.frame.Frame.groupby (used at app.py:4)
  datakit.read_table (used at app.py:3)
    introduced in 1.3: signature in 1.2 (the call at app.py:3 does not fit: no parameter named 'sep'); present in 1.3
    keywords used: sep

Summary: 1 TOO_LOW
```

(Real output on the synthetic `datakit` history used by `tests/test_floor.py`,
with `datakit` 1.4 installed; paths shortened. Without `--find-links` the
releases come from PyPI.)

## Usage

```console
samanta floor                          # every declared dependency the project imports
samanta floor -d pandas                # only this dependency (repeatable)
samanta floor --explain pandas         # full evidence: every API, its introduction version, every inspected release
samanta floor --strict                 # exit 1 unless every checked dependency is VERIFIED
samanta floor --format json            # machine-readable report on stdout
samanta floor --output floor.json      # also write it to a file
samanta floor --offline                # cached data only; never contacts the index
samanta floor --refresh                # re-fetch release lists even if cached ones are recent
samanta floor --index-url https://mirror.example/pypi   # another PyPI-compatible index (HTTPS)
samanta floor --find-links ./wheels    # read releases from a local directory of wheels/sdists
samanta floor --cache-dir DIR | --no-cache
samanta floor --no-removals            # skip the check against newer releases
samanta floor --exclude "tests/*" --tape run1   # as for surface
```

Exit codes: **1** if any dependency is `TOO_LOW`, or, with `--strict`, if
any checked dependency is not `VERIFIED`. **2** for usage errors. **0**
otherwise.

`samanta floor` never rewrites `pyproject.toml`. It reports; you decide.

## Statuses

| Status | Meaning |
| --- | --- |
| `VERIFIED` | Every use of the dependency was analysed, and the declared floor is exactly the earliest release that provides all of them. |
| `TOO_LOW` | At the declared floor, at least one used API is missing or a call does not fit its signature. The report names each one with the reason. This status wins even when other uses could not be analysed: one proven gap is enough. |
| `OVER_TIGHT` | Every use was analysed, and an older release than the declared floor already provides them all. **Only API availability is considered:** a higher floor may still be right for bug fixes, security fixes or behaviour changes. |
| `PARTIALLY_ANALYZABLE` | The declared floor provides every API that could be analysed, but some uses could not be: unresolved references, names created at run time, compiled modules without stubs, or a release that could not be read. The floor is not contradicted, but not confirmed either. |
| `UNKNOWN` | Nothing could be established. Causes include no release information (offline without cache, a missing index entry), no use resolved to a named API, or an unparsable constraint. The `summary` says which. |

**Declared floor** is the lowest listed release that the declared constraint
admits: `>=1.2` gives 1.2, `>1.2` gives the next release, `~=1.4` gives 1.4,
`==2.*` gives the first 2.x. Without a lower bound (`requests`, `requests<3`),
the oldest listed release is the declared floor, and the report says so.
Yanked releases and pre-releases are never floors, unless the constraint
itself names a pre-release. When a dependency is declared in several places
(runtime and a dependency group), the runtime declaration is checked and the
others are listed in the notes.

**Inferred floor** is the earliest release providing every analysed API with
compatible signatures. It is marked `?` (`inferred_floor_exact: false`) when
the release just below it could not be ruled out with certainty, for example
because a class was not found under the same name there.

## How it works

1. **SURFACE** ([surface.md](surface.md)) lists the APIs the project names,
   each with the shape of every call: positional count and keyword names.
2. Each API that resolves in the installed version becomes a
   **requirement**: the name must exist, and every call shape must bind to
   its signature (any `@overload` may match). An API that does not resolve
   in the installed version is reported as not analysable.
3. **Releases** are listed from the index's JSON API
   (`{index}/pypi/{name}/json`) or from `--find-links`.
4. For a release, one file is chosen: a pure-Python wheel, else any wheel,
   else an sdist. Its `.py`/`.pyi` sources are read **in memory, without
   extracting or executing anything** (no `setup.py`, no import), and parsed
   into a static API snapshot. That is the same index SURFACE uses for the
   installed version.
5. The **reference** release is the newest listed release not above the
   installed version. Requirements must hold there.
6. A **binary search** over the releases up to the reference finds the
   earliest release where every requirement holds. The search assumes an
   API, once added, stays until the installed version.
7. The release just **below** the inferred floor, and the **declared**
   floor, are always checked directly. The verdict rests on what those
   releases contain, not on the assumption.
8. **Removals:** the newest release is checked too. If it breaks a used
   API, a binary search finds the first release that does, and the report
   suggests an upper bound. This never changes the status.

`--explain DIST` additionally searches for each API's own introduction
version and prints every inspected release's observation, grouped into
runs:

```
  datakit.read_table (used at app.py:3)
    introduced in 1.3: signature in 1.2 (...no parameter named 'sep'); present in 1.3
    keywords used: sep
    1.0 - 1.2 (3 inspected): signature (the call at app.py:3 does not fit: no parameter named 'sep')
    1.3 - 1.5 (3 inspected): present
```

The binary search inspects about log2(number of releases) releases, plus a
few direct checks. With `--explain`, each API gets its own search, which
inspects more releases. Measured on SAMANTA itself against the real PyPI
(Windows 11, Python 3.13): `packaging` lists 55 releases. With `--explain
packaging`, a cold-cache run downloaded 26 wheels in about 28 seconds. The
default run (no `--explain`) inspects 8 releases. Once cached, it takes
about 1.5 seconds with `--offline`. The result was `OVER_TIGHT`: every
`packaging` API SAMANTA uses exists since 20.9, which added
`parse_wheel_filename` and `parse_sdist_filename`. That is the API view
only. In packaging 22.0, `parse()` started raising `InvalidVersion` instead
of returning a `LegacyVersion`, and SAMANTA relies on that behaviour. This is
exactly the kind of reason the `OVER_TIGHT` caveat is about.

## Evidence in the JSON report

`samanta floor --format json` returns `"kind": "floor"` with, per dependency:

* `status`, `summary`;
* `declared` (specifier and group), `declared_floor`, `declared_floor_note`;
* `inferred_floor`, `inferred_floor_exact`;
* `installed_version`, `reference_version`;
* `coverage`: analysable APIs / (APIs + unresolved references);
* `api_count`, `analyzable_api_count`, `unresolved_references`, `unresolved_examples`;
* `binding_apis`: the APIs that are not present just below the inferred floor;
* `failing_at_declared_floor`;
* `removals`: `{api, removed_in, state, detail}`;
* `versions_inspected`, `unusable_versions` (version → why it could not be read);
* `apis`: per API its `name`, `kind`, `canonical`, `analyzable` (with `reason`
  if not), `locations`, `keywords_used`, `observations`
  (`version → {state: present|missing|signature|unknown, detail}`), and
  `introduced` / `introduced_evidence` when known;
* `notes`.

The top level also has `release_source`, `offline`, `cache`, `counts` (per
status), `not_analysed` (declared but unused, or imported but undeclared,
with the reason) and `downloads`.

## Caching and offline use

Release listings and parsed API snapshots, not the archives, are stored in a
SQLite database (`api-cache.sqlite3`):

| Platform | Default location |
| --- | --- |
| Windows | `%LOCALAPPDATA%\samanta\Cache` |
| macOS | `~/Library/Caches/samanta` |
| Linux and others | `$XDG_CACHE_HOME/samanta` or `~/.cache/samanta` |

`SAMANTA_CACHE_DIR`, `cache_dir` in the configuration, or `--cache-dir`
override it. Release listings are re-fetched after 24 hours, or with
`--refresh`. Snapshots of a version are kept, because published releases do
not change. `--offline` uses only what is cached, at any age. A release that
is not cached is then reported as unreadable, so the verdict degrades to
`PARTIALLY_ANALYZABLE` or `UNKNOWN` and is never guessed. Cache entries that
do not load are ignored and reported in the notes.

## Safety of downloads and archives

* The index URL and every file URL must be **HTTPS**. Redirects to non-HTTPS
  URLs are refused.
* Every downloaded file must match the **SHA-256** digest the index
  publishes. Files without a digest are refused.
* Size limits: 200 MB per file and 50 MB per listing. Archives are capped at
  100,000 members, 5 MB per source file and 500 MB of sources (1 GB of all
  data for tar archives). Zip members with a compression ratio above 200 are
  refused.
* Members with absolute paths or `..` are ignored. Symbolic links, hard
  links and devices in sdists are never followed. Nothing is written to disk
  except the cache.
* No code from the archive runs. `setup.py`, build backends and imports are
  never executed. Parsing uses `ast.parse` only.
* The request's `User-Agent` is `samanta/<version>`. Only the distribution
  names are sent to the index.

## Limitations

* **API availability is not behaviour.** A function that exists but behaves
  differently in an old release is not detected here. Replay a tape against
  the candidate floor for that (`samanta record` / `replay` in an
  environment with the floor version installed).
* **The search assumes monotonic history.** The declared floor and the
  release below the inferred floor are checked directly, and other
  releases in between are inferred. An API removed and re-added between
  them can be missed. If the declared floor contradicts the search, the
  status is `PARTIALLY_ANALYZABLE` with a note.
* **Static extraction only.** Names created at run time, compiled modules
  without stubs, and decorators that rewrite signatures make an API
  `unknown`, never `missing`.
* **Receiver types come from the installed version.** A method requirement
  is stated on the class that the *installed* version's annotations name.
  If that class did not exist under that name in an old release, the
  observation there is `unknown`, not missing. A class the project names
  itself is a requirement of its own and is counted where it is missing.
* Instance attributes found through `self.x = ...` can be set dynamically.
  Their absence in an old release is reported as `unknown`.
* Python-version compatibility (`Requires-Python`) and platform wheels are
  not considered: the snapshot shows which names exist, not whether that
  release installs on your Python.
* Only lower bounds are verdicts. Upper bounds are only suggested through
  the removal check.
