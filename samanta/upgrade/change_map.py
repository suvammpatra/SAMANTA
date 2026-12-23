"""CHANGE-MAP: which release introduced each change between two versions, and which project files it touches.

For one distribution and a version range, CHANGE-MAP diffs the APIs the
project uses (or, with ``all_apis``, the whole public API) between the two
end releases, then finds the release that introduced each change by binary
search over the stable releases in between: ``ceil(log2 n) + 1`` snapshots
per change at most, shared through the snapshot cache. It also maps the
dependency's own metadata changes (``Requires-Dist``, ``Requires-Python``)
and connects every change to the project's file:line usage and to BREAK
findings on the same API.

Determination of the introducing release:

* ``confirmed``: the release before it still has the old form and the release
  itself has the new one (both analysed);
* ``stepwise``: the API reached its final form there, but the release before
  differs from the starting form too: it changed in more than one step;
* ``undetermined``: a release in the search could not be analysed.

Releases are parsed (``ast``), never imported or executed.
"""

from __future__ import annotations

import os
import platform
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.analyzers.api_diff import compare_name, public_names
from samanta.analyzers.api_index import FOUND, ApiIndex
from samanta.analyzers.breaking import BreakError, _pick, _roots
from samanta.analyzers.releases import DEFAULT_INDEX_URL, ApiCache, LocalDirectory, PyPIIndex, Release, ReleaseError, ReleaseHistory, Snapshot
from samanta.evidence import CONFIRMED, HIGH, INFO, Evidence, Finding, sort_findings

ENGINE = "change-map"

REQUIRES_PYTHON_CHANGED = "requires-python-changed"
REQUIREMENT_ADDED = "requirement-added"
REQUIREMENT_REMOVED = "requirement-removed"
REQUIREMENT_CHANGED = "requirement-changed"
CODES = (REQUIRES_PYTHON_CHANGED, REQUIREMENT_ADDED, REQUIREMENT_REMOVED, REQUIREMENT_CHANGED)

CONFIRMED_STEP = "confirmed"
STEPWISE = "stepwise"
UNDETERMINED = "undetermined"


@dataclass
class MappedChange:
    api: str
    kind: str
    breaking: bool
    old: str | None
    new: str | None
    params: list[dict[str, Any]] = field(default_factory=list)
    detail: str | None = None
    introduced_in: str | None = None
    determination: str = UNDETERMINED
    reason: str | None = None
    locations: list[str] = field(default_factory=list)
    break_findings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = {k: v for k, v in self.__dict__.items() if v not in (None, [], "")}
        data["breaking"] = self.breaking
        return data


@dataclass
class MetadataChange:
    kind: str  # requires-python | requirement-added | requirement-removed | requirement-changed
    name: str  # requirement name, or "python"
    old: str | None
    new: str | None
    introduced_in: str | None = None
    determination: str = UNDETERMINED

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class ChangeMap:
    project_dir: Path
    distribution: str
    from_version: str
    to_version: str
    source: str
    offline: bool
    releases: list[str] = field(default_factory=list)
    scope: str = "used"
    changes: list[MappedChange] = field(default_factory=list)
    metadata: list[MetadataChange] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    snapshots_read: list[str] = field(default_factory=list)
    downloads: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def files(self) -> dict[str, list[str]]:
        """Project file -> the changed APIs it uses (what an upgrade may touch)."""
        out: dict[str, set[str]] = {}
        for change in self.changes:
            for loc in change.locations:
                out.setdefault(loc.rpartition(":")[0], set()).add(change.api)
        return {f: sorted(a) for f, a in sorted(out.items())}

    def timeline(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for change in self.changes:
            out.setdefault(change.introduced_in or "undetermined", []).append(change.api)
        for meta in self.metadata:
            out.setdefault(meta.introduced_in or "undetermined", []).append(f"{meta.kind}:{meta.name}")
        order = {v: i for i, v in enumerate(self.releases)}
        return {k: sorted(v) for k, v in sorted(out.items(), key=lambda kv: order.get(kv[0], len(order)))}

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "change-map",
            "samanta_version": __version__,
            "schema_version": 1,
            "project": {"dir": str(self.project_dir)},
            "distribution": self.distribution,
            "from": self.from_version,
            "to": self.to_version,
            "source": self.source,
            "offline": self.offline,
            "scope": self.scope,
            "releases": self.releases,
            "summary": {
                "changes": len(self.changes),
                "breaking": sum(1 for c in self.changes if c.breaking),
                "files": len(self.files()),
                "metadata_changes": len(self.metadata),
                "undetermined": sum(1 for c in self.changes if c.determination == UNDETERMINED),
                "snapshots_read": len(self.snapshots_read),
            },
            "changes": [c.to_dict() for c in self.changes],
            "metadata": [m.to_dict() for m in self.metadata],
            "files": self.files(),
            "timeline": self.timeline(),
            "findings": [f.to_dict() for f in self.findings],
            "downloads": self.downloads,
            "notes": self.notes,
        }


