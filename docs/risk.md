# RISK: how risky is this upgrade, and why?

> Status: new in the 2.0 development line (not in 1.0.0). Command, Python
> API, policies and JSON fields may still change before 2.0.0 is released.

`samanta risk` turns the findings of the other engines into a risk band
(`LOW`, `MEDIUM`, `HIGH` or `UNASSESSED`) per dependency and for the
project. The scoring is a fixed table of points per finding code (the
*policy*). Every point is attributed to a rule and to the findings behind
it, so "why MEDIUM?" is answered by the factor list. RISK adds no evidence
of its own, and a band is not a statement that an upgrade is safe.

The example uses the synthetic project from `tests/upgrade_fixture.py`:
`toolkit` 1.1 is installed, the project declares `toolkit>=1.0,<2` and calls
`toolkit.old_name` and `toolkit.fetch`. Release 2.0 removes `old_name`,
changes the default of `fetch(timeout=...)` and requires `helperlib>=2`
(1.0 is installed). An OSV advisory affects toolkit below 2.0.

```console
$ samanta risk toolkit --to 2.0 --find-links ../wheels --offline --cache-dir ../cache --import-advisories ../osv
imported 2 advisory record(s) for 1 package(s) from ../osv
SAMANTA risk (risk-1, policy default, thresholds medium >= 20, high >= 50)
Project: MEDIUM (score 48, driven by toolkit)

toolkit -> 2.0: MEDIUM score 48 (confirmed-only 30), confirmed; completeness 67%
    +25  break:api-removed                        confirmed 1 finding(s)
    +10  ecosystem:requirement-unsatisfied        possible  1 finding(s)
    +8   break:default-changed                    possible  1 finding(s)
    +5   ecosystem:declared-constraint-excludes   confirmed 1 finding(s)
    not assessed: behaviour
    3 estimate(s) (not scored)
```

The installed 1.1 is affected by the advisory. That vulnerability adds no
points here: it is a reason to upgrade, not a risk of the upgrade (see
"Upgrade mode" below).

## Usage

```console
samanta risk DIST                          # installed version -> ADVISOR's recommended target
samanta risk DIST --to 2.0                 # a chosen target
samanta risk DIST --from 1.0 --to 2.0      # a chosen baseline (default: the installed version)
samanta risk                               # re-score the saved agent state (.samanta/agent/state.json)
samanta risk DIST --policy strict          # default, strict, security-first, or a JSON file
samanta risk DIST --compare old.json       # compare with an earlier --format json output
samanta risk DIST --fail-on medium         # exit 1 when a band is MEDIUM or HIGH
samanta risk DIST --baseline A --candidate B   # REGRESSION evidence (behaviour dimension)
samanta risk DIST --no-security            # do not use advisories
samanta risk DIST --format json --output risk.json
```

Other options:
* `--tape NAME` (repeatable): use this tape's observations.
* Release data, as for `samanta break`: `--offline`, `--refresh`,
  `--index-url`, `--find-links`, `--cache-dir`, `--no-cache`.
* Advisories: `--import-advisories PATH` (repeatable; an OSV JSON file,
  directory or `.zip`) and `--advisories-sha256 HEX`.
* `--exclude GLOB`, `--output`/`-o FILE`, `--verbose`/`-v` (list every
  factor of every dependency; by default the top five per dependency),
  `--format {text,json}`.

`--policy` defaults to the configuration key `risk_policy` (in
`samanta.toml` or `[tool.samanta]`), else `default`. A configured file name
is read relative to the project directory.

**Without DIST**, `samanta risk` reads the findings saved by `samanta agent
inspect` and scores them again under the chosen policy. Evidence is not
collected again, and the release, tape and advisory options are not used.

**Exit codes:** `0`; `1` when `--fail-on` is `low`, `medium` or `high` and
a dependency's band is at least that (`UNASSESSED` never fails); `2` when
RISK cannot run: an invalid policy, an unknown version, `--baseline`
without `--candidate`, a `--compare` file that is not a risk document, or no
agent state.

