"""ADVISOR: evidence-based upgrade recommendations, each with the strongest verification it has.

For a dependency, ADVISOR lists the releases newer than the installed one
and filters them, recording a reason for every rejection:

1. **Python**: the release's ``Requires-Python`` must include the interpreter
   (or ``python_version``);
2. **constraints**: other installed packages' requirements on it (dependency
   graph) must allow it. The project's *own* constraint does not reject a
   candidate: it becomes a migration action (AUTO-FIX can change it);
3. **security**: a release affected by a known advisory is rejected; with no
   advisory data, its security status is reported as unknown.

The remaining candidates are evaluated (by policy, a few of them): BREAK
from the installed version, the candidate's own requirements against the
installed environment (ECOSYSTEM), and recordings if a REGRESSION report
covers that version. Each candidate gets a **verification level**, the
strongest one its evidence supports:

* ``resolvable``: passes the Python, constraint and security checks. Says
  nothing about behaviour;
* ``api-compatible``: BREAK found no confirmed or possible breaking change
  in the project's *resolved* usage (unresolved usage is listed);
* ``replayed``: a REGRESSION report recorded with that version shows no
  unexplained behaviour change for the dependency; only as good as the
  recordings' coverage;
* ``tested``: never assigned by SAMANTA. Running the project's tests against a
  candidate is the user's step.

No level means "safe": the recommendation says which evidence exists and
what was not checked. ADVISOR never installs or upgrades anything.

Policies: ``newest-safe`` (default) prefers the lowest risk band, then the
newest version; ``least-change`` prefers the smallest upgrade that fixes
known vulnerabilities, or else the newest patch release of the installed
minor version.
"""

from __future__ import annotations

import os
import platform
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.evidence import CONFIRMED, INFO, MEDIUM, Evidence, Finding, sort_findings
from samanta.upgrade.regression import pins

ENGINE = "advisor"
PROJECT = "<project>"
LEVELS = ("resolvable", "api-compatible", "replayed")
POLICIES = ("newest-safe", "least-change")

UPGRADE_RECOMMENDED = "upgrade-recommended"
NO_SAFE_CANDIDATE = "no-safe-candidate"
CODES = (UPGRADE_RECOMMENDED, NO_SAFE_CANDIDATE)

_BAND_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "UNASSESSED": 3}


@dataclass
class Candidate:
    version: str
    requires_python: str | None = None
    python_ok: bool | None = None
    blocked_by: list[str] = field(default_factory=list)
    declared_excludes: list[str] = field(default_factory=list)
    vulnerabilities: list[str] | None = None  # None: no advisory data
    evaluated: bool = False
    breaking: dict[str, Any] | None = None  # BREAK summary when evaluated
    break_findings: list[str] = field(default_factory=list)
    unsatisfied: list[str] = field(default_factory=list)
    replayed: bool | None = None
    level: str | None = None
    risk: dict[str, Any] | None = None
    rejected: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def parsed(self) -> Version:
        return Version(self.version)

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], False) or k in ("version", "level", "vulnerabilities")}


@dataclass
class Advice:
    distribution: str
    installed: str | None
    policy: str
    recommended: Candidate | None = None
    alternatives: list[Candidate] = field(default_factory=list)
    rejected: list[Candidate] = field(default_factory=list)
    not_evaluated: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    migration_actions: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    installed_vulnerabilities: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "distribution": self.distribution, "installed": self.installed, "policy": self.policy,
            "recommended": self.recommended.to_dict() if self.recommended else None,
            "reasons": self.reasons, "migration_actions": self.migration_actions, "unresolved": self.unresolved,
            "installed_vulnerabilities": self.installed_vulnerabilities,
            "alternatives": [c.to_dict() for c in self.alternatives],
            "rejected": [{"version": c.version, "reasons": c.rejected} for c in self.rejected],
            "not_evaluated": self.not_evaluated,
        }


@dataclass
class AdviceReport:
    project_dir: Path
    policy: str
    python: str
    advice: dict[str, Advice] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    break_reports: list[Any] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "advice",
            "samanta_version": __version__,
            "schema_version": 1,
            "project": {"dir": str(self.project_dir)},
            "policy": self.policy,
            "python": self.python,
            "levels": list(LEVELS),
            "advice": [a.to_dict() for _, a in sorted(self.advice.items())],
            "findings": [f.to_dict() for f in self.findings],
            "notes": self.notes,
            "disclaimer": "a verification level states which evidence exists, not that an upgrade is safe; SAMANTA never sets 'tested'",
        }