def analyze_changes(
    project_dir: str | os.PathLike[str],
    distribution: str,
    *,
    from_version: str | None = None,
    to_version: str | None = None,
    history: ReleaseHistory | None = None,
    index_url: str = DEFAULT_INDEX_URL,
    find_links: str | os.PathLike[str] | None = None,
    offline: bool = False,
    cache_dir: str | os.PathLike[str] | None = None,
    use_cache: bool = True,
    all_apis: bool = False,
    apis: Sequence[str] = (),
    surface: Any = None,
    graph: Any = None,
    break_findings: Iterable[Any] = (),
    exclude: Sequence[str] = (),
    python_version: str | None = None,
) -> ChangeMap:
    """Map the changes between ``from_version`` (default: installed) and ``to_version`` (default: newest stable).

    ``apis`` restricts the map to these dotted names; ``all_apis`` maps the
    whole public API instead of the project's usage. ``break_findings``
    (Finding objects or their dicts) are linked by API name. Raises
    :class:`~samanta.analyzers.breaking.BreakError` when the releases cannot
    be read.
    """
    from samanta.analyzers.api_surface import analyze_surface

    root = Path(project_dir).resolve()
    name = canonicalize_name(distribution)
    if surface is None:
        surface = analyze_surface(root, exclude=exclude)
    cache: ApiCache | None = None
    owns = False
    if history is None:
        source = LocalDirectory(find_links) if find_links is not None else PyPIIndex(index_url)
        if use_cache:
            cache, owns = ApiCache(cache_dir), True
        history = ReleaseHistory(source, cache, offline=offline)
    try:
        return _run(root, name, from_version, to_version, history, surface, graph, all_apis, apis, break_findings, exclude, python_version)
    finally:
        if owns and cache is not None:
            cache.close()


