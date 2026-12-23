"""COVERAGE: which dependency APIs the project uses, statically and at run time.

This is *dependency API coverage*, not test coverage. For every dependency,
each API the project is known to use is classified by the evidence for it:

* ``STATIC_AND_DYNAMIC``: referenced in the source (SURFACE) and observed in a
  recording (RECORD tapes);
* ``STATIC_ONLY``: referenced in the source, never observed in the given tapes;
* ``DYNAMIC_ONLY``: observed at run time, not found by static analysis
  (dynamic access, an unresolved receiver, code outside the analysed paths);
* ``UNRESOLVED``: a reference to the dependency that static analysis could
  not name (``getattr(mod, name)``, an untyped receiver). These are reference
  *sites*, not APIs, and are counted separately.

Definitions, per dependency (S = set of statically named APIs, D = set of
observed APIs; both are sets of dotted API names):

* identified APIs = ``|S ∪ D|``
* observed share of static = ``|S ∩ D| / |S|`` (None when ``S`` is empty):
  how much of the statically known usage the recordings exercised;
* static share of observed = ``|S ∩ D| / |D|`` (None when ``D`` is empty): how
  much of the run-time usage static analysis also found;
* resolution rate = named references / (named references + unresolved
  references), SURFACE's coverage figure.

"Not observed" means "not observed in these tapes", never "unused" or "dead
code": recordings only see what the recorded runs executed, and RECORD does
not see operators, properties, compiled-class methods or references taken
before recording started.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from collections.abc import Iterable

from packaging.utils import canonicalize_name

from samanta.analyzers.api_surface import SurfaceReport, analyze_surface
from samanta.evidence import CONFIRMED, MEDIUM, Evidence, Finding, Location, sort_findings

ENGINE = "coverage"

STATIC_AND_DYNAMIC = "STATIC_AND_DYNAMIC"
STATIC_ONLY = "STATIC_ONLY"
DYNAMIC_ONLY = "DYNAMIC_ONLY"
UNRESOLVED = "UNRESOLVED"
CLASSES = (STATIC_AND_DYNAMIC, STATIC_ONLY, DYNAMIC_ONLY, UNRESOLVED)

AFFECTED_UNOBSERVED = "affected-api-unobserved"

LIMITATIONS = [
    "observed means observed in the given tapes; an API that was not observed may still be used",
    "RECORD does not see operators, properties, methods of compiled classes or references taken before recording started",
    "static analysis cannot name dynamic access (getattr with computed names, untyped receivers): counted as UNRESOLVED",
]


def _ratio(part: int, whole: int) -> float | None:
    return None if whole == 0 else round(part / whole, 4)


@dataclass
class ApiCoverage:
    api: str
    classification: str
    kind: str
    static_references: int
    observed_calls: int
    locations: list[str] = field(default_factory=list)
    breaking: list[dict[str, str]] = field(default_factory=list)  # BREAK findings on this API: {id, code, certainty}

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "api": self.api,
            "class": self.classification,
            "kind": self.kind,
            "static_references": self.static_references,
            "observed_calls": self.observed_calls,
            "locations": self.locations,
        }
        if self.breaking:
            data["breaking"] = self.breaking
        return data


@dataclass
class DependencyCoverage:
    distribution: str
    installed_version: str | None
    relation: str | None  # "direct", "transitive" or "undeclared" from the dependency graph; None without a graph
    apis: list[ApiCoverage] = field(default_factory=list)
    unresolved: list[dict[str, Any]] = field(default_factory=list)
    named_references: int = 0

    def count(self, classification: str) -> int:
        if classification == UNRESOLVED:
            return len(self.unresolved)
        return sum(1 for a in self.apis if a.classification == classification)

    def metrics(self) -> dict[str, Any]:
        both = self.count(STATIC_AND_DYNAMIC)
        static = both + self.count(STATIC_ONLY)
        dynamic = both + self.count(DYNAMIC_ONLY)
        affected = [a for a in self.apis if a.breaking]
        return {
            "identified_apis": len(self.apis),
            "static_apis": static,
            "dynamic_apis": dynamic,
            "both": both,
            "static_only": self.count(STATIC_ONLY),
            "dynamic_only": self.count(DYNAMIC_ONLY),
            "unresolved_references": len(self.unresolved),
            "observed_share_of_static": _ratio(both, static),
            "static_share_of_observed": _ratio(both, dynamic),
            "resolution_rate": _ratio(self.named_references, self.named_references + len(self.unresolved)),
            "affected_apis": len(affected),
            "affected_observed": sum(1 for a in affected if a.observed_calls),
            "affected_unobserved": sum(1 for a in affected if not a.observed_calls),
        }

    def to_dict(self, classification: str | None = None) -> dict[str, Any]:
        apis = [a for a in self.apis if classification in (None, a.classification)]
        data: dict[str, Any] = {
            "distribution": self.distribution,
            "installed_version": self.installed_version,
            "relation": self.relation,
            "metrics": self.metrics(),
            "apis": [a.to_dict() for a in apis] if classification != UNRESOLVED else [],
        }
        if classification in (None, UNRESOLVED):
            data["unresolved"] = self.unresolved
        return data


@dataclass
class CoverageReport:
    project_dir: Path
    project_name: str | None
    tapes: list[str] = field(default_factory=list)
    dependencies: dict[str, DependencyCoverage] = field(default_factory=dict)
    breaks: list[dict[str, str]] = field(default_factory=list)  # {distribution, from, to}
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def totals(self) -> dict[str, Any]:
        """Sums over dependencies (API sets of different distributions are disjoint), ratios recomputed."""
        keys = ("identified_apis", "static_apis", "dynamic_apis", "both", "static_only", "dynamic_only", "unresolved_references",
                "affected_apis", "affected_observed", "affected_unobserved")
        metrics = [d.metrics() for d in self.dependencies.values()]
        totals: dict[str, Any] = {key: sum(m[key] for m in metrics) for key in keys}
        named = sum(d.named_references for d in self.dependencies.values())
        totals["observed_share_of_static"] = _ratio(totals["both"], totals["static_apis"])
        totals["static_share_of_observed"] = _ratio(totals["both"], totals["dynamic_apis"])
        totals["resolution_rate"] = _ratio(named, named + totals["unresolved_references"])
        return totals

    def to_dict(self, distribution: str | None = None, classification: str | None = None) -> dict[str, Any]:
        from samanta import __version__

        names = [canonicalize_name(distribution)] if distribution else sorted(self.dependencies)
        return {
            "kind": "coverage",
            "samanta_version": __version__,
            "schema_version": 1,
            "project": {"dir": str(self.project_dir), "name": self.project_name},
            "tapes": self.tapes,
            "breaks": self.breaks,
            "totals": self.totals(),
            "dependencies": [self.dependencies[n].to_dict(classification) for n in names if n in self.dependencies],
            "findings": [f.to_dict() for f in self.findings],
            "limitations": LIMITATIONS,
            "notes": self.notes,
        }


def analyze_coverage(
    project_dir: str | os.PathLike[str],
    *,
    tapes: Iterable[Any] = (),
    surface: SurfaceReport | None = None,
    graph: Any = None,
    breaks: Iterable[Any] = (),
    paths: Any = (),
    exclude: Any = (),
) -> CoverageReport:
    """Classify the project's dependency API usage by static and dynamic evidence.

    ``tapes`` are :class:`~samanta.storage.tape.Tape` objects (ignored when a
    ``surface`` that already merged tapes is given). ``graph`` (a
    :class:`~samanta.analyzers.graph.DependencyGraph`) adds direct/transitive
    information; ``breaks`` (:class:`~samanta.analyzers.breaking.BreakReport`
    objects or their ``to_dict()`` documents) mark the APIs with breaking
    findings, so affected-but-unobserved APIs become visible.
    """
    tapes = list(tapes)
    if surface is None:
        surface = analyze_surface(project_dir, paths=paths, exclude=exclude, tapes=tapes)
    report = CoverageReport(project_dir=surface.project_dir, project_name=surface.project_name, tapes=list(surface.tapes))
    report.notes.extend(surface.notes)  # dropped or duplicate tapes, dynamic imports, unreadable dependency files: all limit coverage
    if not report.tapes:
        report.notes.append("no tapes: every API is STATIC_ONLY; record a run (samanta record) to observe usage")
    for name, usage in sorted(surface.dependencies.items()):
        node = graph.nodes.get(name) if graph is not None else None
        dep = DependencyCoverage(
            distribution=name,
            installed_version=usage.installed_version,
            relation=None if graph is None else "undeclared" if node is None else "direct" if node.direct else "transitive",
            named_references=usage.named_references,
        )
        for api in sorted(usage.apis.values(), key=lambda a: a.name):
            static, dynamic = bool(api.references), api.observed > 0
            if not static and not dynamic:
                continue
            classification = STATIC_AND_DYNAMIC if static and dynamic else STATIC_ONLY if static else DYNAMIC_ONLY
            dep.apis.append(ApiCoverage(
                api.name, classification, api.kind, len(api.references), api.observed,
                sorted({f"{r.file}:{r.line}" for r in api.references}, key=_location_key),
            ))
        dep.unresolved = [{"expression": u.expression, "reason": u.reason, "location": f"{u.file}:{u.line}"} for u in usage.unresolved]
        report.dependencies[name] = dep
    for item in breaks:
        _attach_break(report, item)
    if report.tapes:
        report.findings = sort_findings(_findings(report))
    else:
        affected = sum(1 for dep in report.dependencies.values() for api in dep.apis if api.breaking)
        if affected:  # without recordings "not observed" is true of every API: one note, not one finding each
            report.notes.append(f"{affected} API(s) with breaking findings cannot be checked against recordings: no tapes")
    return report


def _location_key(text: str) -> tuple[str, int]:
    file, _, line = text.rpartition(":")
    return file, int(line) if line.isdigit() else 0


def _attach_break(report: CoverageReport, item: Any) -> None:
    data = item.to_dict() if hasattr(item, "to_dict") else item
    if not isinstance(data, dict) or data.get("kind") != "break":
        raise ValueError("breaks must be BREAK reports or their JSON documents (kind 'break')")
    name = canonicalize_name(str(data["distribution"]))
    report.breaks.append({"distribution": name, "from": data["from"]["version"], "to": data["to"]["version"]})
    dep = report.dependencies.get(name)
    by_api = {a.api: a for a in dep.apis} if dep else {}
    for finding in data.get("findings", []):
        if finding.get("severity") == "info":
            continue
        target = by_api.get(finding["subject"])
        if target is None:
            report.notes.append(f"BREAK finding {finding['id']} on {finding['subject']} has no matching API in the coverage map")
            continue
        target.breaking.append({"id": finding["id"], "code": finding["code"], "certainty": finding["certainty"]})


def _findings(report: CoverageReport) -> list[Finding]:
    findings = []
    for dep in report.dependencies.values():
        for api in dep.apis:
            if not api.breaking or api.observed_calls:
                continue
            codes = ", ".join(sorted({b["code"] for b in api.breaking}))
            findings.append(Finding(
                ENGINE, AFFECTED_UNOBSERVED, CONFIRMED, MEDIUM, dep.distribution, api.api,
                f"{api.api} has breaking findings ({codes}) and was not observed in {len(report.tapes)} tape(s): no recording exercises it",
                [Evidence("static-usage", "project source", f"{api.api} is referenced {api.static_references} time(s)"),
                 Evidence("tape", ", ".join(Path(t).name for t in report.tapes) or "no tapes", f"0 recorded calls to {api.api}")],
                [Location(*_split(loc)) for loc in api.locations[:20]],
                ["not observed in these tapes does not mean unused"],
            ))
    return findings


def _split(location: str) -> tuple[str, int]:
    file, line = _location_key(location)
    return file, line


__all__ = [
    "AFFECTED_UNOBSERVED",
    "CLASSES",
    "DYNAMIC_ONLY",
    "STATIC_AND_DYNAMIC",
    "STATIC_ONLY",
    "UNRESOLVED",
    "ApiCoverage",
    "CoverageReport",
    "DependencyCoverage",
    "analyze_coverage",
]