def advise(
    project_dir: str | os.PathLike[str],
    distributions: Sequence[str] | None = None,
    *,
    graph: Any = None,
    surface: Any = None,
    coverage: Any = None,
    history: Any = None,
    store: Any = None,
    policy: str = "newest-safe",
    evaluate_limit: int = 3,
    python_version: str | None = None,
    include_prereleases: bool = False,
    regressions: Iterable[Any] = (),
    risk_policy: Any = None,
    exclude: Sequence[str] = (),
    from_versions: Mapping[str, str] | None = None,
) -> AdviceReport:
    """Recommend versions for ``distributions`` (default: the installed direct dependencies the project uses).

    ``from_versions`` sets the baseline per distribution instead of the
    installed version (for a dependency that is not installed here).

    ``history`` (a :class:`~samanta.analyzers.releases.ReleaseHistory`) is
    required: it lists the releases and reads the snapshots BREAK needs.
    ``store`` (an :class:`~samanta.analyzers.advisories.AdvisoryStore`) adds
    security filtering; without it, security is reported as not checked.
    """
    from samanta.analyzers.api_surface import analyze_surface
    from samanta.analyzers.graph import build_graph

    if policy not in POLICIES:
        raise ValueError(f"unknown policy {policy!r} (known: {', '.join(POLICIES)})")
    if history is None:
        raise ValueError("ADVISOR needs release data: pass a ReleaseHistory")
    root = Path(project_dir).resolve()
    if surface is None:
        surface = analyze_surface(root, exclude=exclude)
    if graph is None:
        graph = build_graph(root, surface=surface)
    python = python_version or platform.python_version()
    report = AdviceReport(root, policy, python)
    if distributions is None:
        names = sorted(n for n, node in graph.nodes.items() if node.direct and node.installed_version and n in surface.dependencies)
    else:
        names = sorted({canonicalize_name(d) for d in distributions})
    regression_list = list(regressions)
    baselines = {canonicalize_name(k): v for k, v in (from_versions or {}).items()}
    for name in names:
        report.advice[name] = _advise_one(report, name, graph, surface, coverage, history, store, policy, max(evaluate_limit, 1),
                                          python, include_prereleases, regression_list, risk_policy, exclude, baselines.get(name))
    report.findings = sort_findings(report.findings)
    return report