def _run(root: Path, name: str, from_version: str | None, to_version: str | None, history: ReleaseHistory, surface: Any, graph: Any,
         all_apis: bool, apis: Sequence[str], break_findings: Iterable[Any], exclude: Sequence[str], python_version: str | None) -> ChangeMap:
    from samanta.analyzers.api_surface import analyze_surface

    usage = surface.dependencies.get(name)
    if from_version is None:
        from_version = usage.installed_version if usage is not None else None
        if from_version is None and graph is not None and name in graph.nodes:
            from_version = graph.nodes[name].installed_version
        if from_version is None:
            raise BreakError(f"{name} is not installed; pass --from VERSION")
    try:
        releases = history.releases(name)
    except ReleaseError as exc:
        raise BreakError(f"no release list for {name}: {exc}") from exc
    start = _pick(releases, from_version, name, "from")
    end = _pick(releases, to_version, name, "to")
    if start.version >= end.version:
        raise BreakError(f"--to ({end.version}) must be newer than --from ({start.version})")
    include_pre = start.version.is_prerelease or end.version.is_prerelease
    between = [r for r in releases if start.version < r.version < end.version and not r.yanked and r.best_file() is not None
               and (include_pre or not r.version.is_prerelease)]
    sequence = [start, *between, end]
    roots = _roots(name, usage)
    report = ChangeMap(root, name, str(start.version), str(end.version), history.source.label, history.offline,
                       releases=[str(r.version) for r in sequence], scope="all" if all_apis else "used")

    snapshots: dict[str, Snapshot | ReleaseError] = {}

    def snap(release: Release) -> Snapshot:
        key = str(release.version)
        if key not in snapshots:
            try:
                snapshots[key] = history.snapshot(name, release, roots)
                report.snapshots_read.append(key)
            except ReleaseError as exc:
                snapshots[key] = exc
        value = snapshots[key]
        if isinstance(value, ReleaseError):
            raise value
        return value

    try:
        old_snapshot, new_snapshot = snap(start), snap(end)
    except ReleaseError as exc:
        raise BreakError(f"cannot read {name}: {exc}") from exc
    old_index, new_index = old_snapshot.index(), new_snapshot.index()
    indexes: dict[str, ApiIndex] = {}

    def index_of(release: Release) -> ApiIndex:
        key = str(release.version)
        if key not in indexes:
            indexes[key] = snap(release).index()
        return indexes[key]

    # The project's usage, mapped against the baseline release (as BREAK does), so receiver types are those of FROM.
    mapped = analyze_surface(root, exclude=exclude, import_hints={r: name for r in roots}, indexes={name: old_index})
    used = mapped.dependencies.get(name)
    if all_apis:
        names = set(public_names(old_index, old_snapshot.infos, roots)) | set(public_names(new_index, new_snapshot.infos, roots))
    else:
        names = set(used.apis) if used is not None else set()
        if used is None:
            report.notes.append(f"the analysed files do not import {name}; no used APIs to map (use --all for the whole public API)")
    if apis:
        names = set(apis)  # exactly the APIs asked for, used or not
    breaks: dict[str, list[str]] = {}
    for item in break_findings:
        data = item.to_dict() if hasattr(item, "to_dict") else item
        if data.get("distribution") == name:
            breaks.setdefault(data["subject"], []).append(data["id"])

    for api in sorted(names):
        change = compare_name(old_index, new_index, api)
        if change is None:
            continue
        mapped_change = MappedChange(api, change.kind, change.breaking, change.old, change.new,
                                     [{"code": p.code, "param": p.param, "detail": p.detail, "breaking": p.breaking} for p in change.params],
                                     change.detail, break_findings=sorted(breaks.get(api, [])))
        if used is not None and api in used.apis:
            mapped_change.locations = sorted({f"{r.file}:{r.line}" for r in used.apis[api].references}, key=_loc_key)
        final = _api_state(new_index, api)
        initial = _api_state(old_index, api)
        _locate(mapped_change, sequence, lambda r, a=api: _api_state(index_of(r), a), initial, final)
        report.changes.append(mapped_change)

    _metadata(report, old_snapshot, new_snapshot, sequence, snap, python_version)
    report.downloads = list(history.downloads)
    if history.cache is not None:
        report.notes.extend(history.cache.problems)
    for key, value in snapshots.items():
        if isinstance(value, ReleaseError):
            report.notes.append(f"{name} {key} could not be analysed: {value}")
    report.findings = sort_findings(report.findings)
    return report


def _loc_key(text: str) -> tuple[str, int]:
    file, _, line = text.rpartition(":")
    return file, int(line) if line.isdigit() else 0


def _api_state(index: ApiIndex, api: str) -> tuple[Any, ...]:
    """A comparable description of one API in one release: existence, kind, signature, deprecation."""
    from samanta.analyzers.api_diff import format_params, signature_of

    resolution = index.resolve(api)
    if resolution.status != FOUND:
        return (resolution.status,)
    params, _ = signature_of(index, resolution)
    deprecated = bool(resolution.symbol is not None and resolution.symbol.deprecated)
    return (FOUND, resolution.kind, format_params(params) if params is not None else None, deprecated)


def _locate(change: MappedChange | MetadataChange, sequence: list[Release], state: Callable[[Release], Any], initial: Any, final: Any) -> None:
    """Binary search for the first release whose state equals the final state (assumes one transition; checks it)."""
    lo, hi = 1, len(sequence) - 1  # sequence[0] has the initial state, sequence[-1] the final state
    try:
        while lo < hi:
            mid = (lo + hi) // 2
            if state(sequence[mid]) == final:
                hi = mid
            else:
                lo = mid + 1
        before = state(sequence[lo - 1]) if lo - 1 > 0 else initial
    except ReleaseError as exc:
        change.determination = UNDETERMINED
        if isinstance(change, MappedChange):
            change.reason = f"a release in the range could not be analysed: {exc}"
        return
    change.introduced_in = str(sequence[lo].version)
    change.determination = CONFIRMED_STEP if before == initial else STEPWISE
    if isinstance(change, MappedChange) and change.determination == STEPWISE:
        change.reason = f"{sequence[lo - 1].version} differs from both {sequence[0].version} and {sequence[-1].version}: changed in several steps"


