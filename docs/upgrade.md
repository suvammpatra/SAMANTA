# UPGRADE: what does moving this dependency to a new release involve?

> Status: new in the 2.0 development line (not in 1.0.0). Command, Python
> API and JSON fields may still change before 2.0.0 is released.

`samanta upgrade` runs every SAMANTA engine for one dependency upgrade and
reports the result as one document. Every finding appears once, with a stable
id. The report states the target's **verification level** and its **risk
band**. It also plans fixes; it never applies them, and it never installs or
upgrades anything.

```console
$ samanta upgrade smokekit --from 1.0 --to 2.0 --find-links ../wheels --offline --cache-dir ../cache --no-security
SAMANTA upgrade: smokekit 1.0 -> 2.0
Verification level: resolvable  (a verification level states which evidence exists; it is never a guarantee that the upgrade is safe)
Risk: MEDIUM score 30, confirmed; smokekit: MEDIUM, score 30 (break:api-removed +25, ecosystem:declared-constraint-excludes +5); assessed: api, constraints; not assessed: behaviour, security
BREAK: 1 breaking finding(s), 0 unresolved reference(s)
AUTO-FIX: plan 358f65be3d25: 1 applicable fix(es), 1 manual item(s) (samanta fix --show 358f65be3d25)

CONFIRMED (4)
  high    api-removed                   smokekit.old does not exist in 2.0
          at app.py:3
  medium  upgrade-risk                  smokekit upgrade to 2.0 risk: MEDIUM (score 30)
          at app.py:3
  medium  declared-constraint-excludes  the project's own requirement smokekit<2,>=1.0 (runtime) excludes 2.0
  low     version-capped                smokekit's newest release 2.0 is excluded by the project's requirement smokekit<2,>=1.0

ESTIMATE (3)
  medium  estimate-unverified-behaviour  1 of 1 used API(s) were never observed in recordings, 1 of them with API changes: their behaviour after the upgrade has no evidence
  medium  estimate-version-jump         smokekit 1.0 -> 2.0 is a major upgrade crossing 1 release(s)
  low     estimate-migration-effort     migration effort: small (1 call site(s) in 1 file(s) with breaking findings)

Note: security was not assessed: no advisory store
```

The project here is one file (`app.py` calls `smokekit.old(1)`) and a
`pyproject.toml` that declares `smokekit>=1.0,<2`. `../wheels` holds two
local wheels: `smokekit` 1.0, which defines `old` and `keep`, and 2.0, which
defines only `keep`. The exit code is 0 because `--fail-on` defaults to
`never`.

## Usage

```console
samanta upgrade DIST                          # installed version -> ADVISOR's recommendation
samanta upgrade DIST --from 1.0               # 1.0 -> ADVISOR's recommendation (DIST need not be installed)
samanta upgrade DIST --to 2.0                 # installed version -> 2.0
samanta upgrade DIST --from 1.0 --to 2.0      # any two releases (DIST need not be installed)
samanta upgrade DIST --to 2.0 --changes       # also CHANGE-MAP: the release that introduced each change
samanta upgrade DIST --to 2.0 --baseline old --candidate new   # also REGRESSION between two tapes
samanta upgrade DIST --to 2.0 --fail-on medium                 # exit 1 when the risk band is MEDIUM or HIGH
samanta upgrade DIST --to 2.0 --format json --output upgrade.json
```

| flag | meaning |
| --- | --- |
| `--to VERSION` | target release. Default: ADVISOR's recommendation (see below) |
| `--from VERSION` | baseline release. Default: the installed version. Without it, a dependency that is not installed is an error |
| `--tape NAME` | use this tape's observations for SURFACE and COVERAGE (repeatable) |
| `--baseline TAPE`, `--candidate TAPE` | run REGRESSION between two tapes. Give both or neither |
| `--changes` | also run CHANGE-MAP. Reads the snapshots of the intermediate releases |
| `--history N` | PREDICT's API-churn window, the last N releases (0–50, default 0) |
| `--policy NAME\|FILE` | RISK policy: `default`, `strict`, `security-first` or a JSON file |
| `--advisor-policy {newest-safe,least-change}` | how ADVISOR picks the target when `--to` is not given |
| `--no-security` | do not open the advisory store; security is reported as not assessed |
| `--no-fixes` | do not plan fixes |
| `--fail-on {low,medium,high,never}` | exit 1 when the risk band is at least this (default `never`) |
| `--offline`, `--refresh`, `--index-url URL`, `--find-links DIR`, `--cache-dir DIR`, `--no-cache` | release data, as for `samanta break`. `--offline` also stops OSV requests |
| `--import-advisories PATH`, `--advisories-sha256 HEX` | import an OSV export (JSON file, directory or `.zip`) into the local advisory store first |
| `--exclude GLOB`, `--output FILE`, `--verbose`, `--format {text,json}` | as for the other commands |

