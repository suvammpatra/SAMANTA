# ECOSYSTEM and PREDICT: what surrounds an upgrade, and what can only be estimated?

> Status: new in the 2.0 development line (not in 1.0.0). Commands, Python
> API and JSON fields may still change before 2.0.0 is released.

`samanta ecosystem` reports facts about the project's dependencies as a
group: which packages several others depend on, how active each release
stream is, and what would stop a given target version. `samanta predict`
gives labelled estimates for one upgrade, built by fixed rules from what
the other engines found. The two are documented together because both
describe context rather than verified breakage.

Both examples use a small local setup:
* The project declares `toolkit>=1.0,<2`, `helperlib` and `appkit`.
* Installed: toolkit 1.1, helperlib 1.0, and appkit 1.0, which requires
  `toolkit<2` and `helperlib`.
* A wheel directory has toolkit 1.0, 1.1, 2.0 and 3.0, and helperlib 1.0
  and 2.0. toolkit 2.0 adds `Requires-Python: >=3.8` and
  `Requires-Dist: helperlib>=2`; 3.0 requires Python `>=3.99`. There are
  no appkit wheels.
* The interpreter is Python 3.13.9.

## ECOSYSTEM

```console
$ samanta ecosystem --find-links ../wheels --cache-dir ../cache --target toolkit==2.0 --target toolkit==3.0 --fail-on blocked
SAMANTA ecosystem: proj

Most depended-on packages (graph):
  helperlib                    1 transitive dependent(s), required by 1 direct dependency(ies) [direct]
  toolkit                      1 transitive dependent(s), required by 1 direct dependency(ies) [direct]
  appkit                       0 transitive dependent(s), required by 0 direct dependency(ies) [direct]

Release activity (from the release listings; dates as uploaded):
  helperlib                    installed 1.0, latest 2.0 (date unknown), 2 release(s), ? in the last 365 days, 1 behind
  toolkit                      installed 1.1, latest 3.0 (date unknown), 4 release(s), ? in the last 365 days, 2 behind

Target toolkit==2.0: requires Python >=3.8; blocked by appkit requires toolkit<2; declared excludes <2,>=1.0
Target toolkit==3.0: requires Python >=3.99; blocked by appkit requires toolkit<2; declared excludes <2,>=1.0

CONFIRMED (7)
  high    upgrade-blocked               appkit 1.0 requires toolkit<2, which excludes 2.0
  high    python-incompatible           toolkit 3.0 requires Python >=3.99; this interpreter is 3.13.9
  high    upgrade-blocked               appkit 1.0 requires toolkit<2, which excludes 3.0
  medium  declared-constraint-excludes  the project's own requirement toolkit<2,>=1.0 (runtime) excludes 2.0
  medium  declared-constraint-excludes  the project's own requirement toolkit<2,>=1.0 (runtime) excludes 3.0
  low     version-capped                toolkit's newest release 3.0 is excluded by the project's requirement toolkit<2,>=1.0
  low     version-capped                toolkit's newest release 3.0 is excluded by appkit's requirement toolkit<2

POSSIBLE (2)
  medium  requirement-unsatisfied       toolkit 2.0 requires helperlib>=2; installed: 1.0: upgrading may require changing helperlib too
  medium  requirement-unsatisfied       toolkit 3.0 requires helperlib>=2; installed: 1.0: upgrading may require changing helperlib too

Note: appkit: no releases in /work/wheels; its release activity is unknown
$ echo $?
1
```

appkit has no release data, so it gets a note and no activity row. No
number is invented for it. Upload dates are unknown here because a local
`--find-links` directory has none; an index listing provides them.

### Usage

```console
samanta ecosystem                                  # graph + release activity of the direct dependencies
samanta ecosystem --no-activity                    # no release activity: graph and targets only
samanta ecosystem -d requests -d urllib3           # activity only for these distributions (--dependency)
samanta ecosystem --target requests==2.32.3        # what blocks this version (repeatable)
samanta ecosystem --target DIST==V --fail-on blocked
samanta ecosystem --format json --output ecosystem.json
```