def _advise_one(report: AdviceReport, name: str, graph: Any, surface: Any, coverage: Any, history: Any, store: Any, policy: str,
                limit: int, python: str, prereleases: bool, regressions: list[Any], risk_policy: Any, exclude: Sequence[str],
                baseline: str | None = None) -> Advice:
    from samanta.analyzers.releases import ReleaseError

    node = graph.nodes.get(name)
    installed = baseline or (node.installed_version if node is not None else None)
    advice = Advice(name, installed, policy)
    if installed is None:
        advice.reasons.append(f"{name} is not installed: nothing to upgrade from (give the baseline version)")
        return advice
    try:
        current = Version(installed)
        releases = history.releases(name)
    except (InvalidVersion, ReleaseError) as exc:
        advice.reasons.append(f"no release data for {name}: {exc}")
        report.notes.append(f"{name}: {exc}")
        return advice
    candidates = [Candidate(str(r.version), r.requires_python) for r in releases
                  if r.version > current and not r.yanked and r.best_file() is not None and (prereleases or not r.version.is_prerelease)]
    vulns = _vulnerabilities(store, name, [installed, *[c.version for c in candidates]])
    advice.installed_vulnerabilities = vulns.get(installed) if vulns is not None else None
    if not candidates:
        advice.reasons.append(f"{installed} is the newest {'' if prereleases else 'stable '}release in {history.source.label}")
    for candidate in candidates:
        _filter(candidate, name, graph, python, vulns)
    vulnerable_now = bool(advice.installed_vulnerabilities)
    # Evaluation can reject a candidate (its archive's Requires-Python excludes this interpreter, which the
    # release list may not say); the next candidate then takes its place, up to twice the evaluation limit.
    budget = 2 * limit
    while budget > 0:
        eligible = [c for c in candidates if not c.rejected]
        evaluated_ok = [c for c in eligible if c.evaluated]
        picks = [c for c in _to_evaluate([c for c in eligible if not c.evaluated], current, policy, limit - len(evaluated_ok), vulnerable_now)]
        if not picks:
            break
        for candidate in picks[:budget]:
            _evaluate(report, candidate, name, installed, graph, surface, history, regressions, risk_policy, exclude, vulns is not None)
            budget -= 1
        if not any(c.rejected for c in picks):
            break
    eligible = [c for c in candidates if not c.rejected]
    advice.rejected = [c for c in candidates if c.rejected]
    evaluated = [c for c in eligible if c.evaluated]
    advice.not_evaluated = [c.version for c in eligible if not c.evaluated]
    chosen = _choose(evaluated, policy)
    if chosen is not None:
        advice.recommended = chosen
        advice.alternatives = [c for c in sorted(evaluated, key=lambda c: c.parsed, reverse=True) if c is not chosen]
        _explain(advice, chosen, coverage, vulns is not None)
        report.findings.append(_recommendation_finding(advice, chosen))
    elif candidates:
        advice.reasons.append("no candidate passed the Python, constraint and security checks" if not eligible
                              else "no evaluated candidate could be recommended")
    if vulnerable_now and (chosen is None or chosen.vulnerabilities):
        report.findings.append(Finding(
            ENGINE, NO_SAFE_CANDIDATE, CONFIRMED, MEDIUM, name, name,
            f"{name} {installed} is affected by {', '.join(advice.installed_vulnerabilities or [])} and no newer release passes the checks",
            [Evidence("advisory", "advisory store", f"{installed} is affected by {', '.join(advice.installed_vulnerabilities or [])}")]
            + [Evidence("graph", "candidate filter", f"{c.version}: {'; '.join(c.rejected)}") for c in advice.rejected[:5]],
            data={"installed": installed, "rejected": [c.version for c in advice.rejected][:50]},
        ))
    return advice


def _vulnerabilities(store: Any, name: str, versions: list[str]) -> dict[str, list[str]] | None:
    if store is None or store.fetched(name) is None:
        return None
    from samanta.upgrade.security import vulnerable_versions

    return vulnerable_versions(store, name, versions)


def _filter(candidate: Candidate, name: str, graph: Any, python: str, vulns: dict[str, list[str]] | None) -> None:
    if candidate.requires_python:
        try:
            candidate.python_ok = SpecifierSet(candidate.requires_python).contains(Version(python), prereleases=True)
        except (InvalidSpecifier, InvalidVersion):
            candidate.notes.append(f"Requires-Python {candidate.requires_python!r} could not be parsed")
        if candidate.python_ok is False:
            candidate.rejected.append(f"requires Python {candidate.requires_python} (this is {python})")
    _, violated = graph.allowed(name, candidate.version)
    for edge in violated:
        if edge.parent == PROJECT:
            candidate.declared_excludes.append(edge.specifier)
        else:
            text = f"{edge.parent} requires {name}{edge.specifier}"
            candidate.blocked_by.append(text)
            candidate.rejected.append(f"blocked: {text}")
    if vulns is not None:
        candidate.vulnerabilities = vulns.get(candidate.version, [])
        if candidate.vulnerabilities:
            candidate.rejected.append(f"affected by {', '.join(candidate.vulnerabilities)}")


def _to_evaluate(eligible: list[Candidate], current: Version, policy: str, limit: int, vulnerable_now: bool) -> list[Candidate]:
    newest_first = sorted(eligible, key=lambda c: c.parsed, reverse=True)
    picks: list[Candidate] = []
    if policy == "least-change":
        ordered = sorted(eligible, key=lambda c: c.parsed)
        if vulnerable_now:
            picks = ordered[:1]
        else:
            same_minor = [c for c in newest_first if (c.parsed.major, c.parsed.minor) == (current.major, current.minor)]
            picks = same_minor[:1] or ordered[:1]
    else:
        groups = [newest_first,
                  [c for c in newest_first if c.parsed.major == current.major],
                  [c for c in newest_first if (c.parsed.major, c.parsed.minor) == (current.major, current.minor)]]
        for group in groups:
            if group and group[0] not in picks:
                picks.append(group[0])
    return picks[:limit]


