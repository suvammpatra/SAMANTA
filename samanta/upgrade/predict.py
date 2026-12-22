"""PREDICT: labelled estimates of what an upgrade may involve beyond what was verified.

Every output is a finding with certainty ``estimate``. Estimates are never
counted with confirmed or possible findings (RISK lists them as predictions
and adds no points). Each states its basis and the rule that produced it:

* ``estimate-version-jump``: semantic-version distance (major / minor / patch)
  and the number of releases crossed. Basis: the semantic-versioning
  convention, which not every project follows;
* ``estimate-unassessed-usage``: the share of the project's references to the
  dependency that BREAK could not assess (unresolved references and
  ``unknown`` findings): breaking changes there would go undetected;
* ``estimate-unverified-behaviour``: used APIs no recording observed (COVERAGE
  ``STATIC_ONLY``), and how many of them have API changes: their behaviour
  after the upgrade has no evidence;
* ``estimate-migration-effort``: call sites and files with confirmed or
  possible BREAK findings, bucketed (none / small <= 5 sites / medium <= 20 /
  large);
* ``estimate-transitive-impact``: installed packages that depend on the
  dependency, whose behaviour may change with it (not analysed);
* ``estimate-api-churn`` (with release history): how many of the recent
  releases changed APIs the project uses. Past churn is a weak predictor of
  future churn, and is labelled so.

Nothing here is AI-generated: every estimate is a deterministic rule over
the evidence other engines produced.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.evidence import ESTIMATE, INFO, LOW, MEDIUM, Evidence, Finding, sort_findings

ENGINE = "predict"

VERSION_JUMP = "estimate-version-jump"
UNASSESSED_USAGE = "estimate-unassessed-usage"
UNVERIFIED_BEHAVIOUR = "estimate-unverified-behaviour"
MIGRATION_EFFORT = "estimate-migration-effort"
TRANSITIVE_IMPACT = "estimate-transitive-impact"
API_CHURN = "estimate-api-churn"
CODES = (VERSION_JUMP, UNASSESSED_USAGE, UNVERIFIED_BEHAVIOUR, MIGRATION_EFFORT, TRANSITIVE_IMPACT, API_CHURN)

EFFORT_BUCKETS = ((0, "none"), (5, "small"), (20, "medium"))


@dataclass
class PredictReport:
    distribution: str
    from_version: str | None
    to_version: str | None
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "predict",
            "samanta_version": __version__,
            "schema_version": 1,
            "distribution": self.distribution,
            "from": self.from_version,
            "to": self.to_version,
            "estimates": {f.code: f.data.get("value") for f in self.findings},
            "findings": [f.to_dict() for f in self.findings],
            "notes": self.notes,
            "disclaimer": "estimates, not verified results: each states its basis and rule",
        }


def _estimate(code: str, severity: str, name: str, message: str, basis: str, rule: str, value: Any, source: str = "SAMANTA rule",
              limitations: Iterable[str] = ()) -> Finding:
    return Finding(ENGINE, code, ESTIMATE, severity, name, name, message, [Evidence("heuristic", source, f"{basis} (rule: {rule})")],
                   limitations=list(limitations), data={"value": value, "basis": basis, "rule": rule})


def predict_upgrade(
    distribution: str,
    *,
    from_version: str | None = None,
    to_version: str | None = None,
    breaking: Any = None,
    coverage: Any = None,
    graph: Any = None,
    history: Any = None,
    window: int = 0,
    apis: Iterable[str] = (),
) -> PredictReport:
    """Estimates for upgrading ``distribution`` from ``from_version`` to ``to_version``.

    ``breaking``: the BREAK report (or its document) for that upgrade;
    ``coverage``: a COVERAGE report; ``graph``: the dependency graph;
    ``history`` with ``window > 0``: measure API churn over that many recent
    releases up to ``to_version`` (reads one snapshot per release) for the
    APIs in ``apis`` (the project's usage) plus those BREAK reported on.
    """
    name = canonicalize_name(distribution)
    doc = breaking.to_dict() if hasattr(breaking, "to_dict") else breaking
    if doc is not None:
        from_version = from_version or doc["from"]["version"]
        to_version = to_version or doc["to"]["version"]
    report = PredictReport(name, from_version, to_version)
    _version_jump(report, history)
    used = sorted(set(apis) | {f["subject"] for f in (doc or {}).get("findings", [])})
    if doc is not None:
        _unassessed(report, doc)
        _effort(report, doc)
    else:
        report.notes.append("no BREAK result: unassessed usage and migration effort were not estimated")
    if coverage is not None:
        _behaviour(report, coverage, doc)
    if graph is not None:
        _transitive(report, graph)
    if history is not None and window > 0 and doc is not None:
        _churn(report, history, doc, window, used)
    report.findings = sort_findings(report.findings)
    return report


def _version_jump(report: PredictReport, history: Any) -> None:
    try:
        old, new = Version(report.from_version or ""), Version(report.to_version or "")
    except InvalidVersion:
        report.notes.append("versions are not PEP 440: no version-jump estimate")
        return
    kind = "major" if new.major != old.major else "minor" if new.minor != old.minor else "patch"
    crossed = None
    if history is not None:
        from samanta.analyzers.releases import ReleaseError

        try:
            crossed = sum(1 for r in history.releases(report.distribution) if old < r.version <= new and not r.yanked and not r.version.is_prerelease)
        except ReleaseError as exc:
            report.notes.append(f"release count not available: {exc}")
    severity = MEDIUM if kind == "major" else LOW if kind == "minor" else INFO
    report.findings.append(_estimate(
        VERSION_JUMP, severity, report.distribution,
        f"{report.distribution} {old} -> {new} is a {kind} upgrade" + (f" crossing {crossed} release(s)" if crossed is not None else ""),
        "semantic versioning reserves breaking changes for major releases; many projects do not follow it strictly",
        "major -> medium, minor -> low, patch -> info", {"kind": kind, "releases_crossed": crossed},
    ))


def _unassessed(report: PredictReport, doc: dict[str, Any]) -> None:
    unresolved = doc["unassessed"]["unresolved_references"]
    unknown = sum(1 for f in doc["findings"] if f["certainty"] == "unknown")
    checked = doc["summary"]["apis_checked"]
    total = checked + unresolved
    if total == 0 or (unresolved + unknown) == 0:
        return
    share = round((unresolved + unknown) / total, 2)
    report.findings.append(_estimate(
        UNASSESSED_USAGE, MEDIUM if share >= 0.25 else LOW, report.distribution,
        f"{unresolved} unresolved reference(s) and {unknown} undecidable API(s) out of {total}: breaking changes there are not detected",
        "BREAK only checks usage it can resolve; the rest of the usage is as likely to be affected as the checked part",
        "share >= 25% -> medium, otherwise low", {"unresolved_references": unresolved, "unknown_findings": unknown, "share": share},
    ))


def _effort(report: PredictReport, doc: dict[str, Any]) -> None:
    affected = [f for f in doc["findings"] if f["certainty"] in ("confirmed", "possible") and f["severity"] in ("high", "medium")]
    sites = {(loc["file"], loc["line"]) for f in affected for loc in f["locations"]}
    files = {file for file, _ in sites}
    bucket = next((label for limit, label in EFFORT_BUCKETS if len(sites) <= limit), "large")
    severity = {"none": INFO, "small": LOW, "medium": MEDIUM, "large": MEDIUM}[bucket]
    report.findings.append(_estimate(
        MIGRATION_EFFORT, severity, report.distribution,
        f"migration effort: {bucket} ({len(sites)} call site(s) in {len(files)} file(s) with breaking findings)",
        "the count of source locations with confirmed or possible breaking findings; indirect uses and behaviour changes are not counted",
        "0 sites -> none, <= 5 -> small, <= 20 -> medium, more -> large",
        {"bucket": bucket, "sites": len(sites), "files": sorted(files)[:50], "findings": len(affected)},
    ))


def _behaviour(report: PredictReport, coverage: Any, doc: dict[str, Any] | None) -> None:
    dep = coverage.dependencies.get(report.distribution) if hasattr(coverage, "dependencies") else None
    if dep is None:
        return
    static_only = [a.api for a in dep.apis if a.classification == "STATIC_ONLY"]
    used = [a.api for a in dep.apis if a.classification in ("STATIC_ONLY", "STATIC_AND_DYNAMIC")]
    if not used:
        return
    changed = {f["subject"] for f in (doc or {}).get("findings", []) if f["code"] != "api-added"}
    unobserved_changed = sorted(set(static_only) & changed)
    share = round(len(static_only) / len(used), 2)
    if not static_only:
        return
    severity = MEDIUM if unobserved_changed else LOW if share > 0.5 else INFO
    report.findings.append(_estimate(
        UNVERIFIED_BEHAVIOUR, severity, report.distribution,
        f"{len(static_only)} of {len(used)} used API(s) were never observed in recordings"
        + (f", {len(unobserved_changed)} of them with API changes" if unobserved_changed else "") + ": their behaviour after the upgrade has no evidence",
        "only recorded calls can show behaviour changes (REGRESSION); unobserved APIs are unverified, not safe",
        "unobserved APIs with API changes -> medium; more than half unobserved -> low; otherwise info",
        {"unobserved": len(static_only), "used": len(used), "share": share, "unobserved_with_changes": unobserved_changed[:50]},
    ))


def _transitive(report: PredictReport, graph: Any) -> None:
    dependents = [d for d in graph.dependents(report.distribution, transitive=False) if d != "<project>"]
    if not dependents:
        return
    report.findings.append(_estimate(
        TRANSITIVE_IMPACT, LOW, report.distribution,
        f"{len(dependents)} installed package(s) depend on {report.distribution} ({', '.join(dependents[:5])}{', ...' if len(dependents) > 5 else ''}): "
        "their behaviour may change with it",
        "packages built on a dependency are exposed to its changes; their own use of it is not analysed",
        "any direct dependent -> low", {"dependents": dependents},
    ))


def _churn(report: PredictReport, history: Any, doc: dict[str, Any], window: int, used: list[str]) -> None:
    from samanta.analyzers.api_diff import compare_name
    from samanta.analyzers.breaking import _roots
    from samanta.analyzers.releases import ReleaseError

    try:
        target = Version(report.to_version or "")
        releases = [r for r in history.releases(report.distribution) if r.version <= target and not r.yanked and not r.version.is_prerelease
                    and r.best_file() is not None]
    except (ReleaseError, InvalidVersion) as exc:
        report.notes.append(f"API churn not measured: {exc}")
        return
    recent = releases[-(window + 1):]
    if len(recent) < 2 or not used:
        report.notes.append("API churn not measured: fewer than two releases in the window, or no used API")
        return
    roots = tuple(doc.get("import_names") or _roots(report.distribution, None))
    changed_in, measured = [], 0
    previous = None
    for release in recent:
        try:
            index = history.snapshot(report.distribution, release, roots).index()
        except ReleaseError as exc:
            report.notes.append(f"API churn: {report.distribution} {release.version} skipped ({exc})")
            previous = None
            continue
        if previous is not None:
            measured += 1
            changes = [compare_name(previous[1], index, api) for api in used]
            if any(change is not None and change.kind != "added" for change in changes):
                changed_in.append(str(release.version))
        previous = (release, index)
    if measured == 0:
        return
    report.findings.append(_estimate(
        API_CHURN, MEDIUM if len(changed_in) * 2 > measured else LOW if changed_in else INFO, report.distribution,
        f"{len(changed_in)} of the last {measured} release(s) changed APIs this project uses" + (f" ({', '.join(changed_in[-5:])})" if changed_in else ""),
        "past churn of the used APIs; a weak predictor of future releases", "more than half -> medium, any -> low, none -> info",
        {"releases_measured": measured, "releases_with_changes": changed_in, "apis": len(used)},
        source=f"{report.distribution} release history",
    ))


__all__ = ["CODES", "PredictReport", "predict_upgrade"]