## The pipeline, in the order it runs

1. **SURFACE and GRAPH.** The project's usage of the dependency, including
   observations from `--tape`, and the dependency graph.
2. **ADVISOR**, only when `--to` is missing. It picks the target (see
   below). If it recommends nothing, the pipeline stops here. The report
   then has no target, no risk and no fix plan. The first note is `no target:
   ADVISOR recommends no version (pass --to to assess a specific one)`, and
   ADVISOR's reasons follow.
3. **BREAK** from the baseline to the target, with usage mapped again
   against the baseline release ([break.md](break.md)). If BREAK cannot run
   (unknown version, no release data), the command fails with exit code 2.
4. **COVERAGE** of the dependency's used APIs ([coverage.md](coverage.md)).
5. **SECURITY**, only with an advisory store (that is, without
   `--no-security`). Two checks run, whichever version is actually installed:
   - the baseline (`--from`, else the installed version), which can fetch
     OSV data unless `--offline`;
   - the target version, from the local store only.

   The target's vulnerabilities become findings. Vulnerabilities of the
   baseline are listed as the current state, under
   `stages.security.installed_vulnerabilities` and
   `risk.current_vulnerabilities`, and they are not scored as the
   upgrade's risk. `fixed_by_upgrade` lists the advisories the baseline
   has and the target does not. When the store has no data for the
   dependency, `stages.security.data.source` is `null` and `security` is
   listed as not assessed.
6. **ECOSYSTEM** for the target: whether other installed packages' requirements
   block it, whether its `Requires-Python` fits, whether the project's own
   requirement excludes it, and the dependency's release activity.
7. **CHANGE-MAP**, only with `--changes`. If it cannot run, a note is added
   and the pipeline continues.
8. **REGRESSION**, only with `--baseline` and `--candidate`. Only findings
   for this dependency are kept.
9. **PREDICT**: estimates (certainty `estimate`), never facts. They cover
   migration effort, the size of the version jump, used APIs never observed
   at run time, and, with `--history N`, API churn.
10. **RISK** scores the findings and gives a band (`LOW`, `MEDIUM`, `HIGH`, or
    `UNASSESSED` when nothing could be assessed). The explanation lists every
    factor and the dimensions that were assessed and not assessed: `api`,
    `constraints`, `security` (only when advisory data exists for the
    dependency) and `behaviour` (only when REGRESSION compared calls of it).
    Graph findings about the current environment (`dependency-missing`,
    `constraint-violated`) are not scored for an upgrade; they are listed in
    `risk.current_state`. RISK adds an `upgrade-risk` finding only when the
    dependency was scored or has undecided findings.
11. **Verification level** (next section).
12. **AUTO-FIX** plans changes for the BREAK findings and for the target's
    constraint (in the example, `smokekit>=1.0,<2 -> smokekit>=1.0,<3`).
    The command saves the plan under `.samanta/fixes/<id>/`
    (`plan.json`, `changes.patch`) when it has a fix or a manual item, and
    does not apply it. Review the plan with `samanta fix --show ID` and apply
    it with `samanta fix --apply ID`, which asks for confirmation
    ([auto-fix.md](auto-fix.md)). By design the plan covers only this
    upgrade. It does not raise version floors to fix vulnerabilities; that is
    `samanta fix --security`.

Network access happens only for release data (index or cache) and advisories
(OSV or the local store). With `--offline` neither contacts the network.
In the project, only the fix plan and the `--output` file are written. The
release cache and the advisory store in the cache directory are updated as
for the other commands.

## Verification level

The level says which evidence exists for the target. It is never a
statement that the upgrade is safe.

