# ADVISOR: which version should this project upgrade to?

> Status: new in the 2.0 development line (not in 1.0.0). Command, Python
> API, policies and JSON fields may still change before 2.0.0 is released.

`samanta advise` lists the releases newer than the installed one, rejects
those that cannot work here (with the reason for each), analyses a few of
the rest with BREAK, ECOSYSTEM and RISK, and recommends one. Every
recommendation carries a *verification level*: the strongest evidence it
has. A level is not a statement that the upgrade is safe. ADVISOR never
installs or upgrades anything, and never claims that an upgrade was tested.

The example uses the synthetic project from `tests/upgrade_fixture.py`:
`toolkit` 1.1 is installed, the project declares `toolkit>=1.0,<2`.
Release 2.0 removes `toolkit.old_name` (which the project calls), changes a
default the project relies on and requires `helperlib>=2`. Release 3.0 has
`Requires-Python: >=3.99`.

```console
$ samanta advise toolkit --find-links ../wheels --offline --cache-dir ../cache
SAMANTA advise (policy newest-safe, Python 3.13.9)
a verification level states which evidence exists, not that an upgrade is safe; SAMANTA never sets 'tested'

toolkit 1.1 -> 2.0  level resolvable, risk MEDIUM (43)
    installed 1.1 is affected by: PYSEC-2099-1
    because: 2.0: verification level resolvable; risk MEDIUM (score 43)
    because: policy newest-safe: lowest risk band, then strongest verification, then newest version
    because: BREAK 1.1 -> 2.0: 1 confirmed, 1 possible breaking finding(s) over 3 used API(s)
    action needed: fix the 2 breaking finding(s) BREAK reports (finding ids: 2440724b68359f92, e642723cec38e6a9)
    action needed: change the project's requirement toolkit<2,>=1.0 to allow 2.0 (samanta fix can propose it)
    action needed: 2.0 requires helperlib>=2: upgrade that dependency too
    unresolved: no recording of this version: behaviour is not verified (record, upgrade in a test environment, then samanta regression)
    unresolved: SAMANTA does not run the project's tests: 'tested' is never claimed
    rejected 3.0: requires Python >=3.99 (this is 3.13.9; from the release's metadata)
```

The same release series, in a project that uses only `toolkit.stable` and
`Client.get` and has another installed package requiring `toolkit!=3.0`:

```console
$ samanta advise toolkit --find-links ../wheels --offline --cache-dir ../cache
SAMANTA advise (policy newest-safe, Python 3.13.9)
a verification level states which evidence exists, not that an upgrade is safe; SAMANTA never sets 'tested'

toolkit 1.1 -> 2.0  level api-compatible, risk LOW (10)
    installed 1.1 is affected by: PYSEC-2099-1
    because: 2.0: verification level api-compatible; risk LOW (score 10)
    because: policy newest-safe: lowest risk band, then strongest verification, then newest version
    because: BREAK 1.1 -> 2.0: 0 confirmed, 0 possible breaking finding(s) over 3 used API(s)
    action needed: 2.0 requires helperlib>=2: upgrade that dependency too
    unresolved: no recording of this version: behaviour is not verified (record, upgrade in a test environment, then samanta regression)
    unresolved: SAMANTA does not run the project's tests: 'tested' is never claimed
    rejected 3.0: blocked: pluginx requires toolkit!=3.0
```

## Usage

```console
samanta advise                            # every installed direct dependency the code uses
samanta advise DIST [DIST ...]            # only these
samanta advise DIST --policy least-change # the nearest acceptable release
samanta advise DIST --evaluate 5          # analyse up to 5 candidates (1-20, default 3)
samanta advise DIST --pre                 # also consider pre-releases
samanta advise DIST --python 3.9          # check Requires-Python against 3.9, not this interpreter
samanta advise DIST --risk-policy strict  # RISK policy for the candidates (see risk.md)
samanta advise DIST --no-security         # do not use advisories
samanta advise --format json --output advice.json
```

Other options are those of `samanta risk`: release data (`--offline`,
`--refresh`, `--index-url`, `--find-links`, `--cache-dir`, `--no-cache`),
advisories (`--import-advisories PATH`, `--advisories-sha256 HEX`),
`--exclude GLOB`, `--output`/`-o FILE`, `--verbose`/`-v` (list every
alternative and every rejected candidate with its reason; by default the
first 3 and 5) and `--format {text,json}`. `--evaluate N` analyses (BREAK,
RISK) up to N candidates per dependency, replacing rejected ones up to 2N
analyses; `least-change` analyses one. `--risk-policy` defaults to the
configuration key `risk_policy`.

