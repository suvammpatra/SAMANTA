"""RISK: a deterministic, explained risk classification per dependency and for the project.

RISK reads findings from the other engines and adds points per finding
code, from a versioned table of weights (the *policy*). Every point is
attributed to the findings that caused it, so "why HIGH?" is answered by
the factor list and each finding's evidence.

Rules (see docs/risk.md):

* ``confirmed`` and ``possible`` findings add points; ``possible`` ones are
  reported separately so the band can be checked against confirmed facts
  alone (the classification's ``certainty``);
* ``unknown`` findings never add or remove points: they are listed as
  unassessed;
* ``estimate`` findings (PREDICT) never add points: they are listed as
  predictions;
* a dependency is scored only when at least one of its API (BREAK),
  behaviour (REGRESSION) or security (advisory data) dimensions was
  assessed. Otherwise its band is ``UNASSESSED`` and it has no score:
  SAMANTA does not manufacture a number from missing evidence.

Bands: ``LOW`` (score below the medium threshold), ``MEDIUM``, ``HIGH``,
``UNASSESSED``. The score is capped at 100. Policies change weights and
thresholds; they never change the findings.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from samanta.evidence import CONFIRMED, ESTIMATE, HIGH, INFO, LOW, MEDIUM, POSSIBLE, UNKNOWN, Evidence, Finding, Location, sort_findings

ENGINE = "risk"
MODEL = "risk-1"
CODE = "upgrade-risk"

LOW_BAND, MEDIUM_BAND, HIGH_BAND, UNASSESSED = "LOW", "MEDIUM", "HIGH", "UNASSESSED"
BANDS = (LOW_BAND, MEDIUM_BAND, HIGH_BAND, UNASSESSED)
DIMENSIONS = ("api", "behaviour", "security", "constraints", "coverage")
SCORING_DIMENSIONS = ("api", "behaviour", "security")

# Points per finding, a cap per rule, and the dimension the rule belongs to. Severity variants: "code@severity".
DEFAULT_POLICY: dict[str, Any] = {
    "name": "default",
    "model": MODEL,
    "thresholds": {"medium": 20, "high": 50},
    "rules": {
        "break:api-removed": {"points": 25, "cap": 50, "dimension": "api"},
        "break:call-incompatible": {"points": 25, "cap": 50, "dimension": "api"},
        "break:kind-changed": {"points": 8, "cap": 24, "dimension": "api"},
        "break:signature-changed": {"points": 8, "cap": 24, "dimension": "api"},
        "break:default-changed": {"points": 8, "cap": 24, "dimension": "api"},
        "break:keyword-absorbed": {"points": 8, "cap": 24, "dimension": "api"},
        "break:api-deprecated": {"points": 2, "cap": 6, "dimension": "api"},
        "regression:exception-changed": {"points": 20, "cap": 40, "dimension": "behaviour", "explained": 10},
        "regression:return-changed": {"points": 20, "cap": 40, "dimension": "behaviour", "explained": 10},
        "regression:effects-changed": {"points": 15, "cap": 30, "dimension": "behaviour", "explained": 8},
        "regression:receiver-changed": {"points": 15, "cap": 30, "dimension": "behaviour", "explained": 8},
        "regression:stream-changed": {"points": 15, "cap": 30, "dimension": "behaviour", "explained": 8},
        "regression:call-missing": {"points": 10, "cap": 20, "dimension": "behaviour", "explained": 5},
        "regression:warning-changed": {"points": 3, "cap": 9, "dimension": "behaviour"},
        "regression:call-new": {"points": 3, "cap": 9, "dimension": "behaviour"},
        "regression:call-order-changed": {"points": 3, "cap": 9, "dimension": "behaviour"},
        "security:vulnerable-dependency@high": {"points": 30, "cap": 60, "dimension": "security"},
        "security:vulnerable-dependency@medium": {"points": 15, "cap": 45, "dimension": "security"},
        "security:vulnerable-dependency@low": {"points": 5, "cap": 15, "dimension": "security"},
        "coverage:affected-api-unobserved": {"points": 5, "cap": 15, "dimension": "coverage"},
        "ecosystem:upgrade-blocked": {"points": 30, "cap": 30, "dimension": "constraints"},
        "ecosystem:python-incompatible": {"points": 40, "cap": 40, "dimension": "constraints"},
        "ecosystem:requirement-unsatisfied": {"points": 10, "cap": 20, "dimension": "constraints"},
        "ecosystem:declared-constraint-excludes": {"points": 5, "cap": 5, "dimension": "constraints"},
        "graph:constraint-violated": {"points": 15, "cap": 15, "dimension": "constraints"},
        "graph:dependency-missing": {"points": 15, "cap": 15, "dimension": "constraints"},
        "floor:floor-too-low": {"points": 10, "cap": 10, "dimension": "constraints"},
    },
    # Extra points per vulnerability by exposure (added to the security rule's points, within its cap).
    "exposure": {"api-referenced": 5, "runtime-observed": 10},
}

POLICIES: dict[str, dict[str, Any]] = {"default": DEFAULT_POLICY}

# Graph findings that describe the environment as it is: scored when the dependency itself is assessed, listed in
# ``current_state`` (not scored) when an upgrade target is given.
CURRENT_STATE_CODES = frozenset({"dependency-missing", "constraint-violated"})


def _derive(name: str, thresholds: dict[str, int] | None = None, scale: Mapping[str, float] | None = None) -> dict[str, Any]:
    policy = copy.deepcopy(DEFAULT_POLICY)
    policy["name"] = name
    if thresholds:
        policy["thresholds"] = dict(thresholds)
    for dimension, factor in (scale or {}).items():
        for value in policy["rules"].values():
            if value["dimension"] == dimension:
                value["points"] = round(value["points"] * factor)
                value["cap"] = round(value["cap"] * factor)
    return policy


POLICIES["strict"] = _derive("strict", {"medium": 10, "high": 30})
POLICIES["security-first"] = _derive("security-first", scale={"security": 1.5})


class PolicyError(ValueError):
    pass


def load_policy(policy: str | Mapping[str, Any] | None = None, overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """A policy by name (``default``, ``strict``, ``security-first``) or as a dict, with per-rule point overrides."""
    if policy is None or isinstance(policy, str):
        name = policy or "default"
        if name not in POLICIES:
            raise PolicyError(f"unknown risk policy {name!r} (known: {', '.join(sorted(POLICIES))})")
        result = copy.deepcopy(POLICIES[name])
    else:
        if not isinstance(policy, Mapping):
            raise PolicyError(f"a risk policy must be a name or a table (JSON object), not {type(policy).__name__}")
        result = copy.deepcopy(DEFAULT_POLICY)
        unknown = sorted(set(policy) - {"name", "thresholds", "rules", "exposure", "model"})
        if unknown:
            raise PolicyError(f"unknown policy key(s): {', '.join(map(str, unknown))} (known: name, thresholds, rules, exposure)")
        for key in ("name", "thresholds", "rules", "exposure"):
            if key in policy:
                if key in ("rules", "exposure", "thresholds") and not isinstance(policy[key], Mapping):
                    raise PolicyError(f"policy {key} must be a table")
                result[key] = dict(result[key], **policy[key]) if isinstance(result[key], dict) else policy[key]
        result["name"] = str(policy.get("name", "custom"))
    for rule, points in (overrides or {}).items():
        if rule not in result["rules"]:
            raise PolicyError(f"unknown risk rule {rule!r} (rules are ENGINE:CODE, e.g. break:api-removed)")
        if isinstance(points, bool) or not isinstance(points, int) or points < 0:
            raise PolicyError(f"risk rule {rule}: points must be a non-negative integer")
        result["rules"][rule] = dict(result["rules"][rule], points=points, cap=max(points, result["rules"][rule]["cap"]))
    medium, high = result["thresholds"].get("medium"), result["thresholds"].get("high")
    if not all(isinstance(x, int) and not isinstance(x, bool) for x in (medium, high)) or not 0 < medium < high <= 100:
        raise PolicyError("policy thresholds must be integers with 0 < medium < high <= 100")
    for rule, value in result["rules"].items():
        if not isinstance(value, Mapping) or value.get("dimension") not in DIMENSIONS:
            raise PolicyError(f"risk rule {rule}: needs points, cap and a dimension ({', '.join(DIMENSIONS)})")
        for key in ("points", "cap", "explained"):
            if key == "explained" and key not in value:
                continue
            amount = value.get(key)
            if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
                raise PolicyError(f"risk rule {rule}: {key} must be a non-negative integer" + ("" if key in value else " (missing)"))
        if ":" not in rule:
            raise PolicyError(f"unknown risk rule {rule!r} (rules are ENGINE:CODE, e.g. break:api-removed)")
    for exposure, amount in result["exposure"].items():
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise PolicyError(f"exposure {exposure}: points must be a non-negative integer")
    return result


def band_of(score: int | None, policy: Mapping[str, Any]) -> str:
    if score is None:
        return UNASSESSED
    if score >= policy["thresholds"]["high"]:
        return HIGH_BAND
    if score >= policy["thresholds"]["medium"]:
        return MEDIUM_BAND
    return LOW_BAND


@dataclass
class Factor:
    rule: str
    dimension: str
    points: int
    certainty: str  # confirmed | possible
    finding_ids: list[str]
    capped: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"rule": self.rule, "dimension": self.dimension, "points": self.points, "certainty": self.certainty,
                "findings": self.finding_ids, "capped": self.capped}


@dataclass
class DependencyRisk:
    distribution: str
    band: str
    score: int | None
    confirmed_score: int | None
    certainty: str
    assessed: list[str]
    not_assessed: list[str]
    factors: list[Factor] = field(default_factory=list)
    unknown_findings: list[str] = field(default_factory=list)
    predictions: list[str] = field(default_factory=list)
    target: dict[str, Any] | None = None
    current_vulnerabilities: list[str] = field(default_factory=list)  # installed-version findings, not scored for an upgrade
    current_state: list[str] = field(default_factory=list)  # graph findings about the current environment, not scored for an upgrade

    @property
    def completeness(self) -> float:
        return round(sum(1 for d in SCORING_DIMENSIONS if d in self.assessed) / len(SCORING_DIMENSIONS), 2)

    def explanation(self) -> str:
        if self.band == UNASSESSED:
            return (f"{self.distribution}: not scored, none of {', '.join(SCORING_DIMENSIONS)} was assessed"
                    + (f" ({len(self.unknown_findings)} finding(s) could not be decided)" if self.unknown_findings else ""))
        if not self.factors:
            return f"{self.distribution}: {self.band}, score 0: no risk factor in the assessed dimensions ({', '.join(self.assessed)})"
        top = sorted(self.factors, key=lambda f: -f.points)[:3]
        parts = ", ".join(f"{f.rule} +{f.points}" for f in top)
        return (f"{self.distribution}: {self.band}, score {self.score} ({parts}{', ...' if len(self.factors) > 3 else ''}); "
                f"assessed: {', '.join(self.assessed)}" + (f"; not assessed: {', '.join(self.not_assessed)}" if self.not_assessed else ""))

    def to_dict(self) -> dict[str, Any]:
        return {
            "distribution": self.distribution, "band": self.band, "score": self.score, "confirmed_score": self.confirmed_score,
            "certainty": self.certainty, "completeness": self.completeness, "assessed": self.assessed, "not_assessed": self.not_assessed,
            "factors": [f.to_dict() for f in self.factors], "unknown_findings": self.unknown_findings, "predictions": self.predictions,
            "target": self.target, "current_vulnerabilities": self.current_vulnerabilities, "current_state": self.current_state,
            "explanation": self.explanation(),
        }


@dataclass
class RiskReport:
    policy: dict[str, Any]
    dependencies: dict[str, DependencyRisk] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    comparison: dict[str, Any] | None = None

    def project(self) -> dict[str, Any]:
        scored = [d for d in self.dependencies.values() if d.score is not None]
        order = {HIGH_BAND: 0, MEDIUM_BAND: 1, LOW_BAND: 2}
        worst = min(scored, key=lambda d: (order[d.band], -(d.score or 0), d.distribution)) if scored else None
        return {
            "band": worst.band if worst else UNASSESSED,
            "score": worst.score if worst else None,
            "driven_by": worst.distribution if worst else None,
            "by_band": {b: sorted(n for n, d in self.dependencies.items() if d.band == b) for b in BANDS},
            "explanation": (f"the project's band is its worst scored dependency: {worst.explanation()}" if worst
                            else "no dependency could be scored: no API, behaviour or security evidence"),
        }

    def fails(self, band: str) -> bool:
        """True when a dependency is at or above ``band`` (``low``, ``medium``, ``high``, any case); ``never`` is never."""
        band = band.upper()
        if band == "NEVER":
            return False
        rank = {LOW_BAND: 0, MEDIUM_BAND: 1, HIGH_BAND: 2}
        if band not in rank:
            raise ValueError(f"unknown band {band!r} (LOW, MEDIUM, HIGH or never)")
        return any(d.band in rank and rank[d.band] >= rank[band] for d in self.dependencies.values())

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "risk",
            "samanta_version": __version__,
            "schema_version": 1,
            "model": self.policy["model"],
            "policy": {"name": self.policy["name"], "thresholds": self.policy["thresholds"]},
            "project": self.project(),
            "dependencies": [d.to_dict() for _, d in sorted(self.dependencies.items())],
            "findings": [f.to_dict() for f in self.findings],
            "comparison": self.comparison,
        }


def _as_dict(item: Any) -> dict[str, Any]:
    return item.to_dict() if hasattr(item, "to_dict") else dict(item)


def _rule_key(finding: dict[str, Any], rules: Mapping[str, Any]) -> str | None:
    base = f"{finding['engine']}:{finding['code']}"
    for key in (f"{base}@{finding['severity']}", base):
        if key in rules:
            return key
    return None


def assess_risk(
    findings: Iterable[Any],
    *,
    assessed: Mapping[str, Iterable[str]],
    policy: str | Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
    targets: Mapping[str, Mapping[str, Any]] | None = None,
    previous: Mapping[str, Any] | None = None,
) -> RiskReport:
    """Classify every distribution in ``assessed`` (name -> dimensions with evidence) from ``findings``.

    ``findings``: :class:`Finding` objects or their dicts, from any engine
    (RISK findings are ignored). ``targets``: per distribution, the upgrade
    being assessed (``{"from": ..., "to": ...}``), recorded in the result.
    ``previous``: an earlier risk document, compared by distribution.
    """
    resolved_policy = load_policy(policy, overrides)
    rules = resolved_policy["rules"]
    items = [_as_dict(f) for f in findings]
    by_dist: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if item.get("engine") != ENGINE:
            by_dist.setdefault(item["distribution"], []).append(item)
    report = RiskReport(resolved_policy)
    for name in sorted(set(assessed)):
        dims = sorted({d for d in assessed[name] if d in DIMENSIONS}, key=DIMENSIONS.index)
        mine = sorted(by_dist.get(name, []), key=lambda f: f["id"])
        raw: dict[str, dict[str, Any]] = {}
        unknown, predictions, current, state = [], [], [], []
        upgrade = bool((targets or {}).get(name, {}).get("to"))
        for finding in mine:
            if upgrade and finding["engine"] == "security" and finding["code"] == "vulnerable-dependency" and not (finding.get("data") or {}).get("candidate"):
                current.append(finding["id"])  # the installed version's: a reason to upgrade, not a risk of the upgrade
                continue
            if upgrade and finding["engine"] == "graph" and finding["code"] in CURRENT_STATE_CODES:
                state.append(finding["id"])  # how the environment is now (installed or not), whichever version is targeted
                continue
            if finding["certainty"] == UNKNOWN:
                unknown.append(finding["id"])
                continue
            if finding["certainty"] == ESTIMATE:
                predictions.append(finding["id"])
                continue
            key = _rule_key(finding, rules)
            if key is None:
                continue
            rule = rules[key]
            points = rule["points"]
            if finding["engine"] == "regression" and (finding.get("data") or {}).get("explanation") == "explained" and "explained" in rule:
                points = rule["explained"]
            if finding["engine"] == "security":
                points += resolved_policy["exposure"].get((finding.get("data") or {}).get("exposure"), 0)
            slot = raw.setdefault(f"{key}|{finding['certainty']}", {"rule": key, "certainty": finding["certainty"], "points": 0, "ids": []})
            slot["points"] += points
            slot["ids"].append(finding["id"])
        factors = []
        for slot in sorted(raw.values(), key=lambda s: (s["rule"], s["certainty"] != CONFIRMED)):
            rule = rules[slot["rule"]]
            already = sum(f.points for f in factors if f.rule == slot["rule"])
            allowed = max(rule["cap"] - already, 0)
            points = min(slot["points"], allowed)
            factors.append(Factor(slot["rule"], rule["dimension"], points, slot["certainty"], slot["ids"], capped=points < slot["points"]))
        scoring = any(d in dims for d in SCORING_DIMENSIONS)
        total = min(sum(f.points for f in factors), 100) if scoring else None
        confirmed = min(sum(f.points for f in factors if f.certainty == CONFIRMED), 100) if scoring else None
        band = band_of(total, resolved_policy)
        certainty = UNKNOWN if band == UNASSESSED else CONFIRMED if band_of(confirmed, resolved_policy) == band else POSSIBLE
        risk = DependencyRisk(name, band, total, confirmed, certainty, dims,
                              [d for d in SCORING_DIMENSIONS if d not in dims], factors, unknown, predictions,
                              dict(targets[name]) if targets and name in targets else None, current, state)
        report.dependencies[name] = risk
        # Every dependency is in report.dependencies with its band. A finding is emitted only when there is
        # something to act on: a score, or findings that could not be decided. An UNASSESSED dependency without
        # unknowns (for example a transitive one with only graph facts) would be an empty finding per dependency.
        if risk.band != UNASSESSED or risk.unknown_findings:
            report.findings.append(_finding(risk, resolved_policy, mine))
    report.findings = sort_findings(report.findings)
    if previous is not None:
        report.comparison = compare_risk(previous, report.to_dict())
    return report


def _finding(risk: DependencyRisk, policy: Mapping[str, Any], findings: list[dict[str, Any]]) -> Finding:
    severity = {HIGH_BAND: HIGH, MEDIUM_BAND: MEDIUM, LOW_BAND: LOW, UNASSESSED: INFO}[risk.band]
    contributing = {i for f in risk.factors for i in f.finding_ids}
    locations = sorted({Location.from_dict(loc) if isinstance(loc, dict) else _loc(loc) for f in findings if f["id"] in contributing
                        for loc in f.get("locations", [])} - {None}, key=lambda loc: (loc.file, loc.line))[:20]
    evidence = [Evidence("heuristic", f"risk policy {policy['name']} ({policy['model']})",
                         risk.explanation(), {"factors": [f.to_dict() for f in risk.factors], "thresholds": policy["thresholds"]})]
    limitations = []
    if risk.not_assessed:
        limitations.append(f"not assessed: {', '.join(risk.not_assessed)}; the band covers only {', '.join(risk.assessed) or 'nothing'}")
    if risk.unknown_findings:
        limitations.append(f"{len(risk.unknown_findings)} finding(s) could not be decided and add no points")
    if risk.current_vulnerabilities:
        limitations.append(f"{len(risk.current_vulnerabilities)} known vulnerability(ies) of the baseline version "
                           f"({(risk.target or {}).get('from') or 'installed'}) are not scored: "
                           "the upgrade is assessed, and they are a reason for it (see the security findings)")
    if risk.current_state:
        limitations.append(f"{len(risk.current_state)} finding(s) about the current environment (a missing installation or an installed "
                           "version outside the declared constraint) are not scored: they do not depend on the target version")
    if risk.certainty == POSSIBLE:
        limitations.append(f"confirmed findings alone give {band_of(risk.confirmed_score, policy)} ({risk.confirmed_score}); "
                           "possible findings raise it to this band")
    target = f" upgrade to {risk.target['to']}" if risk.target and risk.target.get("to") else ""
    return Finding(
        ENGINE, CODE, risk.certainty, severity, risk.distribution, risk.distribution,
        f"{risk.distribution}{target} risk: {risk.band}" + (f" (score {risk.score})" if risk.score is not None else ""),
        evidence, locations, limitations,
        data={"band": risk.band, "score": risk.score, "confirmed_score": risk.confirmed_score, "completeness": risk.completeness,
              "assessed": risk.assessed, "policy": policy["name"], "model": policy["model"],
              "factors": [f.to_dict() for f in risk.factors], "unknown_findings": risk.unknown_findings, "predictions": risk.predictions},
    )


def _loc(text: Any) -> Location | None:
    file, _, line = str(text).rpartition(":")
    return Location(file, int(line)) if file and line.isdigit() else None


def compare_risk(previous: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    """Per distribution: band and score before and after, factors (finding ids) new and resolved."""
    before = {d["distribution"]: d for d in previous.get("dependencies", [])}
    after = {d["distribution"]: d for d in current.get("dependencies", [])}
    changes = {}
    for name in sorted(set(before) | set(after)):
        old, new = before.get(name), after.get(name)
        old_ids = {i for f in (old or {}).get("factors", []) for i in f["findings"]}
        new_ids = {i for f in (new or {}).get("factors", []) for i in f["findings"]}
        entry = {
            "band": [old["band"] if old else None, new["band"] if new else None],
            "score": [old["score"] if old else None, new["score"] if new else None],
            "new_findings": sorted(new_ids - old_ids), "resolved_findings": sorted(old_ids - new_ids),
        }
        if entry["band"][0] != entry["band"][1] or entry["score"][0] != entry["score"][1] or entry["new_findings"] or entry["resolved_findings"]:
            changes[name] = entry
    return {"previous_model": previous.get("model"), "model": current.get("model"),
            "comparable": previous.get("model") == current.get("model") and (previous.get("policy") or {}).get("name") == (current.get("policy") or {}).get("name"),
            "changes": changes}


def assessed_dimensions(*, graph: Any = None, coverage: Any = None, break_runs: Iterable[Mapping[str, Any]] = (),
                        security: Any = None, regression: Any = None) -> dict[str, set[str]]:
    """Which dimensions have evidence, per distribution, from the engines that ran."""
    out: dict[str, set[str]] = {}
    if graph is not None:
        for name, node in graph.nodes.items():
            if node.installed_version or node.direct:
                out.setdefault(name, set()).add("constraints")
    for run in break_runs:
        out.setdefault(run["distribution"], set()).add("api")
    if coverage is not None:
        for name, dep in coverage.dependencies.items():
            if any(a.observed_calls for a in dep.apis):
                out.setdefault(name, set()).add("coverage")
    if security is not None:
        for name, check in security.packages.items():
            if check.source is not None:
                out.setdefault(name, set()).add("security")
    if regression is not None:
        for name, calls in regression.compared_by_distribution.items():
            if calls:
                out.setdefault(name, set()).add("behaviour")
        for finding in regression.findings:
            if finding.certainty != UNKNOWN:
                out.setdefault(finding.distribution, set()).add("behaviour")
    return out


__all__ = [
    "BANDS",
    "CODE",
    "DEFAULT_POLICY",
    "DIMENSIONS",
    "MODEL",
    "POLICIES",
    "DependencyRisk",
    "Factor",
    "PolicyError",
    "RiskReport",
    "assess_risk",
    "assessed_dimensions",
    "band_of",
    "compare_risk",
    "load_policy",
]
