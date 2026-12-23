"""The ``upgrade`` pipeline: every engine for one dependency upgrade, in one evidence-linked report.

Order, as run: analyze (SURFACE + tapes, GRAPH) -> recommend a target if
none is given (ADVISOR) -> detect (BREAK) -> measure (COVERAGE) -> assess
(SECURITY for the baseline and the target version, ECOSYSTEM for the
target, CHANGE-MAP on request, REGRESSION when recordings are given,
PREDICT) -> score (RISK) -> fix (AUTO-FIX plan; never applied here).

The baseline is ``from_version`` when given, else the installed version.

The result states the target's verification level, as ADVISOR defines it,
and lists every finding once, with stable ids. Network access happens only
in the release history (index or cache) and the advisory store (OSV or
cache); with ``offline=True`` neither contacts the network.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.evidence import Finding, count_by, sort_findings
from samanta.upgrade.regression import pins


class UpgradeError(ValueError):
    """The pipeline could not run (no release data, unknown version, nothing installed)."""


@dataclass
class UpgradePlan:
    project_dir: Path
    distribution: str
    installed: str | None
    target: str | None
    level: str | None = None
    stages: dict[str, Any] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    risk: dict[str, Any] | None = None
    fix_plan: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)
    reports: dict[str, Any] = field(default_factory=dict)  # stage reports (Python objects), not serialized

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "upgrade",
            "samanta_version": __version__,
            "schema_version": 1,
            "project": {"dir": str(self.project_dir)},
            "distribution": self.distribution,
            "installed": self.installed,
            "target": self.target,
            "verification_level": self.level,
            "risk": self.risk,
            "stages": self.stages,
            "summary": {"findings": len(self.findings), "by_engine": _by_engine(self.findings),
                        "certainty": count_by(self.findings, "certainty"), "severity": count_by(self.findings, "severity")},
            "findings": [f.to_dict() for f in self.findings],
            "fix_plan": self.fix_plan,
            "notes": self.notes,
            "disclaimer": "a verification level states which evidence exists; it is never a guarantee that the upgrade is safe",
        }


def _by_engine(findings: list[Finding]) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in findings:
        out[f.engine] = out.get(f.engine, 0) + 1
    return dict(sorted(out.items()))


def plan_upgrade(
    project_dir: str | os.PathLike[str],
    distribution: str,
    *,
    to_version: str | None = None,
    from_version: str | None = None,
    history: Any = None,
    store: Any = None,
    tapes: Iterable[Any] = (),
    baseline: Any = None,
    candidate: Any = None,
    changes: bool = False,
    history_window: int = 0,
    risk_policy: Any = None,
    risk_overrides: Any = None,
    advisor_policy: str = "newest-safe",
    offline: bool = False,
    plan_fixes_too: bool = True,
    exclude: Sequence[str] = (),
    python_version: str | None = None,
) -> UpgradePlan:
    """Run the pipeline for ``distribution`` (to ``to_version``, or ADVISOR's recommendation).

    ``history``: a ReleaseHistory (required). ``store``: an AdvisoryStore
    (optional; without it security is reported as not assessed).
    ``baseline``/``candidate``: tapes for REGRESSION. ``changes``: also run
    CHANGE-MAP. ``history_window``: PREDICT's API-churn window.
    """
    from samanta.analyzers.api_surface import analyze_surface
    from samanta.analyzers.breaking import BreakError, analyze_break
    from samanta.analyzers.graph import build_graph
    from samanta.upgrade.advisor import advise
    from samanta.upgrade.change_map import analyze_changes
    from samanta.upgrade.coverage import analyze_coverage
    from samanta.upgrade.ecosystem import analyze_ecosystem
    from samanta.upgrade.fix import plan_fixes
    from samanta.upgrade.predict import predict_upgrade
    from samanta.upgrade.regression import analyze_regression
    from samanta.upgrade.risk import assess_risk
    from samanta.upgrade.security import analyze_security

    if history is None:
        raise UpgradeError("the upgrade pipeline needs release data (an index, --find-links or the cache)")
    root = Path(project_dir).resolve()
    name = canonicalize_name(distribution)
    tape_list = list(tapes)
    surface = analyze_surface(root, exclude=exclude, tapes=tape_list)
    graph = build_graph(root, surface=surface)
    node = graph.nodes.get(name)
    installed = from_version or (node.installed_version if node is not None else None)
    if installed is None:
        raise UpgradeError(f"{name} is not installed; pass --from VERSION")
    plan = UpgradePlan(root, name, installed, to_version)
    findings: list[Finding] = []
    stages = plan.stages
    stages["surface"] = {"files": surface.files_analyzed, "apis": len(surface.dependencies[name].apis) if name in surface.dependencies else 0,
                         "tapes": len(tape_list)}
    stages["graph"] = {k: v for k, v in graph.stats().items() if k in ("nodes", "direct", "transitive", "cycles")}

    if plan.target is None:
        advice = advise(root, [name], graph=graph, surface=surface, history=history, store=store, policy=advisor_policy,
                        python_version=python_version, risk_policy=risk_policy, exclude=exclude,
                        from_versions={name: installed})
        entry = advice.advice[name]
        stages["advisor"] = entry.to_dict()
        findings += advice.findings
        if entry.recommended is None:
            plan.notes += ["no target: ADVISOR recommends no version (pass --to to assess a specific one)",
                           *(entry.reasons or ["ADVISOR found no candidate"])]
            plan.findings = sort_findings(_unique(findings))
            return plan
        plan.target = entry.recommended.version
        plan.notes.append(f"target {plan.target} chosen by ADVISOR ({advisor_policy})")

    try:
        breaking = analyze_break(root, name, from_version=installed, to_version=plan.target, history=history, surface=surface, remap=True,
                                 exclude=exclude, tapes=tape_list)
    except BreakError as exc:
        raise UpgradeError(str(exc)) from exc
    plan.reports["break"] = breaking
    findings += breaking.findings
    stages["break"] = breaking.to_dict()["summary"] | {"unresolved_references": breaking.unresolved_references}

    coverage = analyze_coverage(root, surface=surface, graph=graph, breaks=[breaking])
    plan.reports["coverage"] = coverage
    findings += [f for f in coverage.findings if f.distribution == name]
    if name in coverage.dependencies:
        stages["coverage"] = coverage.dependencies[name].metrics()

    security_now = security_target = None
    current_vulns: list[Finding] = []
    dims = {"constraints", "api"}
    if store is not None:
        # The baseline side (from_version or installed) is the current state; the target side is the upgrade's risk,
        # whichever of them happens to be installed.
        security_now = analyze_security(root, graph=graph, surface=surface, packages=[name], versions={name: installed}, store=store,
                                        offline=offline, candidate=False)
        security_target = analyze_security(root, graph=graph, surface=surface, packages=[name], versions={name: plan.target}, store=store,
                                           offline=True, candidate=True)
        plan.reports["security"] = security_now
        current_vulns = [f for f in security_now.findings if f.code == "vulnerable-dependency"]
        remaining = [f for f in security_target.findings if f.code == "vulnerable-dependency"]
        findings += remaining  # vulnerabilities of the target: part of the upgrade's risk
        installed_ids = {f.data["advisory"] for f in current_vulns}
        target_ids = {f.data["advisory"] for f in remaining}
        stages["security"] = {
            "installed_vulnerabilities": sorted(installed_ids),
            "target_vulnerabilities": sorted(target_ids),
            "fixed_by_upgrade": sorted(installed_ids - target_ids),
            "data": security_now.packages[name].to_dict() if name in security_now.packages else None,
        }
        if name in security_now.packages and security_now.packages[name].source is not None:
            dims.add("security")
    else:
        stages["security"] = None
        plan.notes.append("security was not assessed: no advisory store")

    ecosystem = analyze_ecosystem(root, graph=graph, history=history, targets=[(name, plan.target)], packages=[name],
                                  python_version=python_version)
    plan.reports["ecosystem"] = ecosystem
    findings += ecosystem.findings
    stages["ecosystem"] = {"target": ecosystem.targets[0] if ecosystem.targets else None,
                           "activity": ecosystem.activity[name].to_dict() if name in ecosystem.activity else None}

    if changes:
        try:
            change_map = analyze_changes(root, name, from_version=installed, to_version=plan.target, history=history, surface=surface,
                                         break_findings=breaking.findings, exclude=exclude, python_version=python_version)
        except BreakError as exc:
            plan.notes.append(f"CHANGE-MAP could not run: {exc}")
        else:
            plan.reports["changes"] = change_map
            findings += change_map.findings
            stages["changes"] = change_map.to_dict()["summary"] | {"timeline": change_map.timeline()}

    regression = None
    if baseline is not None and candidate is not None:
        regression = analyze_regression(root, baseline, candidate=candidate, breaks=[breaking], surface=surface)
        plan.reports["regression"] = regression
        findings += [f for f in regression.findings if f.distribution == name]
        stages["regression"] = regression.to_dict()["summary"]
        if regression.compared_by_distribution.get(name):
            dims.add("behaviour")

    prediction = predict_upgrade(name, breaking=breaking, coverage=coverage, graph=graph, history=history, window=history_window,
                                 apis=list(surface.dependencies[name].apis) if name in surface.dependencies else [])
    plan.reports["predict"] = prediction
    findings += prediction.findings
    stages["predict"] = prediction.to_dict()["estimates"]

    unique = _unique(findings)
    risk = assess_risk([*unique, *current_vulns], assessed={name: dims}, policy=risk_policy, overrides=risk_overrides,
                       targets={name: {"from": installed, "to": plan.target}})
    plan.reports["risk"] = risk
    plan.risk = risk.dependencies[name].to_dict()
    # The installed version's vulnerabilities motivate the upgrade; RISK lists them as the current state, not as the target's risk.
    unique = _unique([*unique, *risk.findings, *current_vulns])

    plan.level = _level(plan, breaking, ecosystem, security_target, regression)
    if plan_fixes_too:
        fix_plan = plan_fixes(root, break_reports=[breaking], history=history, upgrades={name: plan.target})
        plan.reports["fix"] = fix_plan
        summary = fix_plan.to_dict()
        plan.fix_plan = {"id": fix_plan.id, **summary["summary"], "fixes": [{k: f[k] for k in ("id", "kind", "title", "status")} for f in summary["fixes"]],
                         "manual": summary["manual"]}
    plan.findings = sort_findings(unique)
    return plan


def _unique(findings: Iterable[Finding]) -> list[Finding]:
    seen, out = set(), []
    for f in findings:
        if f.id not in seen:
            seen.add(f.id)
            out.append(f)
    return out


def _level(plan: UpgradePlan, breaking: Any, ecosystem: Any, security_target: Any, regression: Any) -> str | None:
    """The verification level ADVISOR would give the target (resolvable / api-compatible / replayed), or None when not resolvable."""
    target_findings = [f for f in ecosystem.findings if f.code in ("upgrade-blocked", "python-incompatible")]
    if target_findings:
        plan.notes.append("the target is not resolvable: " + "; ".join(f.message for f in target_findings[:3]))
        return None
    if security_target is not None and any(f.code == "vulnerable-dependency" for f in security_target.findings):
        plan.notes.append("the target is affected by a known vulnerability")
        return None
    level = "resolvable"
    if not breaking.breaking:
        level = "api-compatible"
        if regression is not None and regression.compared_by_distribution.get(plan.distribution) and not any(
            f.distribution == plan.distribution and f.data.get("explanation") == "unexplained" and f.severity in ("high", "medium")
            for f in regression.findings
        ):
            target = Version(plan.target or "0")
            if any(target == _pin(c.get("candidate", ""), plan.distribution) for c in regression.package_changes):
                level = "replayed"
    return level


def _pin(text: str, name: str) -> Version | None:
    for dist, version in pins(text):
        if canonicalize_name(dist) == name:
            try:
                return Version(version)
            except InvalidVersion:
                return None
    return None


__all__ = ["UpgradeError", "UpgradePlan", "plan_upgrade"]