def _evaluate(report: AdviceReport, candidate: Candidate, name: str, installed: str, graph: Any, surface: Any, history: Any,
              regressions: list[Any], risk_policy: Any, exclude: Sequence[str], security_data: bool) -> None:
    from samanta.analyzers.breaking import BreakError, analyze_break
    from samanta.upgrade.ecosystem import analyze_ecosystem
    from samanta.upgrade.risk import assess_risk

    candidate.evaluated = True
    findings: list[Finding] = []
    dims = {"constraints"} | ({"security"} if security_data else set())
    try:
        result = analyze_break(report.project_dir, name, from_version=installed, to_version=candidate.version, history=history,
                               surface=surface, remap=True, exclude=exclude)
    except BreakError as exc:
        candidate.notes.append(f"BREAK could not run: {exc}")
    else:
        report.break_reports.append(result)
        findings += result.findings
        dims.add("api")
        candidate.break_findings = [f.id for f in result.breaking]
        candidate.breaking = {
            "confirmed": sum(1 for f in result.breaking if f.certainty == "confirmed"),
            "possible": sum(1 for f in result.breaking if f.certainty == "possible"),
            "unknown": sum(1 for f in result.findings if f.certainty == "unknown"),
            "unresolved_references": result.unresolved_references,
            "apis_checked": result.apis_checked,
        }
    eco = analyze_ecosystem(report.project_dir, graph=graph, history=history, targets=[(name, candidate.version)], activity=False,
                            python_version=report.python)
    eco_findings = [f for f in eco.findings if f.code in ("requirement-unsatisfied", "python-incompatible")]
    findings += eco_findings
    target = eco.targets[0] if eco.targets else {}
    if target.get("requires_python") and not candidate.requires_python:
        candidate.requires_python = target["requires_python"]
    if any(f.code == "python-incompatible" for f in eco_findings):
        candidate.python_ok = False
        candidate.rejected.append(f"requires Python {candidate.requires_python} (this is {report.python}; from the release's metadata)")
    candidate.unsatisfied = [f.data.get("requirement", f.subject) for f in eco_findings if f.code == "requirement-unsatisfied"]
    candidate.notes += eco.notes[:5]
    candidate.replayed = _replayed(regressions, name, candidate.version)
    if candidate.replayed:
        dims.add("behaviour")
    risk = assess_risk(findings, assessed={name: dims}, policy=risk_policy, targets={name: {"from": installed, "to": candidate.version}})
    dep = risk.dependencies[name]
    candidate.risk = {"band": dep.band, "score": dep.score, "certainty": dep.certainty, "explanation": dep.explanation()}
    level = "resolvable"
    if candidate.breaking is not None and candidate.breaking["confirmed"] == 0 and candidate.breaking["possible"] == 0:
        level = "api-compatible"
        if candidate.replayed:
            level = "replayed"
    candidate.level = level


def _replayed(regressions: list[Any], name: str, version: str) -> bool | None:
    """True when a regression report recorded ``name==version`` on its candidate side with no unexplained behaviour change."""
    relevant = []
    for report in regressions:
        for change in report.package_changes:
            if any(canonicalize_name(dist) == name and _same_version(pinned, version) for dist, pinned in pins(change.get("candidate", ""))):
                relevant.append(report)
    if not relevant:
        return None
    for report in relevant:
        if any(f.distribution == name and f.data.get("explanation") == "unexplained" and f.severity in ("high", "medium") for f in report.findings):
            return False
    return True


def _same_version(a: str, b: str) -> bool:
    try:
        return Version(a) == Version(b)
    except InvalidVersion:
        return a == b


def _choose(evaluated: list[Candidate], policy: str) -> Candidate | None:
    if not evaluated:
        return None
    level_rank = {lvl: i for i, lvl in enumerate(LEVELS)}
    if policy == "least-change":
        return min(evaluated, key=lambda c: c.parsed)
    # newest-safe: the lowest risk band, then the strongest verification level, then the newest version.
    best_band = min(_BAND_ORDER.get((c.risk or {}).get("band", "UNASSESSED"), 3) for c in evaluated)
    top = [c for c in evaluated if _BAND_ORDER.get((c.risk or {}).get("band", "UNASSESSED"), 3) == best_band]
    best_level = max(level_rank.get(c.level or "resolvable", 0) for c in top)
    top = [c for c in top if level_rank.get(c.level or "resolvable", 0) == best_level]
    return max(top, key=lambda c: c.parsed)


