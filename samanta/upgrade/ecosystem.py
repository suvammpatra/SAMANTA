"""ECOSYSTEM: how the project's dependencies relate to each other and to their release streams.

Three kinds of information, each labelled with its source and age:

* **concentration** (from the dependency graph, offline): how many packages
  depend on each distribution, directly and transitively; distributions
  shared by several parents; the dependencies most of the project's direct
  dependencies rely on;
* **release activity** (from release listings: the index's JSON API or the
  cache): number of releases, latest release and its upload date, releases
  in the last 365 days, how many releases the installed version is behind.
  These are counts and dates. SAMANTA does not turn them into a maintenance
  or health score;
* **upgrade constraints** for target versions (``DIST==V``): which parents'
  requirements exclude the target (``upgrade-blocked``), whether the
  project's own declared constraint does (``declared-constraint-excludes``,
  fixable by AUTO-FIX), whether the target's ``Requires-Python`` excludes the
  running interpreter, and which of the target's own requirements the
  installed environment does not meet (``requirement-unsatisfied``). Also,
  without targets, requirements that exclude a dependency's newest release
  (``version-capped``).

SAMANTA does not run a resolver: a requirement the installed environment
does not meet means "may require changes to", not "cannot be installed".
"""

from __future__ import annotations

import os
import platform
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.evidence import CONFIRMED, HIGH, LOW, MEDIUM, POSSIBLE, Evidence, Finding, sort_findings

ENGINE = "ecosystem"
PROJECT = "<project>"

UPGRADE_BLOCKED = "upgrade-blocked"
DECLARED_CONSTRAINT_EXCLUDES = "declared-constraint-excludes"
PYTHON_INCOMPATIBLE = "python-incompatible"
REQUIREMENT_UNSATISFIED = "requirement-unsatisfied"
VERSION_CAPPED = "version-capped"
CODES = (UPGRADE_BLOCKED, DECLARED_CONSTRAINT_EXCLUDES, PYTHON_INCOMPATIBLE, REQUIREMENT_UNSATISFIED, VERSION_CAPPED)

LIMITATIONS = [
    "release activity is counts and dates from the index; it is not a maintenance or health score",
    "SAMANTA does not resolve dependencies: an unmet requirement of a target means it may require other changes",
    "upload dates are only known for releases listed by an index (not for local --find-links directories)",
]


@dataclass
class Activity:
    distribution: str
    installed: str | None
    releases: int
    latest: str | None
    latest_uploaded: str | None
    first_uploaded: str | None
    releases_last_365_days: int | None
    days_since_latest: int | None
    behind: int | None  # stable releases newer than the installed one
    source: str
    fetched: str | None

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class EcosystemReport:
    project_dir: Path
    project_name: str | None
    concentration: list[dict[str, Any]] = field(default_factory=list)
    shared: dict[str, list[str]] = field(default_factory=dict)
    common_transitive: list[dict[str, Any]] = field(default_factory=list)
    activity: dict[str, Activity] = field(default_factory=dict)
    targets: list[dict[str, Any]] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "ecosystem",
            "samanta_version": __version__,
            "schema_version": 1,
            "project": {"dir": str(self.project_dir), "name": self.project_name},
            "concentration": self.concentration,
            "shared": self.shared,
            "common_transitive": self.common_transitive,
            "activity": [a.to_dict() for _, a in sorted(self.activity.items())],
            "targets": self.targets,
            "findings": [f.to_dict() for f in self.findings],
            "limitations": LIMITATIONS,
            "notes": self.notes,
        }


def parse_target(text: str) -> tuple[str, str]:
    """``DIST==VERSION`` -> (canonical name, version)."""
    name, sep, version = text.partition("==")
    if not sep or not name.strip() or not version.strip():
        raise ValueError(f"target {text!r} must be DIST==VERSION")
    try:
        Version(version.strip())
    except InvalidVersion as exc:
        raise ValueError(f"target {text!r}: {version.strip()!r} is not a valid version") from exc
    return canonicalize_name(name.strip()), version.strip()


def analyze_ecosystem(
    project_dir: str | os.PathLike[str],
    *,
    graph: Any = None,
    surface: Any = None,
    history: Any = None,
    targets: Iterable[str | tuple[str, str]] = (),
    activity: bool = True,
    packages: Sequence[str] | None = None,
    python_version: str | None = None,
    now: float | None = None,
) -> EcosystemReport:
    """Concentration (always), release activity (when ``history`` is given and ``activity``), target constraints.

    ``history`` is a :class:`~samanta.analyzers.releases.ReleaseHistory`; with
    ``offline=True`` only cached listings are used. ``packages`` limits the
    activity lookup (default: the direct dependencies). Target requirement
    checks read the target release's metadata from its archive (one download
    per target unless cached).
    """
    from samanta.analyzers.graph import build_graph

    root = Path(project_dir).resolve()
    if graph is None:
        graph = build_graph(root, surface=surface)
    report = EcosystemReport(root, graph.project_name)
    now = time.time() if now is None else now
    _concentration(report, graph)
    names = sorted({canonicalize_name(p) for p in packages}) if packages is not None else sorted(n for n, node in graph.nodes.items() if node.direct)
    listings: dict[str, list[Any]] = {}
    if history is not None and activity:
        for name in names:
            releases = _listing(report, history, name)
            if releases is not None and not releases:
                report.notes.append(f"{name}: no releases in {history.source.label}; its release activity is unknown")
            elif releases is not None:
                listings[name] = releases
                report.activity[name] = _activity(name, releases, graph, history, now)
        _capped(report, graph, listings)
    for item in targets:
        name, version = parse_target(item) if isinstance(item, str) else (canonicalize_name(item[0]), item[1])
        _target(report, graph, history, name, version, python_version or platform.python_version(), listings)
    report.findings = sort_findings(report.findings)
    return report


