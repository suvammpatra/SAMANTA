# SECURITY: which known vulnerabilities affect this project's dependencies, and how far is the project exposed?

> Status: new in the 2.0 development line (not in 1.0.0). Command, Python
> API and JSON fields may still change before 2.0.0 is released.

`samanta security` checks the installed version of every distribution in the
project's dependency graph against OSV advisories, merges advisories that
describe the same vulnerability, and states for each one how far the
project is **exposed**: whether it imports the distribution, refers to a
function the advisory names, or was recorded calling it.

SAMANTA does not claim that a vulnerability is, or is not, exploitable.
Exposure only says what the evidence shows about the project's own use of
the affected code. The data comes from [OSV](https://osv.dev), which
aggregates the PyPA advisory database (`PYSEC-*`) and GitHub advisories
(`GHSA-*`). Its quality and coverage are OSV's: SAMANTA reports what the
advisories say, and nothing more.

```console
$ samanta security --import-advisories ../osv.json --offline --cache-dir ../cache
imported 1 advisory record(s) for 1 package(s) from ../osv.json
SAMANTA security: proj
Advisory store: ../cache/advisories.sqlite3 (offline)
Packages checked: 1; vulnerabilities: 1
Exposure: version-affected 0, imported 0, api-referenced 1, runtime-observed 0

CONFIRMED (1)
  high    vulnerable-dependency         packaging 26.4 is affected by PYSEC-2099-7 (CVE-2099-1234): version parsing can be made to use excessive CPU; exposure: api-referenced
          at app.py:3
          remediation: upgrade to >=99.0 (blocked by: <project> requires packaging<30,>=20.0)

Exposure is not exploitability: see --verbose for the limits.
```

The project declares `packaging>=20.0,<30` and calls
`packaging.version.parse` at `app.py:3`. The advisory (written for this
example) affects every version below 99.0 and names
`packaging.version.parse` as affected. The fix is 99.0, which the project's
own cap `<30` excludes, so the remediation is shown as blocked. The exit
code is 1. The `imported …` line is written to stderr.

## Usage

```console
samanta security                              # whole installed dependency graph; fetches from OSV when needed
samanta security -d requests -d urllib3       # only these distributions (--dependency, repeatable)
samanta security --offline                    # local advisory store only; never contacts OSV
samanta security --refresh                    # re-fetch even if the stored data is less than 24 h old
samanta security --import-advisories all.zip  # import an OSV export first (JSON file, directory or .zip; repeatable)
samanta security --import-advisories osv.json --advisories-sha256 HEX   # one file only; refused unless its SHA-256 matches
samanta security --tape smoke                 # use recorded calls as runtime evidence (repeatable)
samanta security --fail-on api-referenced     # exit 1 only at this exposure or a stronger one
samanta security --cache-dir DIR              # where the advisory store lives
samanta security --format json --output security.json
samanta security -v                           # evidence, limitations, per-package data source and age
```

Also `--exclude GLOB` (skip project paths, repeatable). `--fail-on` takes
`version-affected` (the default: any vulnerability), `imported`,
`api-referenced`, `runtime-observed` or `never`.

**Exit codes:**
* `0`: no vulnerability at or above the `--fail-on` exposure;
* `1`: at least one;
* `2`: the command could not run, for example an advisory file that does
  not match `--advisories-sha256`, `--advisories-sha256` with a directory
  or with more than one `--import-advisories`, or an import from which
  nothing could be stored.

A distribution without advisory data never fails the run. It is reported
as `unknown` (below).

Each `--import-advisories` prints one line on stderr: `imported N advisory
record(s) for M package(s) from PATH`, followed by `; K record(s) skipped:`
and the first reasons when records were skipped, for example:

```console
imported 1 advisory record(s) for 1 package(s) from ../osv-mixed.json; 1 record(s) skipped: ../osv-mixed.json: invalid advisory id 'bad id!'
```

`samanta fix --security` turns the remediations into constraint edits
([auto-fix.md](auto-fix.md)). `samanta upgrade` and `samanta advise` use
the same store to check candidate versions. `samanta advise` refreshes the
advised distributions' advisories from OSV first, unless `--offline` or
`--no-security`.

## How it works

1. **Dependencies:** SURFACE and GRAPH run on the project. By default every
   distribution in the graph with an installed version is checked. With
   `--dependency`, only those. A named distribution outside the project's
   graph is checked at its installed version, read from its metadata; one
   that is not installed has no version to check and is reported as having
   no data.
2. **Advisory data:** the local store is used when it covers the
   distribution and its data is less than 24 hours old. Otherwise, unless
   `--offline`, every advisory for the distribution (all versions) is
   fetched from `POST https://api.osv.dev/v1/query` and stored. A failed
   fetch falls back to the stored data, with a problem noted. Offline
   (with or without `--refresh`), stored data is used as is; its age is
   noted only when it is older than 24 hours.
3. **Versions:** each advisory's `affected` entries for the distribution
   are evaluated against the installed version (below).
4. **Aliases:** advisories that share an id or alias (`PYSEC-…`, `GHSA-…`,
   `CVE-…`) are merged into one vulnerability. The group is named by its
   `PYSEC-` id if it has one, else its `GHSA-` id. Withdrawn advisories never
   affect anything.
5. **Exposure** and **remediation** are added to each finding.

No package code is downloaded or executed. Only advisory metadata is read.

### Range evaluation

OSV `ECOSYSTEM` ranges are evaluated with PEP 440 ordering:
* the events `introduced`, `fixed`, `last_affected` and `limit` are sorted
  and applied in order (`introduced: "0"` means "from the first release");
* an explicit `versions` list is also checked. When the list and the ranges
  disagree about the installed version, the version counts as affected and
  the disagreement is a limitation of the finding;
* `GIT` and `SEMVER` ranges are not evaluated for PyPI. An entry with only
  such ranges is reported as not evaluated, never guessed;
* an unparsable version in a range skips that range, with a problem noted.

### Severity

* A `CVSS_V3` vector (v3.0 or v3.1) in the record: SAMANTA computes the base
  score itself. 7.0 and above is `high`, 4.0 and above `medium`, above 0
  `low`.
* Otherwise the database's own label (`database_specific.severity`):
  `CRITICAL` and `HIGH` → `high`, `MODERATE` / `MEDIUM` → `medium`, `LOW` →
  `low`.
* Otherwise `medium`, with the limitation "the advisory gives no severity;
  medium is used for ordering only".

`data.severity_basis` names the source, e.g. `PYSEC-2099-7: CVSS_V3 7.5`.

### Exposure

Each vulnerability gets the strongest level the evidence supports:

| exposure | meaning |
| --- | --- |
| `version-affected` | the installed version is in the affected range; the project's source does not import the distribution (for example a transitive dependency) |
| `imported` | the project's own source imports the distribution |
| `api-referenced` | the advisory names affected functions (`affected_functions` in `ecosystem_specific` or `database_specific`, or the `imports` / `symbols` layout) and SURFACE resolved a reference to one of them in the project |
| `runtime-observed` | a tape given with `--tape` records the project calling an affected function: that code path ran |

`data.reachability` adds the function-level view: `unknown` when the
advisory names no functions (most do not), `not referenced`, `referenced`
or `observed`. SECURITY never infers affected functions from the advisory
text. When functions are named but not found, the finding says that
unresolved references or calls through other libraries may still reach
them.

### Remediation

`data.remediation` is one of:
* `{"action": "upgrade", "to": ">=V"}`: V is the smallest fixed version
  above the installed one. When a constraint in the graph excludes V, the
  remediation also has `blocked_by`, e.g. `<project> requires
  packaging<30,>=20.0`, or a dependency's requirement;
* `{"action": "none-available", "reason": …}`: no fixed version above the
  installed one is published in the advisory;
* `{"action": "manual", "reason": …}`: the installed version is not a PEP
  440 version.

The text report shows the last two as `action: reason`, e.g.
`remediation: none-available: no fixed version above the installed one is
published in the advisory`.

### Candidate versions

The Python API can check versions other than the installed ones
(`versions={"requests": "2.32.3"}`). `samanta upgrade` does this for the
target release. A finding for a candidate version has the subject
`ADVISORY@VERSION` (so its own id) and `data.candidate: true`, so it is
never confused with the installed version's findings. The `candidate`
keyword decides which versions count as candidates: `None` (the default)
when the checked version differs from the installed one, `True` always,
`False` never.

## Findings

Both codes use the shared evidence model ([evidence-model.md](evidence-model.md)).

| code | certainty | severity | meaning |
| --- | --- | --- | --- |
| `vulnerable-dependency` | confirmed; possible when the merged records disagree (affected or not, different fixed versions) or a range could not be evaluated | from the advisory (above) | the checked version is in an advisory's affected range |
| `advisory-data-unavailable` | unknown | low | one finding listing every distribution with no advisory data (offline and never fetched or imported, a fetch that failed, or no version to check); their status is unknown, not safe |

The evidence of a `vulnerable-dependency` finding: one `advisory` item per
affected record (id, source, `modified`, fixed versions), a `graph` item
(direct, transitive with its path, or undeclared) and, when functions
matched, a `static-usage` or `tape` item. Its `data` holds `advisory`,
`aliases`, `installed`, `fixed_versions`, `exposure`, `reachability`,
`relation`, `affected_functions`, `matched_functions`, `observed_calls`,
`severity_basis`, `published`, `modified`, `remediation` and up to five
`references`.

## JSON document

`kind: "security"`, `schema_version: 1`, `samanta_version`, and:
* `project` (`dir`, `name`), `store` (the SQLite file), `offline`;
* `summary`: `packages_checked`, `packages_without_data`,
  `vulnerabilities`, `by_exposure` (a count per level) and `severity`
  (counts of `vulnerable-dependency` findings);
* `packages`: per distribution, `distribution`, `version`, `source`
  (`api.osv.dev`, `import:FILE` or null), `fetched` (UTC), `age_hours`,
  `advisories` (records known, all versions), `vulnerable` and `problems`;
* `findings`, sorted as in the evidence model;
* `limitations` (the four listed under Limitations) and `notes`.

## Python API

```python
import samanta

report = samanta.analyze_security(".", offline=True, import_paths=["osv.json"])
for finding in report.findings:
    print(finding.code, finding.subject, finding.data.get("exposure"), finding.data.get("remediation"))
report.unchecked                  # distributions without advisory data
report.fails("api-referenced")    # True when a vulnerability at that exposure or stronger exists
report.to_dict()                  # the --format json document
```

Keyword arguments: `graph`, `surface`, `tapes`, `packages`, `versions`,
`store` (an `AdvisoryStore`, not closed by the call), `cache_dir`,
`offline`, `refresh`, `import_paths`, `exclude`, `candidate`. Import
failures through `import_paths` become notes; the CLI instead stops with
exit 2.

The OSV layer is `samanta.analyzers.advisories`: `AdvisoryStore(directory)`
(a context manager with `import_osv(path, expected_sha256=None)`,
`refresh(package)`, `for_package`, `fetched`), `parse_osv`, `evaluate`,
`group_aliases`, `cvss3_base_score`, `fetch_osv`, `read_osv_documents` and
`AdvisoryError`.

## Security notes

* **Network:** only `https://api.osv.dev/v1/query`, and only without
  `--offline`. Non-HTTPS URLs and redirects to non-HTTPS URLs are refused.
  Each response is capped at 50 MB, at most 50 pages per distribution, with
  a 60-second timeout. The request sends the distribution name, so OSV
  learns which distributions the project depends on. Use `--offline` with
  an imported export to avoid that.
* **Records are untrusted input.** Only the fields used are read and their
  types checked. Text is stripped of control characters and capped (summary
  300 characters, details 2,000, lists 500 items). Advisory ids must match
  a strict pattern. Reference URLs are displayed only, never fetched.
* **Imports** are read with limits: 2 MB per record, 1 GB per import file,
  2 GB uncompressed and 500,000 members in total. A zip is read in memory
  and never extracted; a member over 100 kB with a compression ratio above
  200 is refused. Symbolic links in an imported directory are skipped.
* **Integrity:** OSV records are not signed. Their integrity rests on HTTPS
  to api.osv.dev or on the file you import. `--advisories-sha256` checks a
  single file or zip before it is parsed. The CLI refuses it (exit 2) with
  a directory or with more than one `--import-advisories`.
* **The store** is `advisories.sqlite3` in the cache directory. A stored
  record is replaced only by one with the same or a newer `modified` time.
  An import marks every distribution it covers as fetched at that time, so
  for 24 hours it takes the place of an online fetch for them.

## Limitations

* **Not exploitability.** Exposure says whether the project imports,
  references or was recorded calling affected code. Whether an attacker can
  reach that code with harmful input is not analysed.
* **Function-level reachability is usually unknown.** Most advisories name
  affected version ranges, not functions. Without named functions the
  strongest exposure is `imported`.
* **Static references are SURFACE's.** Dynamic access, untyped receivers
  and calls made by other libraries on the project's behalf are not
  resolved. A missing match is not proof that the code is unreachable.
* **`runtime-observed`** means an affected function ran in a recording. It
  covers only the paths the recording exercised.
* **No data is unknown, not safe.** Advisory databases also lag disclosure.
* **Coverage is OSV's PyPI data.** Vendored copies and native libraries
  bundled inside wheels are not covered; `GIT` and `SEMVER` ranges are not
  evaluated.
* **Remediation is the advisory's fixed version.** Whether that version
  works for the project is a question for `samanta break` and
  `samanta upgrade`.
