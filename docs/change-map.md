# CHANGE-MAP: what changes between two releases, where, and in which release?

> Status: new in the 2.0 development line (not in 1.0.0). Command, Python
> API and JSON fields may still change before 2.0.0 is released.

`samanta changes` diffs one dependency between two releases and maps every
change to the project's files and lines that use the changed API. For each
change it also finds the release in between that introduced it. It answers
questions like these:

* Which of the APIs this project uses change between 1.0 and 2.0?
* Which files and lines would an upgrade touch?
* In which release did each change happen?
* Did the release's `Requires-Python` or `Requires-Dist` change?

The example below uses a local `toolkit` series (built like the one in
`tests/upgrade_fixture.py`): 1.1 deprecates `old_name`, 2.0 removes it,
changes the default `timeout` of `fetch` from 30 to 10, and adds
`Requires-Python: >=3.8` and `Requires-Dist: helperlib>=2`. The project
calls `toolkit.old_name` and `toolkit.fetch` in `app.py`, and
`toolkit.fetch(..., timeout=5)` and `toolkit.Client().get` in `report.py`.

```console
$ samanta changes toolkit --from 1.0 --to 2.0 --find-links ../wheels --offline --cache-dir ../cache
SAMANTA changes: toolkit 1.0 -> 2.0  (used)
Releases from: /work/wheels; snapshots read: 3
2 API change(s), 1 breaking, in 2 file(s); 2 metadata change(s)

    signature-changed  toolkit.fetch  (in 2.0, confirmed)  at app.py:4, report.py:5
  ! removed            toolkit.old_name  (in 2.0, stepwise)  at app.py:3
  * requires-python    python: - -> >=3.8  (in 2.0)
  * requirement-added  helperlib: - -> >=2  (in 2.0)

Affected files: app.py, report.py
  2.0: requirement-added:helperlib, requires-python:python, toolkit.fetch, toolkit.old_name

CONFIRMED (2)
  info    requires-python-changed       toolkit 2.0 requires Python >=3.8 (was any)
  info    requirement-added             toolkit: Requires-Dist helperlib added (- -> >=2)
```

* `!` marks a breaking change; `*` marks a metadata change.
* `toolkit.old_name` is `stepwise`: it reached its final form (removed) in
  2.0, but 1.1 already differed from 1.0 (it was deprecated there).
* `toolkit.Client.get` does not change, so it is not listed.
* The `fetch` change is not breaking: only a default changed. Whether a
  call relies on that default is BREAK's question (`default-changed`).

With `--all`, `toolkit.new_name` is listed as well, as `added` in 1.1,
under its own timeline line `1.1: toolkit.new_name`.

## Usage

```console
samanta changes DIST                        # installed version -> newest stable release
samanta changes DIST --from 1.0 --to 2.0    # any two releases; --to must be newer than --from
samanta changes DIST --all                  # every changed public API, used or not
samanta changes DIST --api pkg.func         # only these APIs, used or not (repeatable)
samanta changes DIST --file app.py          # only changes used in this project-relative file
samanta changes DIST --fail-on breaking     # exit 1 when a breaking change touches the project's usage
samanta changes DIST --format json --output changes.json
samanta changes DIST -v                     # change details and finding evidence
```

Release options, the same as `samanta break`: `--offline`, `--refresh`,
`--index-url URL`, `--find-links DIR` (not together with `--index-url`),
`--cache-dir DIR`, `--no-cache`. Also `--exclude GLOB` (repeatable) to skip
project files.

`--file PATH` keeps the changes, the `files` entry and the findings that
have a location in PATH. Metadata findings have no location, so they are
dropped. A note gives the count, for example `filtered to report.py: 1 of
2 change(s) shown; the summary counts, timeline and metadata are for the
whole upgrade`. In the text output, the count line and the timeline
therefore still describe the whole upgrade.

With `--find-links`, releases come from a local directory, which is never
treated as offline: the JSON then has `"offline": false` even when
`--offline` was given.

**Exit codes:**
* `0`: success. With the default `--fail-on never`, always 0 when the map
  could be built;
* `1`: with `--fail-on breaking`, at least one breaking change that has a
  project location (after `--file` filtering);
* `2`: the map could not be built: unknown version, `--to` not newer than
  `--from`, no release list, a dependency that is not installed and no
  `--from`, or `--offline` without cached data.

## How it works

1. **Range.** The two end releases are picked from the release list
   (default `--from`: the installed version; default `--to`: the newest
   stable release). The releases strictly between them are those that are
   not yanked and have a usable file. Pre-releases are included only when
   one of the ends is a pre-release.
2. **Usage.** The project's references are mapped with SURFACE against the
   `--from` release, as BREAK does, so receiver types and re-exports are
   those of the version being upgraded from.
3. **Which APIs.** By default, the used APIs. With `--all`, the public API
   of both end releases (same definition as `samanta break
   --all-changes`). With `--api`, exactly the names given.
4. **Diff.** Each API is compared between the two end releases. Unchanged
   APIs are dropped.