def _concentration(report: EcosystemReport, graph: Any) -> None:
    direct = sorted(n for n, node in graph.nodes.items() if node.direct)
    rows = []
    for name in sorted(graph.nodes):
        parents = sorted({e.parent for e in graph.in_edges(name)})
        dependents = [d for d in graph.dependents(name) if d != PROJECT]
        reached_by = [d for d in direct if d != name and name in graph.dependencies(d)]
        rows.append({"distribution": name, "direct": graph.nodes[name].direct, "parents": len(parents),
                     "transitive_dependents": len(dependents), "required_by_direct": len(reached_by)})
    rows.sort(key=lambda r: (-r["transitive_dependents"], -r["parents"], r["distribution"]))
    report.concentration = rows
    report.shared = graph.shared()
    if direct:
        report.common_transitive = [
            {"distribution": r["distribution"], "required_by_direct": r["required_by_direct"], "of_direct": len(direct)}
            for r in rows if not graph.nodes[r["distribution"]].direct and r["required_by_direct"] >= 2
        ][:20]


def _listing(report: EcosystemReport, history: Any, name: str) -> list[Any] | None:
    from samanta.analyzers.releases import ReleaseError

    try:
        return history.releases(name)
    except ReleaseError as exc:
        report.notes.append(f"release list of {name} unavailable: {exc}")
        return None


def _parse_time(text: str | None) -> float | None:
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)).timestamp()