## What it reads

With DIST, `samanta risk` runs the upgrade pipeline (the same one as
`samanta upgrade`, without the fix plan) and scores what it found:

| engine | findings used | dimension |
| --- | --- | --- |
| BREAK, from the baseline to the target | always | `api` |
| SECURITY, for the baseline (`--from`, else the installed version) and the target | unless `--no-security`, and only when the store has data for the package | `security` |
| ECOSYSTEM, for the target | always | `constraints` |
| COVERAGE | always (`coverage:affected-api-unobserved`) | `coverage` |
| REGRESSION | with `--baseline` and `--candidate` | `behaviour` |
| PREDICT | always; estimates are listed, never scored | none |

Without `--to`, the target is ADVISOR's recommendation (policy
`newest-safe`); the run then has the note `target X chosen by ADVISOR`.

## How it decides

**Dimensions.** `api`, `behaviour` and `security` are the *scoring*
dimensions. A dependency is scored only when at least one of them has
evidence; otherwise its band is `UNASSESSED`, with no score. `constraints`
and `coverage` findings add points, but on their own do not make a
dependency scored. `completeness` is the share of the three scoring
dimensions that were assessed (67% above: `api` and `security`).

**Findings.**
* `confirmed` and `possible` findings add the points of their rule.
* `unknown` findings add nothing. They are counted as "undecided finding(s)
  (not scored)".
* `estimate` findings (PREDICT) add nothing. They are counted as
  "estimate(s) (not scored)".
* A finding whose `ENGINE:CODE` has no rule adds nothing.
* A rule is looked up as `ENGINE:CODE@severity` first, then `ENGINE:CODE`.

**Rules of the `default` policy** (model `risk-1`). Points per finding; the
cap is the most one rule can add per dependency, confirmed and possible
findings together (confirmed ones fill the cap first):

| rule | points | cap | dimension |
| --- | --- | --- | --- |
| `break:api-removed` | 25 | 50 | api |
| `break:call-incompatible` | 25 | 50 | api |
| `break:kind-changed`, `break:signature-changed`, `break:default-changed`, `break:keyword-absorbed` | 8 each | 24 each | api |
| `break:api-deprecated` | 2 | 6 | api |
| `regression:exception-changed`, `regression:return-changed` | 20 (explained: 10) | 40 | behaviour |
| `regression:effects-changed`, `regression:receiver-changed`, `regression:stream-changed` | 15 (explained: 8) | 30 | behaviour |
| `regression:call-missing` | 10 (explained: 5) | 20 | behaviour |
| `regression:warning-changed`, `regression:call-new`, `regression:call-order-changed` | 3 | 9 | behaviour |
| `security:vulnerable-dependency@high` | 30 | 60 | security |
| `security:vulnerable-dependency@medium` | 15 | 45 | security |
| `security:vulnerable-dependency@low` | 5 | 15 | security |
| `coverage:affected-api-unobserved` | 5 | 15 | coverage |
| `ecosystem:upgrade-blocked` | 30 | 30 | constraints |
| `ecosystem:python-incompatible` | 40 | 40 | constraints |
| `ecosystem:requirement-unsatisfied` | 10 | 20 | constraints |
| `ecosystem:declared-constraint-excludes` | 5 | 5 | constraints |
| `graph:constraint-violated`, `graph:dependency-missing` | 15 | 15 | constraints |
| `floor:floor-too-low` | 10 | 10 | constraints |

"Explained" points apply to a REGRESSION finding whose change BREAK
explains. A vulnerability gets extra points by exposure, within its rule's
cap: `api-referenced` +5, `runtime-observed` +10. In the example,
`--to 1.0` (a downgrade to a vulnerable release, for illustration) gives `+35 security:vulnerable-dependency@high`
(30 + 5, because the project calls `toolkit.fetch`).