Under each dependency, the text output states the baseline's security:
`installed X is affected by: IDs`, or `security: not checked (no advisory
data for it)`. Each `no-safe-candidate` finding is printed at the end as a
line starting with `!`.

**Exit codes:** `0` when advice was produced, including "no
recommendation"; `2` when ADVISOR cannot run (`--evaluate` outside 1–20,
an invalid risk policy, both `--find-links` and `--index-url`, a failed
advisory import).

## What it reads

* **Installed versions and requirements:** the dependency graph (GRAPH)
  and the project's declared constraints.
* **The project's usage:** SURFACE, for BREAK.
* **Release lists and archives:** the index or `--find-links` directory,
  through the cache. Yanked releases and releases without a usable file
  are skipped.
* **Advisories:** `samanta advise` first refreshes the advisories of the
  advised distributions from OSV into the local advisory store (with
  `--refresh`, even when the cached ones are recent). With `--offline` it
  uses only the store as it is (filled by `--import-advisories` or earlier
  runs); `--no-security` skips advisories. ADVISOR then filters with the
  store. Without data for a package, its security is "not checked". The
  Python API `advise()` reads the given store only; it does not fetch.
* **Recordings:** only through the Python API or `samanta agent inspect
  --advise --regression BASELINE CANDIDATE` (see `replayed` below).

## How it decides

**1. Candidates.** Every release newer than the baseline, not yanked,
with a downloadable file; stable releases only unless `--pre`. The
baseline is the installed version, or the `from_versions` entry in the
Python API (`samanta risk DIST --from` and `samanta upgrade --from` pass it
when they ask ADVISOR for a target). A dependency with no baseline gets the
reason "not installed: nothing to upgrade from (give the baseline
version)". When there is no newer release, the reason says so.

**2. Filters.** Each candidate is checked before any analysis; every
failure is recorded as a rejection reason:
* **Python:** the release list's `Requires-Python` must contain the
  interpreter (or `--python`): `requires Python >=3.8 (this is 3.7)`. An
  index provides this field; a `--find-links` directory does not, so there
  the check happens when the candidate is evaluated, from the archive's
  metadata (`...; from the release's metadata`).