def _activity(name: str, releases: list[Any], graph: Any, history: Any, now: float) -> Activity:
    stable = [r for r in releases if not r.yanked and not r.version.is_prerelease]
    installed = graph.nodes[name].installed_version if name in graph.nodes else None
    behind = None
    if installed:
        try:
            current = Version(installed)
            behind = sum(1 for r in stable if r.version > current)
        except InvalidVersion:
            behind = None
    dated = sorted((t, r) for r in stable if (t := _parse_time(r.uploaded)) is not None)
    latest = max(stable, key=lambda r: r.version) if stable else None
    latest_time = _parse_time(latest.uploaded) if latest is not None else None
    fetched = None
    if history.cache is not None:
        when = history.cache.listing_fetched(history.source.key, name)
        fetched = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when)) if when else None
    return Activity(
        distribution=name, installed=installed, releases=len(stable), latest=str(latest.version) if latest else None,
        latest_uploaded=latest.uploaded if latest else None, first_uploaded=dated[0][1].uploaded if dated else None,
        releases_last_365_days=sum(1 for t, _ in dated if now - t <= 365 * 86400) if dated else None,
        days_since_latest=int((now - latest_time) // 86400) if latest_time is not None else None,
        behind=behind, source=history.source.label, fetched=fetched,
    )


def _capped(report: EcosystemReport, graph: Any, listings: dict[str, list[Any]]) -> None:
    """Requirements that exclude a dependency's newest stable release."""
    for name, releases in sorted(listings.items()):
        stable = [r for r in releases if not r.yanked and not r.version.is_prerelease]
        if not stable:
            continue
        newest = str(max(stable, key=lambda r: r.version).version)
        allowed, violated = graph.allowed(name, newest)
        if allowed is False:
            for edge in violated:
                report.findings.append(Finding(
                    ENGINE, VERSION_CAPPED, CONFIRMED, LOW, name, f"{edge.parent}->{name}",
                    f"{name}'s newest release {newest} is excluded by {_who(edge.parent)}'s requirement {name}{edge.specifier}",
                    [Evidence("graph", edge.source or edge.relation, f"{edge.parent} requires {name}{edge.specifier}"),
                     Evidence("release-snapshot", "release list", f"newest stable release of {name}: {newest}")],
                    data={"parent": edge.parent, "specifier": edge.specifier, "newest": newest, "relation": edge.relation},
                ))


def _who(parent: str) -> str:
    return "the project" if parent == PROJECT else parent


def _target(report: EcosystemReport, graph: Any, history: Any, name: str, version: str, python: str, listings: dict[str, list[Any]]) -> None:
    from samanta.analyzers.releases import ReleaseError

    entry: dict[str, Any] = {"distribution": name, "version": version, "installed": graph.nodes[name].installed_version if name in graph.nodes else None,
                             "blocked_by": [], "declared_excludes": [], "requires_python": None, "unsatisfied": [], "requirements_known": False}
    report.targets.append(entry)
    _, violated = graph.allowed(name, version)
    for edge in violated:
        if edge.parent == PROJECT:
            entry["declared_excludes"].append(edge.specifier)
            report.findings.append(Finding(
                ENGINE, DECLARED_CONSTRAINT_EXCLUDES, CONFIRMED, MEDIUM, name, f"{name}=={version}",
                f"the project's own requirement {name}{edge.specifier} ({edge.group or edge.source}) excludes {version}",
                [Evidence("graph", edge.source or "project dependencies", f"declared: {name}{edge.specifier}")],
                data={"specifier": edge.specifier, "group": edge.group, "source": edge.source, "target": version},
            ))
        else:
            entry["blocked_by"].append(f"{edge.parent} requires {name}{edge.specifier}")
            report.findings.append(Finding(
                ENGINE, UPGRADE_BLOCKED, CONFIRMED, HIGH, name, f"{name}=={version}",
                f"{edge.parent} {graph.nodes[edge.parent].installed_version if edge.parent in graph.nodes else ''} requires {name}{edge.specifier}, "
                f"which excludes {version}",
                [Evidence("graph", edge.source or edge.relation, f"{edge.parent} requires {name}{edge.specifier} ({edge.relation})")],
                limitations=["a newer release of the requiring package may allow it (not checked here)"],
                data={"parent": edge.parent, "specifier": edge.specifier, "target": version},
            ))
    if history is None:
        report.notes.append(f"{name}=={version}: no release data source; its Requires-Python and requirements were not checked")
        return
    release = None
    releases = listings.get(name)
    if releases is None:
        try:
            releases = history.releases(name)
        except ReleaseError as exc:
            report.notes.append(f"{name}=={version}: release list unavailable ({exc})")
            return
    release = next((r for r in releases if str(r.version) == version or r.version == Version(version)), None)
    if release is None:
        report.notes.append(f"{name}=={version} is not in the release list")
        return
    requires_python = release.requires_python
    snapshot = None
    try:
        from samanta.analyzers.breaking import _roots

        snapshot = history.snapshot(name, release, _roots(name, None))
        requires_python = requires_python or snapshot.requires_python
    except ReleaseError as exc:
        report.notes.append(f"{name}=={version}: archive not readable ({exc}); its requirements were not checked")
    entry["requires_python"] = requires_python
    if requires_python:
        try:
            excluded = not SpecifierSet(requires_python).contains(Version(python), prereleases=True)
        except (InvalidSpecifier, InvalidVersion):
            excluded = False
            report.notes.append(f"{name}=={version}: Requires-Python {requires_python!r} could not be parsed")
        if excluded:
            report.findings.append(Finding(
                ENGINE, PYTHON_INCOMPATIBLE, CONFIRMED, HIGH, name, f"{name}=={version}",
                f"{name} {version} requires Python {requires_python}; this interpreter is {python}",
                [Evidence("release-snapshot", f"{name} {version}", f"Requires-Python: {requires_python}")],
                data={"requires_python": requires_python, "python": python, "target": version},
            ))
    if snapshot is None or snapshot.requires_dist is None:
        if snapshot is not None:
            report.notes.append(f"{name}=={version}: requirements are not declared statically in {snapshot.filename}")
        return
    entry["requirements_known"] = True
    environment = {"python_version": ".".join(python.split(".")[:2]), "python_full_version": python}
    for text in snapshot.requires_dist:
        try:
            req = Requirement(text)
        except InvalidRequirement:
            report.notes.append(f"{name}=={version}: unparsable requirement {text!r}")
            continue
        if req.marker is not None:
            try:
                if not req.marker.evaluate(environment | {"extra": ""}):
                    continue
            except ValueError as exc:  # packaging's UndefinedEnvironmentName is a ValueError
                report.notes.append(f"{name}=={version}: marker of {text!r} not evaluated ({exc.__class__.__name__})")
                continue
        child = canonicalize_name(req.name)
        node = graph.nodes.get(child)
        installed = node.installed_version if node is not None else None
        if installed is None or not str(req.specifier):
            continue
        try:
            ok = req.specifier.contains(Version(installed), prereleases=True)
        except InvalidVersion:
            continue
        if not ok:
            entry["unsatisfied"].append(f"{child}{req.specifier} (installed {installed})")
            report.findings.append(Finding(
                ENGINE, REQUIREMENT_UNSATISFIED, POSSIBLE, MEDIUM, name, f"{name}=={version}->{child}",
                f"{name} {version} requires {child}{req.specifier}; installed: {installed}: upgrading may require changing {child} too",
                [Evidence("release-snapshot", snapshot.filename, f"Requires-Dist: {text}"),
                 Evidence("graph", "installed environment", f"{child} {installed} is installed")],
                limitations=["only this requirement is checked; whether a compatible set exists is up to the resolver (pip, uv)"],
                data={"requirement": text, "child": child, "installed": installed, "target": version},
            ))


__all__ = [
    "CODES",
    "Activity",
    "EcosystemReport",
    "analyze_ecosystem",
    "parse_target",
]