def _explain(advice: Advice, chosen: Candidate, coverage: Any, security_data: bool) -> None:
    risk = chosen.risk or {}
    advice.reasons.append(f"{chosen.version}: verification level {chosen.level}; risk {risk.get('band')}"
                          + (f" (score {risk['score']})" if risk.get("score") is not None else ""))
    if advice.policy == "newest-safe":
        advice.reasons.append("policy newest-safe: lowest risk band, then strongest verification, then newest version")
    else:
        advice.reasons.append("policy least-change: the smallest upgrade that fixes known vulnerabilities, else the newest patch of the installed minor")
    if chosen.breaking is not None:
        b = chosen.breaking
        advice.reasons.append(f"BREAK {advice.installed} -> {chosen.version}: {b['confirmed']} confirmed, {b['possible']} possible breaking finding(s) "
                              f"over {b['apis_checked']} used API(s)")
        if b["confirmed"] or b["possible"]:
            advice.migration_actions.append(f"fix the {b['confirmed'] + b['possible']} breaking finding(s) BREAK reports "
                                            f"(finding ids: {', '.join(chosen.break_findings[:10])})")
        if b["unresolved_references"] or b["unknown"]:
            advice.unresolved.append(f"{b['unresolved_references']} unresolved reference(s) and {b['unknown']} undecidable API(s) were not assessed")
    else:
        advice.unresolved.append("BREAK did not run for this version: API compatibility is unknown")
    if chosen.declared_excludes:
        advice.migration_actions.append(f"change the project's requirement {advice.distribution}{', '.join(chosen.declared_excludes)} "
                                        f"to allow {chosen.version} (samanta fix can propose it)")
    for item in chosen.unsatisfied:
        advice.migration_actions.append(f"{chosen.version} requires {item}: upgrade that dependency too")
    if not security_data:
        advice.unresolved.append("no advisory data: security of the candidate was not checked")
    if chosen.level != "replayed":
        advice.unresolved.append("no recording of this version: behaviour is not verified (record, upgrade in a test environment, then samanta regression)")
    if coverage is not None and advice.distribution in getattr(coverage, "dependencies", {}):
        metrics = coverage.dependencies[advice.distribution].metrics()
        if metrics.get("static_only"):
            advice.unresolved.append(f"{metrics['static_only']} used API(s) of {advice.distribution} were never observed in recordings")
    if advice.not_evaluated:
        advice.unresolved.append(f"{len(advice.not_evaluated)} other eligible release(s) were not evaluated with BREAK")
    advice.unresolved.append("SAMANTA does not run the project's tests: 'tested' is never claimed")


def _recommendation_finding(advice: Advice, chosen: Candidate) -> Finding:
    evidence = [Evidence("heuristic", f"ADVISOR policy {advice.policy}", "; ".join(advice.reasons[:3]),
                         {"level": chosen.level, "risk": chosen.risk})]
    if chosen.breaking is not None:
        evidence.append(Evidence("release-snapshot", f"BREAK {advice.installed} -> {chosen.version}",
                                 f"{chosen.breaking['confirmed']} confirmed / {chosen.breaking['possible']} possible breaking finding(s)",
                                 dict(chosen.breaking)))
    return Finding(
        ENGINE, UPGRADE_RECOMMENDED, CONFIRMED, INFO, advice.distribution, f"{advice.distribution}=={chosen.version}",
        f"{advice.distribution} {advice.installed} -> {chosen.version}: {chosen.level} (risk {(chosen.risk or {}).get('band')}); "
        "not verified as safe: see unresolved",
        evidence, limitations=list(advice.unresolved),
        data={"installed": advice.installed, "recommended": chosen.version, "level": chosen.level, "risk": chosen.risk,
              "migration_actions": advice.migration_actions, "alternatives": [c.version for c in advice.alternatives]},
    )


__all__ = ["CODES", "LEVELS", "POLICIES", "Advice", "AdviceReport", "Candidate", "advise"]