**Score and bands.** The score is the sum of the factors, capped at 100.
`HIGH` from the `high` threshold, `MEDIUM` from the `medium` threshold,
`LOW` below it.

**Certainty.** `confirmed_score` counts only confirmed factors. The band's
certainty is `confirmed` when `confirmed_score` alone gives the same band,
`possible` when possible findings raise it to this band, and `unknown` for
`UNASSESSED`. The project's band is its worst scored dependency.

**Policies.**

| policy | difference from `default` |
| --- | --- |
| `default` | thresholds medium 20, high 50 |
| `strict` | thresholds medium 10, high 30; same points |
| `security-first` | security points and caps × 1.5, rounded (`@high` 45/90, `@medium` 22/68, `@low` 8/22); exposure points unchanged |

A policy changes points and thresholds, never the findings.

**Custom policy file** (`--policy FILE`, JSON). The keys are `name`,
`thresholds`, `rules` and `exposure`; each is merged over `default`. A rule
given in the file replaces the whole default rule, so it needs `points`,
`cap` and `dimension`:

```json
{"name": "team", "thresholds": {"medium": 15, "high": 40},
 "rules": {"break:default-changed": {"points": 20, "cap": 40, "dimension": "api"}}}
```

```console
$ samanta risk toolkit --to 2.0 --find-links ../wheels --offline --cache-dir ../cache --policy ../team-policy.json
SAMANTA risk (risk-1, policy team, thresholds medium >= 15, high >= 40)
Project: HIGH (score 60, driven by toolkit)

toolkit -> 2.0: HIGH score 60 (confirmed-only 30), possible; completeness 67%
    +25  break:api-removed                        confirmed 1 finding(s)
    +20  break:default-changed                    possible  1 finding(s)
    ...
```

`load_policy` rejects these, and so do `assess_risk` and the CLI (exit 2,
`samanta risk: policy: ...`):
* an unknown policy name or an unreadable file;
* a policy that is not a JSON object, e.g. `[1]`: `a risk policy must be a
  name or a table (JSON object), not list`;
* any other top-level key (`unknown policy key(s): ...`);
* `rules`, `exposure` or `thresholds` that are not tables;
* thresholds that are not integers with `0 < medium < high <= 100`;
* a rule name without `:`, or a rule without a dimension in `api`,
  `behaviour`, `security`, `constraints`, `coverage`;
* a rule without `points` or `cap`, or with a value that is not a
  non-negative integer: `risk rule break:api-removed: cap must be a
  non-negative integer (missing)`. `explained` is optional, but must be a
  non-negative integer when given. The same applies to exposure points.

**Overrides** (Python API only: `assess_risk(..., overrides={rule: points})`,
also `inspect_project(risk_overrides=...)`) set one rule's points. The rule
must exist; the cap is raised to the points if needed.

**Upgrade mode.** When a dependency has a target (`--to`, or ADVISOR's
choice), RISK scores the upgrade, not the present state:
* vulnerabilities of the baseline (`--from`, else the installed version)
  go to `current_vulnerabilities` and are not scored; those of the target
  are scored. Which version is installed does not matter: SECURITY checks
  each side at its own version;
* graph findings about the current environment (`dependency-missing`,
  `constraint-violated`) go to `current_state` and are not scored.

Both lists appear in the `upgrade-risk` finding's limitations. In the
example, with toolkit 1.1 installed, `--from 1.0 --to 1.1` scores the
target's advisory, and the 1.0 one is listed in `current_vulnerabilities`:

```console
$ samanta risk toolkit --from 1.0 --to 1.1 --find-links ../wheels --offline --cache-dir ../cache
SAMANTA risk (risk-1, policy default, thresholds medium >= 20, high >= 50)
Project: MEDIUM (score 37, driven by toolkit)

toolkit -> 1.1: MEDIUM score 37 (confirmed-only 37), confirmed; completeness 67%
    +35  security:vulnerable-dependency@high      confirmed 1 finding(s)
    +2   break:api-deprecated                     confirmed 1 finding(s)
    not assessed: behaviour
    3 estimate(s) (not scored)

Note: the target is affected by a known vulnerability
```

**The `upgrade-risk` finding.** RISK emits one finding (engine `risk`)
per dependency whose band is not `UNASSESSED`, or that has unknown
findings. Its severity follows the band (`HIGH` → high, `MEDIUM` → medium,
`LOW` → low, `UNASSESSED` → info), its certainty is the band's certainty,
and its limitations say what was not assessed or not scored. Every
dependency is listed in `dependencies` with its band, with or without a
finding.

**History.** `--compare FILE` reports, per distribution, the band and score
before and after and the factor finding ids that are new or resolved. When
the model or policy name differ, it says that the scores are not comparable.

## JSON document

`kind: "risk"`, `schema_version: 1`, `samanta_version`, `model`,
`policy` (`name`, `thresholds`), `project` (`band`, `score`, `driven_by`,
`by_band`, `explanation`), `dependencies`, `findings`, `comparison`. With
DIST also `upgrade` (`distribution`, `from`, `to`, `verification_level`)
and `notes`; without DIST, `source` (the agent state's time).

Each dependency has `band`, `score`, `confirmed_score`, `certainty`,
`completeness`, `assessed`, `not_assessed`, `factors` (`rule`,
`dimension`, `points`, `certainty`, `findings`, `capped`),
`unknown_findings`, `predictions`, `target`, `current_vulnerabilities`,
`current_state` and `explanation`. With DIST, `findings` holds RISK's
`upgrade-risk` findings and every finding that a factor, `unknown_findings`,
`predictions`, `current_vulnerabilities` or `current_state` cites, so every
id resolves within the document. The schema: `samanta agent schema risk`.

## Python API

```python
import samanta
from samanta.upgrade.risk import load_policy, compare_risk, band_of, POLICIES, DEFAULT_POLICY, PolicyError

report = samanta.assess_risk(findings, assessed={"netkit": {"api"}, "other": {"constraints"}})
report.dependencies["netkit"].explanation()
# 'netkit: HIGH, score 58 (break:api-removed +50, break:default-changed +8); assessed: api; not assessed: behaviour, security'
report.dependencies["other"].band          # 'UNASSESSED'
report.project()["band"], report.fails("high")   # ('HIGH', True)
report.to_dict()                           # kind "risk"
```

Signature: `assess_risk(findings, *, assessed, policy=None, overrides=None,
targets=None, previous=None)`. `findings` are `Finding` objects or their
dicts; `assessed` maps a distribution to its dimensions with evidence (only
distributions in it are classified; `assessed_dimensions(...)` derives it
from engine reports); `targets` maps a distribution to `{"from", "to"}`;
`previous` is an earlier risk document. `fails(band)` takes `low`,
`medium`, `high` or `never` in any case, and raises `ValueError` for any
other band. Invalid policies raise `PolicyError`.

## Limitations

* **The band covers only what was assessed.** `not_assessed` lists the
  scoring dimensions without evidence; without recordings `behaviour` is
  always missing.
* **Undecided evidence adds nothing.** `unknown` findings and PREDICT's
  estimates never move the score, so a dependency with many unknowns can be
  `LOW`.
* **Points are a policy, not a measurement.** The weights are fixed by
  hand and versioned by `model`; compare scores only under the same model
  and policy.
* **Security** is limited to known advisories (OSV, or only the local
  store with `--offline`); without data for a package the dimension is not
  assessed.
* `samanta risk DIST` and `samanta advise` can give different scores for
  the same target, by design: ADVISOR scores only BREAK, requirement and
  Python findings (in the example, 43 instead of 48).
