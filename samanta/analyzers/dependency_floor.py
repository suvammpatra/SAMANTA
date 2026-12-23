"""FLOOR: are the declared minimum versions consistent with the APIs the project uses?

For every declared dependency the project imports:

1. SURFACE (:mod:`samanta.analyzers.api_surface`) lists the dependency's
   APIs the project names, with the shape of every call (positional count,
   keyword names).
2. Each API that resolves in the installed version is a *requirement*: the
   name must exist, and every call must bind to its signature.
3. Releases are listed (PyPI JSON API, or a local directory) and the
   requirements are checked against static snapshots of old releases
   (:mod:`samanta.analyzers.releases`), with a binary search for the
   earliest release where all of them hold. The binary search assumes an
   API, once added, stays until the installed version; the declared floor
   and the release just below the inferred floor are always checked
   directly, so the verdict rests on observed evidence at those releases.
4. The declared constraint's lowest admitted release is compared with the
   inferred floor.

Statuses:

``VERIFIED``
    every API use is analysable and the declared floor is exactly the
    earliest release that provides them all.
``TOO_LOW``
    at the declared floor at least one used API is missing, or a call does
    not fit its signature (evidence: the API, the version, the reason).
``OVER_TIGHT``
    every API use is analysable, and an older release than the declared
    floor already provides them all. Only API availability is considered:
    a higher floor may still be justified by bug fixes or behaviour.
``PARTIALLY_ANALYZABLE``
    the declared floor provides every API that could be analysed, but some
    uses could not be (unresolved references, dynamic names, compiled
    modules), so the floor cannot be confirmed.
``UNKNOWN``
    nothing could be established (no release information, no analysable API).

Nothing here imports or runs the dependency's code.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.analyzers.api_index import FOUND, MISSING, ApiIndex, call_compatibility
from samanta.analyzers.api_surface import DEPENDENCY_FILE_NOTE, ApiUsage, DependencySurface, SurfaceReport, analyze_surface
from samanta.analyzers.dependency import RUNTIME
from samanta.analyzers.releases import (
    DEFAULT_INDEX_URL,
    ApiCache,
    LocalDirectory,
    PyPIIndex,
    Release,
    ReleaseError,
    ReleaseHistory,
)

VERIFIED = "VERIFIED"
TOO_LOW = "TOO_LOW"
OVER_TIGHT = "OVER_TIGHT"
PARTIALLY_ANALYZABLE = "PARTIALLY_ANALYZABLE"
UNKNOWN = "UNKNOWN"
STATUSES = (VERIFIED, TOO_LOW, OVER_TIGHT, PARTIALLY_ANALYZABLE, UNKNOWN)

PRESENT = "present"
ABSENT = "missing"
SIGNATURE = "signature"
UNSURE = "unknown"

_LOWER_BOUND_OPERATORS = (">=", ">", "==", "~=", "===")


# ---------------------------------------------------------------------------
# Requirements
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CallShape:
    positional: int
    keywords: tuple[str, ...]
    star_args: bool
    location: str


@dataclass
class ApiRequirement:
    """One API the project uses, and what each inspected release says about it."""

    name: str
    kind: str
    canonical: str | None
    locations: list[str]
    calls: list[CallShape] = field(default_factory=list)
    analyzable: bool = True
    reason: str | None = None  # why it is not analysable
    member: bool = False  # an attribute of a class (method, property, attribute)
    member_variable: bool = False
    observations: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    introduced: str | None = None
    introduced_evidence: str | None = None

    def check(self, index: ApiIndex) -> tuple[str, str | None]:
        resolution = index.resolve(self.name)
        if resolution.status == MISSING:
            owner = self.name.rsplit(".", 1)[0]
            if self.member and index.resolve(owner).status != FOUND:
                # The class is named after the installed version's annotations; in an old release it may live elsewhere.
                # A class the project names itself is a requirement of its own and is counted there.
                return UNSURE, f"its class {owner} is not found under this name in this version (moved or renamed?)"
            if self.member_variable:
                return UNSURE, "instance attributes can be set dynamically; absence is not certain"
            return ABSENT, resolution.reason
        if resolution.status != FOUND:
            return UNSURE, resolution.reason
        for shape in self.calls:
            fits, reason = call_compatibility(index, resolution, shape.positional, shape.keywords, shape.star_args)
            if fits is False:
                return SIGNATURE, f"the call at {shape.location} does not fit: {reason}"
        return PRESENT, None

    def to_dict(self) -> dict[str, Any]:
        keywords = sorted({k for c in self.calls for k in c.keywords})
        data: dict[str, Any] = {
            "name": self.name,
            "kind": self.kind,
            "canonical": self.canonical,
            "analyzable": self.analyzable,
            "locations": self.locations,
            "keywords_used": keywords,
            "observations": {
                v: {"state": s, "detail": d} for v, (s, d) in sorted(self.observations.items(), key=lambda item: Version(item[0]))
            },
        }
        if self.reason:
            data["reason"] = self.reason
        if self.introduced:
            data["introduced"] = self.introduced
            data["introduced_evidence"] = self.introduced_evidence
        return data


def requirements_for(surface: DependencySurface) -> list[ApiRequirement]:
    requirements = []
    for api in sorted(surface.apis.values(), key=lambda a: a.name):
        requirements.append(_requirement(api, installed=surface.installed_version is not None))
    return requirements


def _requirement(api: ApiUsage, installed: bool) -> ApiRequirement:
    locations = [f"{r.file}:{r.line}" for r in api.references][:20]
    shapes: dict[tuple[int, tuple[str, ...], bool], CallShape] = {}
    for reference in api.references:
        if reference.kind == "call":
            key = (reference.positional, tuple(sorted(reference.keywords)), reference.star_args)
            shapes.setdefault(key, CallShape(key[0], key[1], key[2], f"{reference.file}:{reference.line}"))
    requirement = ApiRequirement(api.name, api.kind, api.canonical, locations, list(shapes.values()))
    requirement.member = api.kind in ("method", "property") or (api.kind == "variable" and _looks_like_member(api))
    requirement.member_variable = api.kind == "variable" and requirement.member
    if api.status == FOUND:
        return requirement
    if api.status == "not-checked" and not installed:
        return requirement  # checked against the newest release instead
    requirement.analyzable = False
    if api.status == MISSING:
        requirement.reason = f"not found in the installed version ({api.reason}); possibly created dynamically"
    else:
        requirement.reason = api.reason or f"not resolved in the installed version ({api.status})"
    return requirement


def _looks_like_member(api: ApiUsage) -> bool:
    owner = (api.canonical or "").rsplit(".", 1)[0]
    last = owner.rsplit(".", 1)[-1]
    return bool(last) and last[0].isupper()


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

@dataclass
class DependencyFloor:
    distribution: str
    specifier: str
    group: str
    installed_version: str | None
    status: str = UNKNOWN
    summary: str = ""
    declared_floor: str | None = None
    declared_floor_note: str | None = None
    inferred_floor: str | None = None
    inferred_exact: bool = False
    reference_version: str | None = None
    requirements: list[ApiRequirement] = field(default_factory=list)
    unresolved: int = 0
    unresolved_examples: list[str] = field(default_factory=list)
    binding: list[str] = field(default_factory=list)
    failing_at_declared: list[str] = field(default_factory=list)
    removals: list[dict[str, str]] = field(default_factory=list)
    versions_inspected: list[str] = field(default_factory=list)
    unusable_versions: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def analyzable(self) -> list[ApiRequirement]:
        return [r for r in self.requirements if r.analyzable]

    @property
    def coverage(self) -> float | None:
        total = len(self.requirements) + self.unresolved
        return None if total == 0 else round(len(self.analyzable) / total, 4)

    @property
    def complete(self) -> bool:
        return self.unresolved == 0 and all(r.analyzable for r in self.requirements)

    def to_dict(self) -> dict[str, Any]:
        return {
            "distribution": self.distribution,
            "status": self.status,
            "summary": self.summary,
            "declared": {"specifier": self.specifier, "group": self.group},
            "declared_floor": self.declared_floor,
            "declared_floor_note": self.declared_floor_note,
            "inferred_floor": self.inferred_floor,
            "inferred_floor_exact": self.inferred_exact,
            "installed_version": self.installed_version,
            "reference_version": self.reference_version,
            "coverage": self.coverage,
            "api_count": len(self.requirements),
            "analyzable_api_count": len(self.analyzable),
            "unresolved_references": self.unresolved,
            "unresolved_examples": self.unresolved_examples,
            "binding_apis": self.binding,
            "failing_at_declared_floor": self.failing_at_declared,
            "removals": self.removals,
            "versions_inspected": self.versions_inspected,
            "unusable_versions": self.unusable_versions,
            "apis": [r.to_dict() for r in self.requirements],
            "notes": self.notes,
        }


@dataclass
class FloorReport:
    project_dir: Path
    project_name: str | None
    source: str
    offline: bool
    cache: str | None
    dependencies: dict[str, DependencyFloor] = field(default_factory=dict)
    not_analysed: list[dict[str, str]] = field(default_factory=list)
    downloads: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    surface: SurfaceReport | None = None

    def counts(self) -> dict[str, int]:
        return {status: sum(1 for d in self.dependencies.values() if d.status == status) for status in STATUSES}

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "floor",
            "samanta_version": __version__,
            "project_dir": str(self.project_dir),
            "project_name": self.project_name,
            "release_source": self.source,
            "offline": self.offline,
            "cache": self.cache,
            "counts": self.counts(),
            "dependencies": [d.to_dict() for d in sorted(self.dependencies.values(), key=lambda d: d.distribution)],
            "not_analysed": self.not_analysed,
            "downloads": self.downloads,
            "notes": self.notes,
        }


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

def analyze_floor(
    project_dir: str | os.PathLike[str],
    *,
    history: ReleaseHistory | None = None,
    index_url: str = DEFAULT_INDEX_URL,
    find_links: str | os.PathLike[str] | None = None,
    offline: bool = False,
    refresh: bool = False,
    cache_dir: str | os.PathLike[str] | None = None,
    use_cache: bool = True,
    dependencies: Iterable[str] = (),
    paths: Sequence[str | os.PathLike[str]] = (),
    exclude: Sequence[str] = (),
    tapes: Iterable[Any] = (),
    explain: Iterable[str] = (),
    check_removals: bool = True,
) -> FloorReport:
    """Check the declared minimum versions of the project in ``project_dir``.

    Releases come from ``history`` if given; otherwise from ``find_links`` (a
    directory of wheels/sdists) or the index at ``index_url``, through the
    SQLite cache in ``cache_dir`` (default: the user cache directory).
    ``offline`` uses cached data only. ``explain`` names distributions for
    which the introduction version of every API is searched (more downloads).
    """
    surface = analyze_surface(project_dir, paths=paths, exclude=exclude, tapes=tapes)
    cache: ApiCache | None = None
    owns_cache = False
    if history is None:
        source = LocalDirectory(find_links) if find_links is not None else PyPIIndex(index_url)
        if use_cache:
            cache = ApiCache(cache_dir)
            owns_cache = True
        history = ReleaseHistory(source, cache, offline=offline, refresh=refresh)
    else:
        cache = history.cache
    report = FloorReport(
        project_dir=surface.project_dir,
        project_name=surface.project_name,
        source=history.source.label,
        offline=history.offline,
        cache=str(cache.path) if cache is not None else None,
        surface=surface,
    )
    report.notes.extend(n for n in surface.notes if n.startswith(DEPENDENCY_FILE_NOTE))
    wanted = {canonicalize_name(name) for name in dependencies}
    explained = {canonicalize_name(name) for name in explain}
    try:
        for name, dep in sorted(surface.dependencies.items()):
            if wanted and name not in wanted:
                continue
            if not dep.declared:
                report.not_analysed.append({"distribution": name, "reason": "imported but not declared: there is no floor to check"})
                continue
            declaration = next((d for d in dep.declared if d["group"] == RUNTIME), dep.declared[0])
            result = DependencyFloor(name, declaration["specifier"], declaration["group"], dep.installed_version)
            if len(dep.declared) > 1:
                others = ", ".join(f"{d['specifier'] or 'any'} ({d['group']})" for d in dep.declared if d is not declaration)
                result.notes.append(f"also declared as {others}; the {declaration['group']} declaration is checked")
            _FloorSearch(result, dep, history, explain=name in explained, check_removals=check_removals).run()
            report.dependencies[name] = result
        for item in surface.unused_declared:
            if not wanted or canonicalize_name(item["distribution"]) in wanted:
                report.not_analysed.append({"distribution": item["distribution"], "reason": f"no usage found ({item['reason']})"})
        missing = wanted - set(report.dependencies) - {canonicalize_name(i["distribution"]) for i in report.not_analysed}
        for name in sorted(missing):
            report.not_analysed.append({"distribution": name, "reason": "not used by the analysed files"})
    finally:
        report.downloads = list(history.downloads)
        if cache is not None:
            report.notes.extend(cache.problems)
        if owns_cache and cache is not None:
            cache.close()
    return report


class _FloorSearch:
    def __init__(self, result: DependencyFloor, surface: DependencySurface, history: ReleaseHistory, explain: bool, check_removals: bool) -> None:
        self.result = result
        self.surface = surface
        self.history = history
        self.explain = explain
        self.check_removals = check_removals
        self.roots = tuple(sorted(surface.import_names))
        self.evaluations: dict[Version, dict[str, tuple[str, str | None]] | None] = {}

    # -- evaluation of one release -------------------------------------------------
    def evaluate(self, release: Release) -> dict[str, tuple[str, str | None]] | None:
        if release.version in self.evaluations:
            return self.evaluations[release.version]
        try:
            snapshot = self.history.snapshot(self.result.distribution, release, self.roots)
        except ReleaseError as exc:
            self.result.unusable_versions[str(release.version)] = str(exc)
            self.evaluations[release.version] = None
            return None
        outcome: dict[str, tuple[str, str | None]] | None
        if not any(module.split(".")[0] in self.roots for module in [*snapshot.modules, *snapshot.opaque]):
            reason = f"{snapshot.filename} contains no module named {', '.join(self.roots)}"
            self.result.unusable_versions[str(release.version)] = reason
            outcome = None
        else:
            index = snapshot.index()
            outcome = {}
            for requirement in self.result.analyzable:
                state = requirement.check(index)
                outcome[requirement.name] = state
                requirement.observations[str(release.version)] = state
        self.evaluations[release.version] = outcome
        return outcome

    @staticmethod
    def state(outcome: dict[str, tuple[str, str | None]]) -> str:
        states = {state for state, _ in outcome.values()}
        if ABSENT in states or SIGNATURE in states:
            return "fail"
        if UNSURE in states:
            return "unknown"
        return "ok"

    # -- the search ----------------------------------------------------------------
    def run(self) -> None:
        result = self.result
        result.requirements = requirements_for(self.surface)
        result.unresolved = len(self.surface.unresolved)
        result.unresolved_examples = [f"{u.file}:{u.line} {u.expression}" for u in self.surface.unresolved[:5]]
        for requirement in result.requirements:
            if not requirement.analyzable:
                result.notes.append(f"{requirement.name}: not analysable ({requirement.reason})")
        try:
            spec = SpecifierSet(result.specifier)
        except InvalidSpecifier as exc:
            self.unknown(f"the declared constraint {result.specifier!r} cannot be parsed ({exc})")
            return
        if not result.analyzable:
            self.unknown("no use of this dependency could be resolved to a named API")
            return
        try:
            releases = self.history.releases(result.distribution)
        except ReleaseError as exc:
            self.unknown(f"release history unavailable: {exc}")
            return
        allow_pre = bool(spec.prereleases)
        candidates = [r for r in releases if not r.yanked and (allow_pre or not (r.version.is_prerelease or r.version.is_devrelease))]
        if not candidates:
            self.unknown("no usable release is listed")
            return

        installed = _version(result.installed_version)
        upper = [r for r in candidates if installed is None or r.version <= installed]
        if not upper:
            self.unknown(f"no listed release is at or below the installed version {installed}")
            return
        pool = list(upper)

        # The reference release: the newest one not above the installed version.
        reference = self._usable_from_top(pool)
        if reference is None:
            self.unknown("no release up to the installed version could be read")
            return
        result.reference_version = str(reference.version)
        outcome = self.evaluations[reference.version]
        assert outcome is not None
        for requirement in result.analyzable:
            state, detail = outcome[requirement.name]
            if state != PRESENT:
                requirement.analyzable = False
                requirement.reason = f"not established in the reference release {reference.version}: {state} ({detail})"
                result.notes.append(f"{requirement.name}: {requirement.reason}")
        if not result.analyzable:
            self.unknown("none of the used APIs could be established in the reference release")
            return
        if self.state(self._reevaluate(reference)) != "ok":
            self.unknown("internal inconsistency: the reference release does not satisfy the requirements")
            return

        # Binary search for the earliest release where everything holds.
        required_index = self._search(pool, lambda outcome: self.state(outcome) == "ok")
        required = pool[required_index]
        previous = pool[required_index - 1] if required_index > 0 else None
        result.inferred_floor = str(required.version)
        if previous is not None:
            before = self._reevaluate(previous)
            before_state = self.state(before)
            result.binding = sorted(name for name, (state, _) in before.items() if state != PRESENT)
            result.inferred_exact = before_state == "fail"
            for requirement in result.analyzable:
                state, detail = before.get(requirement.name, (UNSURE, None))
                if state != PRESENT:
                    requirement.introduced = str(required.version)
                    requirement.introduced_evidence = f"{state} in {previous.version} ({detail}); present in {required.version}"
            if not result.inferred_exact:
                result.notes.append(
                    f"the release below the inferred floor, {previous.version}, could not be ruled out with certainty: "
                    + "; ".join(f"{n}: {before[n][1]}" for n in result.binding if before[n][0] == UNSURE)
                )
        else:
            result.inferred_exact = True
            result.notes.append(f"every analysed API is present in the oldest readable release, {required.version}")

        if self.explain:
            self._introductions(pool)

        self._verdict(spec, candidates, required)
        if self.check_removals:
            self._removals(candidates, reference)
        result.versions_inspected = sorted((str(v) for v, o in self.evaluations.items() if o is not None), key=Version)

    def _usable_from_top(self, pool: list[Release]) -> Release | None:
        while pool:
            if self.evaluate(pool[-1]) is not None:
                return pool[-1]
            pool.pop()
        return None

    def _reevaluate(self, release: Release) -> dict[str, tuple[str, str | None]]:
        """Outcome restricted to the (current) analysable requirements."""
        outcome = self.evaluate(release) or {}
        names = {r.name for r in self.result.analyzable}
        return {name: state for name, state in outcome.items() if name in names}

    def _search(self, pool: list[Release], good: Any) -> int:
        """Index in ``pool`` of the earliest release where ``good`` holds (the last one does); drops unreadable releases."""
        lo, hi = 0, len(pool) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if self.evaluate(pool[mid]) is None:
                del pool[mid]
                hi -= 1
                continue
            if good(self._reevaluate(pool[mid])):
                hi = mid
            else:
                lo = mid + 1
        return lo

    def _introductions(self, pool: list[Release]) -> None:
        for requirement in self.result.analyzable:
            if requirement.introduced:
                continue
            index = self._search(pool, lambda outcome, name=requirement.name: outcome.get(name, (UNSURE, None))[0] == PRESENT)
            requirement.introduced = str(pool[index].version)
            if index == 0:
                requirement.introduced_evidence = f"present in the oldest readable release, {pool[0].version}"
            else:
                state, detail = self._reevaluate(pool[index - 1]).get(requirement.name, (UNSURE, None))
                requirement.introduced_evidence = f"{state} in {pool[index - 1].version} ({detail}); present in {pool[index].version}"

    def _verdict(self, spec: SpecifierSet, candidates: list[Release], required: Release) -> None:
        result = self.result
        admitted = [r for r in candidates if spec.contains(r.version, prereleases=True)]
        has_lower = any(s.operator in _LOWER_BOUND_OPERATORS for s in spec)
        if not admitted:
            self.unknown(f"no listed release satisfies {result.specifier!r}")
            return
        declared = admitted[0]
        result.declared_floor = str(declared.version)
        if not has_lower:
            result.declared_floor_note = f"no minimum declared: the oldest release, {declared.version}, is allowed"
        elif str(declared.version) not in result.specifier:
            result.declared_floor_note = f"the lowest release {result.specifier!r} allows is {declared.version}"
        outcome = self.evaluate(declared)
        if outcome is None:
            reason = result.unusable_versions.get(str(declared.version), "unreadable")
            if declared.version < required.version and result.inferred_exact:
                result.status = TOO_LOW
                result.summary = (
                    f"the declared floor {declared.version} could not be read ({reason}), but {result.binding} are missing in "
                    f"newer releases up to {required.version}; assuming APIs are not removed and re-added, it is too low"
                )
                return
            self.set(UNKNOWN, f"the declared floor {declared.version} could not be read ({reason})")
            return
        outcome = self._reevaluate(declared)
        state = self.state(outcome)
        if state == "fail":
            result.failing_at_declared = sorted(n for n, (s, _) in outcome.items() if s in (ABSENT, SIGNATURE))
            details = "; ".join(f"{n}: {outcome[n][1]}" for n in result.failing_at_declared[:3])
            self.set(TOO_LOW, f"{len(result.failing_at_declared)} used API(s) are missing or incompatible in {declared.version} ({details}); "
                     f"inferred floor {required.version}")
            return
        if state == "unknown":
            self.set(PARTIALLY_ANALYZABLE, f"some used APIs could not be established in the declared floor {declared.version}")
            return
        if declared.version < required.version:
            self.set(PARTIALLY_ANALYZABLE, f"the declared floor {declared.version} provides every analysed API although later releases do not; "
                     "the API history is not monotonic, so no single floor can be inferred")
            return
        if not result.complete:
            missing = len(result.requirements) - len(result.analyzable)
            self.set(PARTIALLY_ANALYZABLE, f"the declared floor {declared.version} provides every analysed API, but {missing} API use(s) and "
                     f"{result.unresolved} unresolved reference(s) could not be analysed")
            return
        if declared.version == required.version:
            self.set(VERIFIED, f"{declared.version} is the earliest release providing every used API")
            return
        self.set(OVER_TIGHT, f"every used API is already available in {required.version}, older than the declared floor {declared.version} "
                 "(API availability only: a higher floor may be justified by fixes or behaviour)")

    def _removals(self, candidates: list[Release], reference: Release) -> None:
        newer = [r for r in candidates if r.version > reference.version]
        if not newer:
            return
        latest = newer[-1]
        if self.evaluate(latest) is None:
            self.result.notes.append(f"the latest release {latest.version} could not be read; removals were not checked")
            return
        outcome = self._reevaluate(latest)
        if self.state(outcome) != "fail":
            return
        pool = [reference, *newer]
        index = self._search(pool, lambda o: self.state(o) == "fail")
        first = pool[index]
        failing = self._reevaluate(first)
        for name, (state, detail) in sorted(failing.items()):
            if state in (ABSENT, SIGNATURE):
                self.result.removals.append({"api": name, "removed_in": str(first.version), "state": state, "detail": detail or ""})
        if self.result.removals:
            self.result.notes.append(f"newer releases break some used APIs from {first.version} on: an upper bound (<{first.version}) may be needed")

    # -- helpers ---------------------------------------------------------------------
    def set(self, status: str, summary: str) -> None:
        self.result.status = status
        self.result.summary = summary

    def unknown(self, summary: str) -> None:
        self.set(UNKNOWN, summary)
        self.result.versions_inspected = sorted((str(v) for v, o in self.evaluations.items() if o is not None), key=Version)


def _version(text: str | None) -> Version | None:
    if text is None:
        return None
    try:
        return Version(text)
    except InvalidVersion:
        return None


__all__ = [
    "OVER_TIGHT",
    "PARTIALLY_ANALYZABLE",
    "STATUSES",
    "TOO_LOW",
    "UNKNOWN",
    "VERIFIED",
    "ApiRequirement",
    "DependencyFloor",
    "FloorReport",
    "analyze_floor",
]
