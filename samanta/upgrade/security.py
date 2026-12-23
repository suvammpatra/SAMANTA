"""SECURITY: known vulnerabilities in the project's dependencies, with how far the project is exposed.

For every installed distribution in the dependency graph (or the ones
asked for), SECURITY evaluates the stored OSV advisories against the
installed version and reports one finding per vulnerability (aliases
merged). Each finding states its **exposure**, the strongest level the
evidence supports:

1. ``version-affected``: the installed version is in the advisory's affected
   range. Nothing more is known about how the project uses it.
2. ``imported``: the project's own source imports the distribution.
3. ``api-referenced``: the advisory names affected functions and the
   project's source refers to one of them (SURFACE resolved it).
4. ``runtime-observed``: a recording (tape) shows the project calling an
   affected function: that code path ran. This is reachability of the
   function, not proof of exploitability.

When the advisory names no functions, function-level reachability is
``unknown``; SECURITY never infers it. A distribution with no advisory data
(offline and never fetched, or a fetch that failed) is reported as
unknown, never as "no vulnerabilities". No package code is downloaded or
executed: only advisory metadata is read.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.analyzers.advisories import (
    ADVISORY_TTL_SECONDS,
    OSV_API,
    Advisory,
    AdvisoryError,
    AdvisoryStore,
    Post,
    Verdict,
    evaluate,
    group_aliases,
)
from samanta.evidence import CONFIRMED, LOW, MEDIUM, POSSIBLE, UNKNOWN, Evidence, Finding, Location, count_by, sort_findings

ENGINE = "security"
PROJECT = "<project>"

VULNERABLE = "vulnerable-dependency"
DATA_UNAVAILABLE = "advisory-data-unavailable"
CODES = (VULNERABLE, DATA_UNAVAILABLE)

VERSION_AFFECTED = "version-affected"
IMPORTED = "imported"
API_REFERENCED = "api-referenced"
RUNTIME_OBSERVED = "runtime-observed"
EXPOSURES = (VERSION_AFFECTED, IMPORTED, API_REFERENCED, RUNTIME_OBSERVED)
FAIL_LEVELS = ("version-affected", "imported", "api-referenced", "runtime-observed", "never")

LIMITATIONS = [
    "advisories describe affected version ranges; most do not name the affected functions, so function-level reachability is usually unknown",
    "runtime-observed means an affected function ran in a recording, not that the vulnerability is exploitable in this project",
    "a distribution without advisory data is unknown, not safe; advisory databases also lag disclosure",
    "vendored copies and native libraries bundled inside wheels are not covered by PyPI advisories",
]


@dataclass
class PackageCheck:
    """Which data the check of one distribution used."""

    distribution: str
    version: str | None
    source: str | None = None  # where its advisories came from; None = no data
    fetched: float | None = None  # unix time
    advisories: int = 0  # records known for the distribution (all versions)
    vulnerable: int = 0  # vulnerabilities (alias groups) affecting ``version``
    problems: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "distribution": self.distribution, "version": self.version, "source": self.source,
            "fetched": _iso(self.fetched), "age_hours": None if self.fetched is None else round((time.time() - self.fetched) / 3600, 1),
            "advisories": self.advisories, "vulnerable": self.vulnerable, "problems": self.problems,
        }


def _iso(when: float | None) -> str | None:
    return None if when is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))


@dataclass
class SecurityReport:
    project_dir: Path
    project_name: str | None
    store: str | None
    offline: bool
    packages: dict[str, PackageCheck] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def unchecked(self) -> list[str]:
        return sorted(n for n, p in self.packages.items() if p.source is None)

    def fails(self, level: str = "version-affected") -> bool:
        if level == "never":
            return False
        rank = EXPOSURES.index(level)
        return any(f.code == VULNERABLE and EXPOSURES.index(f.data.get("exposure", VERSION_AFFECTED)) >= rank for f in self.findings)

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        vulns = [f for f in self.findings if f.code == VULNERABLE]
        return {
            "kind": "security",
            "samanta_version": __version__,
            "schema_version": 1,
            "project": {"dir": str(self.project_dir), "name": self.project_name},
            "store": self.store,
            "offline": self.offline,
            "summary": {
                "packages_checked": sum(1 for p in self.packages.values() if p.source is not None),
                "packages_without_data": self.unchecked,
                "vulnerabilities": len(vulns),
                "by_exposure": {e: sum(1 for f in vulns if f.data.get("exposure") == e) for e in EXPOSURES},
                "severity": count_by(vulns, "severity"),
            },
            "packages": [p.to_dict() for _, p in sorted(self.packages.items())],
            "findings": [f.to_dict() for f in self.findings],
            "limitations": LIMITATIONS,
            "notes": self.notes,
        }


def analyze_security(
    project_dir: str | os.PathLike[str],
    *,
    graph: Any = None,
    surface: Any = None,
    tapes: Iterable[Any] = (),
    packages: Sequence[str] | None = None,
    versions: dict[str, str] | None = None,
    store: AdvisoryStore | None = None,
    cache_dir: str | os.PathLike[str] | None = None,
    offline: bool = False,
    refresh: bool = False,
    import_paths: Sequence[str | os.PathLike[str]] = (),
    post: Post | None = None,
    api: str = OSV_API,
    exclude: Sequence[str] = (),
    candidate: bool | None = None,
) -> SecurityReport:
    """Check the installed dependencies (or ``packages``) against OSV advisories.

    ``versions`` overrides the version checked per distribution (to evaluate
    a candidate upgrade). ``candidate`` says whether the checked versions are
    upgrade candidates: ``True``, ``False``, or ``None`` (default) for "when
    the version differs from the installed one". A candidate's vulnerability
    findings get their own subject (``ADVISORY@VERSION``) and
    ``data.candidate = True``; other findings carry no ``candidate`` key. A distribution outside the project's graph is checked at its
    installed version (from its metadata). Advisories come from the local store; unless
    ``offline``, packages whose data is missing or older than a day are
    fetched from OSV first. ``import_paths`` are OSV exports imported into the
    store before the check.
    """
    from samanta.analyzers.api_surface import analyze_surface
    from samanta.analyzers.graph import build_graph

    root = Path(project_dir).resolve()
    tape_list = list(tapes)
    if surface is None:
        surface = analyze_surface(root, tapes=tape_list, exclude=exclude)
    if graph is None:
        graph = build_graph(root, surface=surface)
    owns = store is None
    store = store or AdvisoryStore(cache_dir)
    report = SecurityReport(root, graph.project_name or surface.project_name, str(store.path), offline)
    try:
        for path in import_paths:
            try:
                result = store.import_osv(path)
            except (AdvisoryError, OSError) as exc:
                report.notes.append(f"advisory import from {path} failed: {exc}")
                continue
            report.notes.append(f"imported {result.stored} advisories for {len(result.packages)} packages from {path}"
                                + (f" ({result.skipped} records skipped)" if result.skipped else ""))
        versions = {canonicalize_name(k): v for k, v in (versions or {}).items()}
        if packages is None:
            names = sorted(n for n, node in graph.nodes.items() if node.installed_version)
        else:
            names = sorted({canonicalize_name(p) for p in packages})
        for name in names:
            node = graph.nodes.get(name)
            installed = node.installed_version if node is not None else _installed_version(name)
            version = versions.get(name) or installed
            check = PackageCheck(name, version)
            report.packages[name] = check
            if version is None:
                check.problems.append("not installed and no version given: nothing to check")
                continue
            _ensure_data(store, check, offline, refresh, post, api)
            if check.source is None:
                continue
            advisories = store.for_package(name)
            check.advisories = len(advisories)
            found = _check(name, version, advisories, check, graph, surface)
            if candidate if candidate is not None else version != installed:
                # A candidate version, not the installed one: a separate finding (its own id), so the installed
                # version's vulnerabilities and a target's are never confused.
                found = [replace(f, subject=f"{f.subject}@{version}", data={**f.data, "candidate": True}) if f.code == VULNERABLE else f
                         for f in found]
            report.findings += found
        if report.unchecked:
            report.findings.append(_unavailable(report))
        report.notes.extend(store.problems)
    finally:
        if owns:
            store.close()
    report.findings = sort_findings(report.findings)
    return report


def _ensure_data(store: AdvisoryStore, check: PackageCheck, offline: bool, refresh: bool, post: Post | None, api: str) -> None:
    known = store.fetched(check.distribution)
    too_old = known is None or time.time() - known[1] > ADVISORY_TTL_SECONDS
    stale = too_old or refresh
    if stale and not offline:
        try:
            store.refresh(check.distribution, post, api)
            known = store.fetched(check.distribution)
        except AdvisoryError as exc:
            check.problems.append(f"advisory fetch failed: {exc}" + ("; using the stored data" if known else ""))
    elif too_old and known is not None:  # offline: say so only when the data is past its freshness window
        check.problems.append(f"advisory data is {round((time.time() - known[1]) / 3600)} hours old (offline: not refreshed)")
    if known is not None:
        check.source, check.fetched = known[0], known[1]


def _unavailable(report: SecurityReport) -> Finding:
    names = report.unchecked
    reasons = sorted({p for n in names for p in report.packages[n].problems})
    return Finding(
        ENGINE, DATA_UNAVAILABLE, UNKNOWN, LOW, PROJECT, "advisory data",
        f"no advisory data for {len(names)} distribution(s): {', '.join(names[:10])}{' ...' if len(names) > 10 else ''}; "
        "their vulnerability status is unknown",
        [Evidence("advisory", report.store or "advisory store", "the store has no fetched or imported data for these distributions",
                  {"distributions": names})],
        limitations=reasons[:5] or ["run without --offline, or import an OSV export with --import-advisories PATH"],
        data={"distributions": names},
    )


def _installed_version(name: str) -> str | None:
    """The installed version of a distribution the graph does not hold (metadata only; nothing is imported)."""
    from importlib import metadata

    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _check(name: str, version: str, advisories: list[Advisory], check: PackageCheck, graph: Any, surface: Any) -> list[Finding]:
    findings = []
    usage = surface.dependencies.get(name)
    imports: list[Location] | None = None  # depends only on the dependency: computed once, on the first affected group
    for group in group_aliases(advisories):
        verdicts = [(adv, evaluate(adv, name, version)) for adv in group if not adv.withdrawn]
        if not verdicts:
            continue
        affected = [(adv, v) for adv, v in verdicts if v.affected]
        undecided = [(adv, v) for adv, v in verdicts if v.affected is None]
        for _, verdict in verdicts:
            check.problems += [p for p in verdict.problems if p not in check.problems]
        if not affected:
            continue
        check.vulnerable += 1
        if imports is None:
            imports = _import_locations(usage)
        findings.append(_finding(name, version, group, affected, verdicts, undecided, graph, usage, imports))
    return findings


def _import_locations(usage: Any) -> list[Location]:
    if usage is None or not (usage.apis or usage.imported_in):
        return []
    locations = sorted({Location(r.file, r.line) for api in usage.apis.values() for r in api.references if r.kind == "import"},
                       key=lambda loc: (loc.file, loc.line))
    return locations or [Location(f, 1) for f in sorted(usage.imported_in)][:20]


def _finding(name: str, version: str, group: list[Advisory], affected: list[tuple[Advisory, Verdict]],
             verdicts: list[tuple[Advisory, Verdict]], undecided: list[tuple[Advisory, Verdict]], graph: Any, usage: Any,
             imports: list[Location]) -> Finding:
    primary = group[0]
    ids = sorted({i for adv in group for i in adv.ids} - {primary.id})
    fixed_sets = {tuple(v.fixed) for _, v in affected}
    fixed = sorted({f for _, v in affected for f in v.fixed}, key=_version_key)
    limitations: list[str] = []
    conflict = len(affected) != len(verdicts) or len(fixed_sets) > 1 or any(v.problems for _, v in affected)
    if len(affected) != len(verdicts):
        limitations.append(f"the merged records disagree: {', '.join(a.id for a, _ in affected)} affect {version}, "
                           f"{', '.join(a.id for a, v in verdicts if not v.affected)} do not")
    if len(fixed_sets) > 1:
        limitations.append("the merged records name different fixed versions: " + "; ".join(f"{a.id}: {', '.join(v.fixed) or 'none'}" for a, v in affected))
    limitations += [p for _, v in affected for p in v.problems]
    if undecided:
        limitations.append(f"{', '.join(a.id for a, _ in undecided)} could not be evaluated")

    node = graph.nodes.get(name)
    relation = "direct" if node is not None and node.direct else "transitive" if node is not None else "undeclared"
    functions = sorted({f for adv in group for e in adv.entries(name) for f in e.functions})
    exposure, locations, matched, observed = VERSION_AFFECTED, [], [], 0
    if usage is not None and (usage.apis or usage.imported_in):
        exposure = IMPORTED
        locations = list(imports)
    if functions and usage is not None:
        for api in usage.apis.values():
            names = {api.name, api.canonical} - {None}
            if names & set(functions):
                matched.append(api.name)
                observed += api.observed
        if matched:
            exposure = RUNTIME_OBSERVED if observed else API_REFERENCED
            locations = sorted({Location(r.file, r.line) for api in usage.apis.values() if api.name in matched for r in api.references},
                               key=lambda loc: (loc.file, loc.line)) or locations
    reachability = "unknown" if not functions else ("observed" if observed else "referenced" if matched else "not referenced")
    if functions and not matched:
        limitations.append("the affected functions were not found in the project's resolved usage; unresolved references or indirect "
                           "calls (through other libraries) may still reach them")
    if not functions:
        limitations.append("the advisory names no affected functions: whether the project reaches the vulnerable code is unknown")

    severity = next((adv.severity for adv in group if adv.severity), None)
    basis = next((f"{adv.id}: {adv.severity_basis}" for adv in group if adv.severity), "no severity in the advisory")
    if severity is None:
        severity = MEDIUM
        limitations.append("the advisory gives no severity; medium is used for ordering only")
    if severity == "info":
        severity = LOW
    remediation = _remediation(name, version, fixed, graph)
    evidence = [
        Evidence("advisory", f"{adv.id} ({adv.source}{', modified ' + adv.modified if adv.modified else ''})",
                 f"{name} {version} is in the affected range{' (' + v.by + ')' if v.by else ''}" + (f"; fixed in {', '.join(v.fixed)}" if v.fixed else "; no fixed version published"),
                 {"advisory": adv.id, "fixed": v.fixed, "last_affected": v.last_affected})
        for adv, v in affected
    ]
    evidence.append(Evidence("graph", "dependency graph", f"{name} {version} is a {relation} dependency"
                             + (f" (via {' -> '.join(graph.paths(name)[0])})" if relation == "transitive" and graph.paths(name) else ""),
                             {"relation": relation}))
    if matched:
        evidence.append(Evidence("static-usage" if not observed else "tape", "project source" if not observed else "recorded calls",
                                 f"the project uses {', '.join(sorted(matched))}, named by the advisory as affected"
                                 + (f"; called {observed} time(s) in tapes" if observed else ""), {"functions": sorted(matched)}))
    summary = next((adv.summary for adv in group if adv.summary), "")
    message = f"{name} {version} is affected by {primary.id}" + (f" ({', '.join(a for a in ids if a.startswith('CVE-'))[:60]})" if any(a.startswith("CVE-") for a in ids) else "")
    message += f": {summary}" if summary else ""
    message += f"; exposure: {exposure}"
    return Finding(
        ENGINE, VULNERABLE, POSSIBLE if conflict else CONFIRMED, severity, name, primary.id, message, evidence, locations[:50], limitations,
        data={
            "advisory": primary.id, "aliases": ids, "installed": version, "fixed_versions": fixed, "exposure": exposure,
            "reachability": reachability, "relation": relation, "affected_functions": functions[:50], "matched_functions": sorted(matched),
            "observed_calls": observed, "severity_basis": basis, "published": primary.published, "modified": primary.modified,
            "remediation": remediation, "references": primary.references[:5],
        },
    )


def _version_key(text: str) -> tuple[int, Any]:
    try:
        return 0, Version(text)
    except InvalidVersion:
        return 1, text


def _remediation(name: str, version: str, fixed: list[str], graph: Any) -> dict[str, Any]:
    """The smallest fixed version above the installed one, and whether the graph's constraints allow it."""
    try:
        current = Version(version)
    except InvalidVersion:
        return {"action": "manual", "reason": f"{version!r} is not a PEP 440 version"}
    later = [f for f in fixed if _version_key(f)[0] == 0 and Version(f) > current]
    if not later:
        return {"action": "none-available", "reason": "no fixed version above the installed one is published in the advisory"}
    target = later[0]
    allowed, violated = graph.allowed(name, target)
    out: dict[str, Any] = {"action": "upgrade", "to": f">={target}"}
    if allowed is False:
        out["blocked_by"] = [f"{e.parent} requires {name}{e.specifier}" for e in violated]
    return out


def vulnerable_versions(store: AdvisoryStore, name: str, versions: Iterable[str]) -> dict[str, list[str]]:
    """For ADVISOR: advisory ids (alias groups, primary id) affecting each version of ``name``, from the store only."""
    groups = group_aliases(store.for_package(name))
    out: dict[str, list[str]] = {}
    for version in versions:
        hits = []
        for group in groups:
            if any(evaluate(adv, name, version).affected for adv in group if not adv.withdrawn):
                hits.append(group[0].id)
        out[version] = hits
    return out


__all__ = [
    "API_REFERENCED",
    "CODES",
    "DATA_UNAVAILABLE",
    "EXPOSURES",
    "FAIL_LEVELS",
    "IMPORTED",
    "RUNTIME_OBSERVED",
    "VERSION_AFFECTED",
    "VULNERABLE",
    "PackageCheck",
    "SecurityReport",
    "analyze_security",
    "vulnerable_versions",
]