5. **Introducing release.** Each change is located by binary search over
   the releases in the range. An API's state is its existence, kind,
   signature and deprecation flag. The search reads at most `ceil(log2 n) + 1`
   snapshots per change, shared through the snapshot cache. The
   `determination` is:
   - `confirmed`: the release before still has the starting state and this
     release has the final one;
   - `stepwise`: the API reached its final state here, but the release
     before differs from both ends (it changed in more than one step);
   - `undetermined`: a release in the search could not be analysed. The
     change gets a `reason`.
6. **Metadata.** `Requires-Python` and `Requires-Dist` of the two ends
   are compared, and each change is located the same way. Requirements are
   keyed by name, extras and marker.
7. **Locations.** Each change lists the project's `file:line` references to
   that API. `files` maps each file to the changed APIs it uses.

Releases are parsed with `ast`. Nothing from them is imported or executed.

## Findings

Only metadata changes produce findings (API changes are in `changes`; BREAK
reports their effect on the project's calls). All are `confirmed`:

| code | severity | meaning |
| --- | --- | --- |
| `requires-python-changed` | high if the running interpreter is excluded, otherwise info | `Requires-Python` differs between the two ends |
| `requirement-added` | info | a `Requires-Dist` entry is new in the target |
| `requirement-removed` | info | a `Requires-Dist` entry is gone in the target |
| `requirement-changed` | info | the specifier of a `Requires-Dist` entry changed |

## JSON document

`kind: "change-map"`, `schema_version: 1`, and these fields:
* `samanta_version`, `project` (`dir`), `distribution`, `from`, `to`;
* `source`, `offline`;
* `scope`: `used` or `all`; with `--api`, `"; api NAME, ..."` is appended
  (for example `used; api toolkit.new_name`), and with `--file`,
  `"; file PATH"`;
* `releases`: the versions in the range, ends included (`["1.0", "1.1", "2.0"]`);
* `summary`: `changes`, `breaking`, `files`, `metadata_changes`,
  `undetermined`, `snapshots_read`;
* `changes`: per API, `api`, `kind`, `breaking`, `old`, `new`, `params`
  (each `code`, `param`, `detail`, `breaking`), `detail`, `introduced_in`,
  `determination`, `reason`, `locations`, `break_findings`. Empty fields
  are left out;
* `metadata`: `kind` (`requires-python`, `requirement-added`,
  `requirement-removed`, `requirement-changed`), `name` (`python` or the
  requirement key), `old`, `new`, `introduced_in`, `determination`;
* `files`: project file → changed APIs it uses;
* `timeline`: introducing release → APIs and `kind:name` metadata entries,
  in release order;
* `findings` (see [evidence-model.md](evidence-model.md)), `downloads`,
  `notes`.

For example, the `fetch` entry above:

```json
{"api": "toolkit.fetch", "kind": "signature-changed", "breaking": false,
 "old": "function (url, timeout=30)", "new": "function (url, timeout=10)",
 "params": [{"code": "default-changed", "param": "timeout",
             "detail": "default of 'timeout' changed from 30 to 10", "breaking": false}],
 "introduced_in": "2.0", "determination": "confirmed", "locations": ["app.py:4", "report.py:5"]}
```

## Python API

```python
import samanta

cmap = samanta.analyze_changes(".", "toolkit", from_version="1.0", to_version="2.0", find_links="../wheels")
for change in cmap.changes:
    print(change.api, change.kind, change.introduced_in, change.determination, change.locations)
cmap.files()      # {"app.py": ["toolkit.fetch", "toolkit.old_name"], "report.py": ["toolkit.fetch"]}
cmap.to_dict()    # the --format json document (kind "change-map")
```

```python
analyze_changes(project_dir, distribution, *, from_version=None, to_version=None,
                history=None, index_url=DEFAULT_INDEX_URL, find_links=None, offline=False,
                cache_dir=None, use_cache=True, all_apis=False, apis=(), surface=None,
                graph=None, break_findings=(), exclude=(), python_version=None) -> ChangeMap
```

* `history`: a `ReleaseHistory`; otherwise one is built from `find_links`
  or `index_url`, `offline`, `cache_dir` and `use_cache`.
* `break_findings`: BREAK findings (objects or dicts); their ids are
  listed in `break_findings` of the change with the same API. The command
  does not pass any, so this field appears only through the Python API.
* `graph`: used to find the installed version when SURFACE has none.
* `python_version`: the interpreter version to check `Requires-Python`
  against (default: the running one).
* Raises `samanta.analyzers.breaking.BreakError` when the releases cannot
  be read. `samanta.upgrade.change_map.locations_of(document, file)`
  filters a change-map document by file.

## Limitations

* **Static only**, like BREAK: names, kinds, signatures and static
  deprecations. Behaviour changes inside an unchanged signature are not
  visible (see [regression.md](regression.md)).
* **One transition assumed.** The binary search assumes an API changes
  once. If it changed and then changed back within the range, the reported
  release may not be the first change. `stepwise` is reported only when the
  release just before the located one differs from both ends.
* **Requirements must be static.** When a release's archive does not
  declare its requirements statically (for example an sdist with dynamic
  metadata), requirement changes are not mapped and a note says so.
* **`--api`** maps exactly the names given, even names the project does
  not use.
* **Usage** is SURFACE's: dynamic access is not mapped. Calls through
  `**kwargs` and subclass overrides are not followed (see
  [break.md](break.md#limitations)).