* **Constraints:** another installed package's requirement must allow it:
  `blocked: pluginx requires toolkit!=3.0`. The project's own constraint
  does not reject a candidate; it becomes a migration action ("change the
  project's requirement ...").
* **Security:** a release affected by a known advisory is rejected:
  `affected by PYSEC-...`.

**3. Evaluation.** A few eligible candidates are analysed:
* BREAK from the installed version to the candidate;
* ECOSYSTEM: the candidate's own requirements against the installed
  environment (`requirement-unsatisfied`) and its `Requires-Python`
  (`python-incompatible`, which rejects the candidate);
* RISK over those findings, with the dimensions `constraints`, plus `api`
  when BREAK ran, `security` with advisory data, and `behaviour` when a
  recording covers the version.

Which candidates are evaluated depends on the policy:
* `newest-safe`: the newest release, the newest of the installed major
  version and the newest of the installed minor version, up to `--evaluate`;
* `least-change`: one candidate. When the installed version has a known
  vulnerability, the smallest eligible release; otherwise the newest patch
  of the installed minor version, else the smallest eligible release.

When an evaluation rejects a candidate, the next one takes its place; at
most 2 × `--evaluate` evaluations run per dependency. Eligible releases not
evaluated are listed under `not evaluated`.

**4. Choice.**
* `newest-safe`: the lowest RISK band (`LOW`, `MEDIUM`, `HIGH`, then
  `UNASSESSED`), then the strongest verification level, then the newest
  version. The other evaluated candidates are `alternatives`.
* `least-change`: the smallest evaluated version.

**Verification levels** (`levels` in the JSON):

| level | meaning |
| --- | --- |
| `resolvable` | passed the Python, constraint and security checks. Says nothing about API or behaviour |
| `api-compatible` | also: BREAK found no confirmed and no possible breaking finding in the project's *resolved* usage. Unresolved references and undecidable APIs are listed under `unresolved` |
| `replayed` | also: a REGRESSION report recorded with this version shows no unexplained high or medium behaviour change for the dependency. Only as good as the recordings' coverage |
| `tested` | never assigned. Running the project's tests against a candidate is the user's step |

**What a recommendation states.** `reasons` (level, risk, policy, BREAK
counts), `migration_actions` (breaking findings to fix, the project
constraint to change, other dependencies to upgrade) and `unresolved`:
what was not checked. `unresolved` always ends with "SAMANTA does not run
the project's tests: 'tested' is never claimed".

**Findings** (engine `advisor`):

| code | certainty | severity | when |
| --- | --- | --- | --- |
| `upgrade-recommended` | confirmed | info | a version is recommended; the message ends "not verified as safe: see unresolved", and the limitations are the `unresolved` list |
| `no-safe-candidate` | confirmed | medium | the installed version has a known vulnerability and no newer release can be recommended (all rejected, or none evaluated) |

For example, with `--python 3.7` every toolkit candidate is rejected:

```console
$ samanta advise toolkit --find-links ../wheels --offline --cache-dir ../cache --python 3.7
SAMANTA advise (policy newest-safe, Python 3.7)
a verification level states which evidence exists, not that an upgrade is safe; SAMANTA never sets 'tested'

toolkit 1.1: no recommendation
    installed 1.1 is affected by: PYSEC-2099-1
    because: no candidate passed the Python, constraint and security checks
    rejected 2.0: requires Python >=3.8 (this is 3.7; from the release's metadata)
    rejected 3.0: requires Python >=3.99 (this is 3.7; from the release's metadata)

! toolkit 1.1 is affected by PYSEC-2099-1 and no newer release passes the checks
```

## JSON document

`kind: "advice"`, `schema_version: 1`, `samanta_version`, `project`
(`dir`), `policy`, `python`, `levels`, `advice`, `findings`, `notes`,
`disclaimer`. Each `advice` entry has `distribution`, `installed`,
`policy`, `recommended`, `reasons`, `migration_actions`, `unresolved`,
`installed_vulnerabilities` (`null` without advisory data), `alternatives`,
`rejected` (`version`, `reasons`) and `not_evaluated`. A candidate has
`version`, `level` and `vulnerabilities`, and when set `requires_python`,
`declared_excludes`, `blocked_by`, `evaluated`, `breaking` (`confirmed`,
`possible`, `unknown`, `unresolved_references`, `apis_checked`),
`break_findings`, `unsatisfied`, `replayed`, `risk` (`band`, `score`,
`certainty`, `explanation`) and `notes`. The schema: `samanta agent schema
advice`.

## Python API

```python
import samanta
from samanta.analyzers.releases import LocalDirectory, ApiCache, ReleaseHistory

history = ReleaseHistory(LocalDirectory("../wheels"), ApiCache("../cache"))
report = samanta.advise(".", ["toolkit"], history=history)
entry = report.advice["toolkit"]
entry.recommended.version, entry.recommended.level, entry.unresolved
report.to_dict()                           # kind "advice"
```

Signature: `advise(project_dir, distributions=None, *, graph=None,
surface=None, coverage=None, history=None, store=None,
policy="newest-safe", evaluate_limit=3, python_version=None,
include_prereleases=False, regressions=(), risk_policy=None, exclude=(),
from_versions=None)`.
`history` is required (`ValueError` otherwise, and for an unknown policy).
`store` is an `AdvisoryStore`; `regressions` are REGRESSION reports, the
only way to reach `replayed`; `coverage` adds the number of used APIs never
observed in recordings to `unresolved`; `from_versions` (`{dist: version}`)
sets the baseline instead of the installed version.

## Limitations

* **No level means "safe".** `api-compatible` covers only the usage SURFACE
  resolved; `replayed` covers only what was recorded.
* **Only a few candidates are analysed.** Others are listed as not
  evaluated; `least-change` evaluates one.
* **Requires-Python from `--find-links`** is known only after evaluation,
  so a candidate can be listed as eligible but not evaluated even though
  this interpreter cannot install it.
* **Security** comes from known advisories only (OSV, refreshed unless
  `--offline`); without data for a package the candidates' security is not
  checked, and the output says so.
* **Its RISK score** uses only BREAK, requirement and Python findings, so
  it can differ from `samanta risk DIST --to VERSION`, which also scores
  ECOSYSTEM constraint findings, COVERAGE and the target's advisories. This
is by design.
* **Resolution** is checked against the installed environment only, one
  dependency at a time; ADVISOR does not run a resolver.