Also the release options (`--offline`, `--refresh`, `--index-url`,
`--find-links`, `--cache-dir`, `--no-cache`), `--output` and `-v` (evidence, finding limitations and the report's limitations).

`--no-activity` skips release activity: no release lists are read for
the dependencies. A `--target` still reads the target's release list and
archive from the release source, which can be an index on the network.
Use `--offline` (or `--find-links`) to stay off the network. Offline without
cached data, the target gets a note ("release list unavailable"), only its
graph constraints are checked, and its line reads `requires Python unknown
(release metadata not read)`.

In a target's line, `requires Python any (none declared)` means the
release metadata was read and declares no `Requires-Python`.

**Exit codes:** `0` on success (always, with the default `--fail-on
never`); `1` with `--fail-on blocked` when any finding is `upgrade-blocked`
or `python-incompatible`; `2` when a `--target` is not `DIST==VERSION` with
a valid version.

### How it works

* **Concentration** (from the dependency graph, offline): for every
  distribution, the number of parents, of transitive dependents (the
  project itself not counted) and of direct dependencies that require it.
  `shared` lists distributions with more than one parent;
  `common_transitive` lists indirect dependencies required by at least two
  direct dependencies.
* **Release activity** (from release listings, for the direct dependencies
  or the `-d` list): number of stable, non-yanked releases, the latest one
  and its upload date, the first upload date, releases in the last 365
  days, days since the latest release, how many stable releases are newer
  than the installed one, the source and when the listing was fetched.
  Values that cannot be known are `null` (`?` or `date unknown` in text).
  These are counts and dates. SAMANTA never turns them into a maintenance
  or health score. A distribution with no releases in the source, or whose
  listing cannot be read, gets a note instead.
* **Target constraints** (`--target DIST==VERSION`): every installed
  requirement on DIST and the project's declared requirement are checked
  against VERSION. The target's `Requires-Python` is checked against the
  running interpreter. Its `Requires-Dist` entries (markers evaluated for
  this interpreter, extras off) are checked against the installed versions.
  SAMANTA does not run a resolver.
* **Capped versions**: with activity, requirements that exclude a
  dependency's newest stable release.

| code | certainty | severity | meaning |
| --- | --- | --- | --- |
| `upgrade-blocked` | confirmed | high | an installed package's requirement excludes the target |
| `python-incompatible` | confirmed | high | the target's `Requires-Python` excludes the running interpreter |
| `declared-constraint-excludes` | confirmed | medium | the project's own declared requirement excludes the target (AUTO-FIX can change it) |
| `requirement-unsatisfied` | possible | medium | the target requires a version of another package that is not installed; the upgrade may require changing it too |
| `version-capped` | confirmed | low | a requirement excludes the dependency's newest stable release |

JSON (`kind: "ecosystem"`, `schema_version: 1`): `samanta_version`,
`project` (`dir`, `name`), `concentration` (`distribution`, `direct`,
`parents`, `transitive_dependents`, `required_by_direct`), `shared`,
`common_transitive`, `activity` (`distribution`, `installed`, `releases`,
`latest`, `latest_uploaded`, `first_uploaded`, `releases_last_365_days`,
`days_since_latest`, `behind`, `source`, `fetched`), `targets`
(`distribution`, `version`, `installed`, `blocked_by`, `declared_excludes`,
`requires_python`, `unsatisfied`, `requirements_known`), `findings`,
`limitations`, `notes`.

```python
analyze_ecosystem(project_dir, *, graph=None, surface=None, history=None, targets=(),
                  activity=True, packages=None, python_version=None, now=None) -> EcosystemReport
```

`history` is a `ReleaseHistory` (without it, only concentration and graph
constraints are reported). `targets` takes `"DIST==V"` strings or
`(dist, version)` pairs; `packages` limits the activity lookup; `now` (a
timestamp) fixes the clock for "last 365 days".

## PREDICT

```console
$ samanta predict toolkit --from 1.0 --to 3.0 --history 3 --find-links ../wheels --cache-dir ../cache
SAMANTA predict: toolkit 1.0 -> 3.0
Certainty: estimate (estimates, not verified results: each states its basis and rule)

  medium  estimate-api-churn              2 of the last 3 release(s) changed APIs this project uses (1.1, 2.0)
  medium  estimate-unverified-behaviour   5 of 5 used API(s) were never observed in recordings, 2 of them with API changes: their behaviour after the upgrade has no evidence
  medium  estimate-version-jump           toolkit 1.0 -> 3.0 is a major upgrade crossing 3 release(s)
  low     estimate-migration-effort       migration effort: small (2 call site(s) in 1 file(s) with breaking findings)
  low     estimate-transitive-impact      1 installed package(s) depend on toolkit (appkit): their behaviour may change with it
```

With `-v`, each line also shows its basis and rule, for example
`basis: past churn of the used APIs; a weak predictor of future releases;
rule: more than half -> medium, any -> low, none -> info`.

### Usage

```console
samanta predict DIST                         # installed version -> newest stable release
samanta predict DIST --from 1.0 --to 2.0
samanta predict DIST --history 10            # also API churn over the last 10 releases (0-50, default 0)
samanta predict DIST --tape suite            # count APIs observed in this tape as covered (repeatable)
samanta predict DIST --format json --output predict.json
```

Also the release options, `--exclude GLOB` (project files to skip),
`--output` and `-v`. Exit
code `0` on success; `2` when BREAK cannot run (same causes as `samanta
break`) or `--history` is outside 0–50. PREDICT never fails a run on its
estimates.

### How it works

The command runs SURFACE (with the `--tape` observations), GRAPH, BREAK
for the upgrade, and COVERAGE, then applies one rule per estimate. Nothing
is AI-generated. Every output is a finding with certainty `estimate`, one
`heuristic` evidence item naming its basis and rule, and `data` with
`value`, `basis` and `rule`. An estimate whose input is missing is left
out (or a note says why).

| code | value | basis | rule |
| --- | --- | --- | --- |
| `estimate-version-jump` | `kind` (major/minor/patch), `releases_crossed` (stable, non-yanked releases after FROM up to TO) | semantic versioning reserves breaking changes for major releases; many projects do not follow it strictly | major → medium, minor → low, patch → info |
| `estimate-unassessed-usage` | `unresolved_references`, `unknown_findings`, `share` = (unresolved + unknown) / (APIs checked + unresolved) | BREAK only checks usage it can resolve; the rest is as likely to be affected | share ≥ 25% → medium, otherwise low; omitted when nothing is unassessed |
| `estimate-migration-effort` | `bucket`, `sites`, `files`, `findings` | count of source locations with confirmed or possible breaking BREAK findings; indirect uses and behaviour changes are not counted | 0 sites → none (info), ≤ 5 → small (low), ≤ 20 → medium, more → large (both medium) |
| `estimate-unverified-behaviour` | `unobserved`, `used`, `share`, `unobserved_with_changes` | only recorded calls can show behaviour changes ([regression.md](regression.md)); unobserved APIs are unverified, not safe | unobserved APIs with BREAK findings → medium; more than half unobserved → low; otherwise info; omitted when every used API was observed |
| `estimate-transitive-impact` | `dependents` | packages built on a dependency are exposed to its changes; their own use of it is not analysed | any installed direct dependent → low |
| `estimate-api-churn` | `releases_measured`, `releases_with_changes`, `apis` | past churn of the used APIs; a weak predictor of future releases | more than half of the measured releases → medium, any → low, none → info |

API churn (`--history N`) takes the last N+1 stable, non-yanked releases
up to TO and compares each with the one before for the used APIs (plus
those BREAK reported on). A release counts as changed when any of those
APIs changed other than by being added. It reads one API snapshot per
release, so up to N+1 snapshots.

**Estimates are never scored.** RISK lists `estimate` findings by id under
`predictions` and adds no points for them. The evidence model never counts
them with confirmed or possible findings.

JSON (`kind: "predict"`, `schema_version: 1`): `samanta_version`,
`distribution`, `from`, `to`, `estimates` (code → `value`), `findings`,
`notes`, `disclaimer`.

```python
predict_upgrade(distribution, *, from_version=None, to_version=None, breaking=None,
                coverage=None, graph=None, history=None, window=0, apis=()) -> PredictReport
```

`breaking` is a BREAK report or its JSON document; FROM and TO default to
its versions. Without it, unassessed usage, migration effort and churn are
not estimated (a note says so). `coverage`, `graph` and `history` with
`window > 0` enable the other estimates; `apis` are the used API names for
churn.

## Limitations

ECOSYSTEM (from the report's `limitations`):
* Release activity is counts and dates from the index. It is not a
  maintenance or health score.
* SAMANTA does not resolve dependencies. An unmet requirement of a target
  means it may require other changes, not that it cannot be installed.
  `upgrade-blocked` does not check whether a newer release of the
  requiring package would allow the target.
* Upload dates are only known for releases listed by an index, not for
  local `--find-links` directories.
* A target's requirement on a package that is not installed, or that has
  no version specifier, is not checked.
* A target whose archive does not declare requirements statically is not
  checked for them (`requirements_known: false`, with a note).

PREDICT:
* Every number is a rule applied to other engines' output. It inherits
  their limits: BREAK's static view and COVERAGE's dependence on the tapes
  given.
* The version-jump rule reads only the version numbers. `0.x` minor
  releases, which often break, are rated like any minor release.