| level | when |
| --- | --- |
| *(none)*: JSON `null`, text `not resolvable` | ECOSYSTEM reports `upgrade-blocked` or `python-incompatible` for the target, or the advisory store has a known vulnerability for the target version. A note says which |
| *(none)*: JSON `null` and `target` `null`, text `none, there is no target to verify (see the notes)` | ADVISOR recommended no version |
| `resolvable` | none of the above. The project's own requirement excluding the target does not count against it; AUTO-FIX can change that requirement |
| `api-compatible` | resolvable, and BREAK found no breaking finding (severity high or medium, certainty confirmed or possible) in the resolved usage. Unresolved usage is counted in `stages.break.unresolved_references` |
| `replayed` | api-compatible, and REGRESSION compared calls of this dependency, found no unexplained high- or medium-severity change, and the candidate tape records the dependency at exactly the target version |

SAMANTA never assigns `tested`: running the project's tests against the
target is your step. A level is only as strong as its inputs. `replayed`, for
example, covers only the calls the recordings contain.

## Target selection without `--to`

ADVISOR evaluates the releases newer than the baseline: `--from` when given,
else the installed version. It
rejects candidates whose `Requires-Python` excludes the interpreter, that
other installed packages' requirements exclude, or that the advisory store
lists as vulnerable. It then picks one by `--advisor-policy`:
* `newest-safe` (default): the lowest risk band, then the strongest level,
  then the newest version;
* `least-change`: the smallest upgrade that fixes known vulnerabilities,
  otherwise the newest patch release of the baseline's minor version.

ADVISOR's entry is reported in `stages.advisor`, and the notes include
`target X chosen by ADVISOR (POLICY)`. `--policy` is also ADVISOR's risk
policy. When no newer release qualifies, there is no target:

```console
$ samanta upgrade smokekit --from 2.0 --find-links ../wheels --offline --cache-dir ../cache --no-security --fail-on low
SAMANTA upgrade: smokekit 2.0 -> (no target)
Verification level: none, there is no target to verify (see the notes)

No findings.

Note: no target: ADVISOR recommends no version (pass --to to assess a specific one)
Note: 2.0 is the newest stable release in /work/wheels
```

The exit code is 0 here despite `--fail-on low`, because there is no risk band.

## Exit codes

* `0`: the pipeline ran, and the risk band is below `--fail-on` (always
  with the default `never`). This includes runs where ADVISOR found no target;
* `1`: the risk band is at least `--fail-on` (`low` < `medium` < `high`).
  `UNASSESSED` never fails;
* `2`: the pipeline could not run. Examples: the dependency is not installed
  and there is no `--from`, the version is not in the release list, only one
  of `--baseline` and `--candidate` was given, `--history` is outside 0–50,
  or both `--find-links` and `--index-url` were given.

## JSON document

`kind: "upgrade"`, `schema_version: 1`, `samanta_version`, and:
* `project.dir`, `distribution`, `installed` (the baseline), `target`;
* `verification_level`: one of the levels above, or `null`;
* `risk`: the dependency's RISK entry (`band`, `score`, `confirmed_score`,
  `certainty`, `completeness`, `assessed`, `not_assessed`, `factors`,
  `unknown_findings`, `predictions`, `target`, `current_vulnerabilities`,
  `current_state`, `explanation`, …), or `null` when there is no target;
* `stages`: `surface`, `graph`, `advisor` (only without `--to`), `break`,
  `coverage`, `security` (`null` without an advisory store), `ecosystem`,
  `changes` (with `--changes`), `regression` (with tapes), `predict`;
* `summary`: `findings`, `by_engine`, and counts by `certainty` and
  `severity`;
* `findings`: every finding once ([evidence-model.md](evidence-model.md));
* `fix_plan`: `id`, `applicable`, `conflicts`, `files`, `fixes` (`id`,
  `kind`, `title`, `status`) and `manual`, or `null` with `--no-fixes`;
* `notes`, and `disclaimer` (the sentence printed after the level).

## Python API