# ---------------------------------------------------------------------------
# Dependency metadata
# ---------------------------------------------------------------------------

def _requirements(snapshot: Snapshot) -> dict[str, str] | None:
    if snapshot.requires_dist is None:
        return None
    out: dict[str, str] = {}
    for text in snapshot.requires_dist:
        try:
            req = Requirement(text)
        except InvalidRequirement:
            continue
        key = canonicalize_name(req.name) + (f"[{','.join(sorted(req.extras))}]" if req.extras else "") + (f"; {req.marker}" if req.marker else "")
        out[key] = str(req.specifier) or "*"
    return out


def _metadata(report: ChangeMap, old: Snapshot, new: Snapshot, sequence: list[Release], snap: Callable[[Release], Snapshot],
              python_version: str | None) -> None:
    label = f"{report.distribution} {old.version} -> {new.version} ({old.filename} -> {new.filename})"
    if old.requires_python != new.requires_python:
        change = MetadataChange("requires-python", "python", old.requires_python, new.requires_python)
        _locate(change, sequence, lambda r: snap(r).requires_python, old.requires_python, new.requires_python)
        report.metadata.append(change)
        python = python_version or platform.python_version()
        excluded = _excludes(new.requires_python, python)
        report.findings.append(Finding(
            ENGINE, REQUIRES_PYTHON_CHANGED, CONFIRMED, HIGH if excluded else INFO, report.distribution, "Requires-Python",
            f"{report.distribution} {new.version} requires Python {new.requires_python or 'any'} (was {old.requires_python or 'any'})"
            + (f"; Python {python} is excluded" if excluded else ""),
            [Evidence("release-snapshot", label, f"Requires-Python: {old.requires_python or '(none)'} -> {new.requires_python or '(none)'}"
                      + (f", introduced in {change.introduced_in}" if change.introduced_in else ""))],
            data={"from": old.requires_python, "to": new.requires_python, "python": python, "excluded": excluded,
                  "introduced_in": change.introduced_in},
        ))
    before, after = _requirements(old), _requirements(new)
    if before is None or after is None:
        if before != after:
            report.notes.append(f"requirements of {old.version if before is None else new.version} are not declared statically in its archive; "
                                "requirement changes were not mapped")
        return
    for key in sorted(set(before) | set(after)):
        if before.get(key) == after.get(key):
            continue
        kind = "requirement-added" if key not in before else "requirement-removed" if key not in after else "requirement-changed"
        change = MetadataChange(kind, key, before.get(key), after.get(key))
        _locate(change, sequence, lambda r, k=key: (_requirements(snap(r)) or {}).get(k), before.get(key), after.get(key))
        report.metadata.append(change)
        code = {"requirement-added": REQUIREMENT_ADDED, "requirement-removed": REQUIREMENT_REMOVED}.get(kind, REQUIREMENT_CHANGED)
        evidence = [Evidence("release-snapshot", label, f"Requires-Dist {key}: {before.get(key) or '(absent)'} -> {after.get(key) or '(absent)'}")]
        data = {"requirement": key, "from": before.get(key), "to": after.get(key), "introduced_in": change.introduced_in}
        report.findings.append(Finding(ENGINE, code, CONFIRMED, INFO, report.distribution, key,
                                       f"{report.distribution}: Requires-Dist {key} {kind.split('-')[1]} ({before.get(key) or '-'} -> {after.get(key) or '-'})",
                                       evidence, data=data))


def _excludes(specifier: str | None, python: str) -> bool:
    if not specifier:
        return False
    try:
        return not SpecifierSet(specifier).contains(Version(python), prereleases=True)
    except (InvalidSpecifier, InvalidVersion):
        return False


def locations_of(change_map: dict[str, Any], file: str) -> list[dict[str, Any]]:
    """The changes in a change-map document that touch ``file`` (project-relative)."""
    wanted = file.replace("\\", "/").strip("/")
    return [c for c in change_map.get("changes", []) if any(loc.rpartition(":")[0] == wanted for loc in c.get("locations", []))]


__all__ = [
    "CODES",
    "ChangeMap",
    "MappedChange",
    "MetadataChange",
    "analyze_changes",
    "locations_of",
]