```python
import samanta
from samanta.analyzers.releases import ApiCache, LocalDirectory, ReleaseHistory

history = ReleaseHistory(LocalDirectory("../wheels"), ApiCache("../cache"), offline=True)
plan = samanta.plan_upgrade(".", "smokekit", from_version="1.0", to_version="2.0", history=history)
plan.level, plan.risk["band"]          # ('resolvable', 'MEDIUM') for the example above
plan.to_dict()                         # the --format json document
```

```python
plan_upgrade(project_dir, distribution, *, to_version=None, from_version=None, history=None, store=None,
             tapes=(), baseline=None, candidate=None, changes=False, history_window=0, risk_policy=None,
             risk_overrides=None, advisor_policy="newest-safe", offline=False, plan_fixes_too=True,
             exclude=(), python_version=None) -> UpgradePlan
```

* `history` is required.
* `store` (an `AdvisoryStore`) is optional; without it, security is not
  assessed.
* It raises `UpgradeError` (a `ValueError`, from `samanta.upgrade.plan`) when
  the pipeline cannot run.
* The stage reports, as Python objects, are in `plan.reports` (`break`,
  `coverage`, `security`, `ecosystem`, `changes`, `regression`, `predict`,
  `risk`, `fix`).
* The function does not save the fix plan. `samanta.save_plan(plan.reports["fix"])`
  writes it, as the command does.

## Relation to the separate commands

Each engine also has its own command (see [cli.md](cli.md); engine details in
[advisor.md](advisor.md), [risk.md](risk.md), [security-intelligence.md](security-intelligence.md),
[change-map.md](change-map.md) and [regression.md](regression.md)). `upgrade` combines them for one
dependency and one target:

| command | difference from `upgrade` |
| --- | --- |
| `samanta break` | BREAK only; exit 1 on breaking findings (`--fail-on` certainty), not on a risk band |
| `samanta security` | the installed dependency graph (or `--dependency` names), installed versions only; exit 1 by exposure (`--fail-on`) |
| `samanta risk` | the same RISK score for the same inputs, without the fix plan or the level |
| `samanta advise` | recommendations for several dependencies, with alternatives and rejections; `upgrade` keeps only the chosen target |
| `samanta fix` | plans, shows, applies and restores fixes. `upgrade` only plans them |
| `samanta changes`, `regression`, `ecosystem`, `predict` | one engine each, with their full documents |

## The same engines through `samanta agent`

`samanta agent inspect` ([agent.md](agent.md)) can run these engines for
every `--break` target and save the results in the agent state:

| `inspect` flag | engine | query (`samanta agent …`) |
| --- | --- | --- |
| *(always)* | RISK; ECOSYSTEM without release data (so the targets' own requirements are not read; `requirements_known` is `false`); PREDICT per `--break` target | `risk [DIST] [--evidence]`, `ecosystem [DIST]`, `predict DIST` |
| `--security`, `--import-advisories PATH` | SECURITY of the installed versions; with `--break`, also of the target versions, from the store | `security [DIST] [--exposure E]` |
| `--advise [DIST ...]` | ADVISOR (`newest-safe`, with the inspection's `--risk-policy`) for the names given, or every direct dependency | `advice [DIST]` |
| `--changes` | CHANGE-MAP for every `--break` target. Without `--break`, the state gets the note `CHANGE-MAP did not run: it maps BREAK targets, and no --break target was given` | `changes DIST [--file PATH] [--limit N] [--cursor C]` |
| `--activity` | ECOSYSTEM with release data: release activity, and the targets' own requirements | `ecosystem [DIST]` |
| `--regression BASE CAND` | REGRESSION between two tapes | `regression [DIST]` |
| `--fixes` | AUTO-FIX plan, saved under `.samanta/fixes/`, never applied | `fixes` |
| `--risk-policy NAME\|FILE` | the RISK policy | `risk` |
| | | `file PATH`: every finding, used API and unresolved reference in one file |

A query whose engine did not run returns the error `not-run` (exit 2), with
the `inspect` flag to use as the hint.

## Limitations

* One dependency per run. Upgrades that must move together (a package and
  its plugin) are assessed separately.
* The limits of each engine apply: BREAK is static ([break.md](break.md)),
  SECURITY exposure is not exploitability, and PREDICT gives estimates.
* Behaviour is assessed only through REGRESSION, so only with two tapes
  recorded before and after the upgrade. Without them, `behaviour` is listed
  as not assessed.
