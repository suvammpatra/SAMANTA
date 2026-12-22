"""DEPENDENCY GRAPH: the project's direct and transitive dependencies, with provenance.

Every relationship (edge) says where it comes from:

* ``declared``: the project's own declaration (``pyproject.toml``,
  ``requirements*.txt``);
* ``installed``: the ``Requires-Dist`` metadata of an installed distribution;
* ``resolved``: a lock file (``uv.lock``; ``pylock.toml`` contributes
  resolved versions, and relationships only when it lists them);
* ``inferred``: derived by SAMANTA, for example a package the project imports
  without declaring it (from SURFACE).

Nodes carry the installed version (from the environment SAMANTA runs in) and
the locked version(s) (from the lock file), never a guess. Markers are
evaluated for the running interpreter; extras are propagated from the
requirements that request them. Metadata files are read; no code from any
distribution is imported or executed.

The graph is the project's: it contains the distributions reachable from the
project's declarations (and inferred imports), not the whole environment.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections import deque
from dataclasses import dataclass, field
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any
from collections.abc import Iterable

from packaging.markers import InvalidMarker, Marker, default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.analyzers.dependency import RUNTIME, analyze_project
from samanta.evidence import CONFIRMED, HIGH, INFO, LOW, MEDIUM, UNKNOWN, Evidence, Finding, Location, sort_findings

ENGINE = "graph"
PROJECT = "<project>"

DECLARED = "declared"
INSTALLED = "installed"
RESOLVED = "resolved"
INFERRED = "inferred"
RELATIONS = (DECLARED, INSTALLED, RESOLVED, INFERRED)

MAX_LOCK_BYTES = 50_000_000
MAX_PATHS = 20
LOCK_FILES = ("uv.lock", "pylock.toml")

# Finding codes
DEPENDENCY_MISSING = "dependency-missing"
CONSTRAINT_VIOLATED = "constraint-violated"
DEPENDENCY_UNDECLARED = "dependency-undeclared"
METADATA_INVALID = "metadata-invalid"
MARKER_UNEVALUABLE = "marker-unevaluable"
DEPENDENCY_CYCLE = "dependency-cycle"
LOCK_DRIFT = "lock-drift"
DUPLICATE_INSTALLATION = "duplicate-installation"
CODES = (DEPENDENCY_MISSING, CONSTRAINT_VIOLATED, DEPENDENCY_UNDECLARED, METADATA_INVALID, MARKER_UNEVALUABLE,
         DEPENDENCY_CYCLE, LOCK_DRIFT, DUPLICATE_INSTALLATION)

@dataclass
class Edge:
    parent: str  # canonical name, or PROJECT
    child: str
    relation: str  # declared | installed | resolved | inferred
    specifier: str = ""
    marker: str | None = None
    extras: tuple[str, ...] = ()  # extras requested from the child
    extra: str | None = None  # the parent's extra that brings this requirement in
    group: str | None = None  # declared edges: runtime | extra:NAME | group:NAME | requirements:FILE
    source: str = ""
    active: bool | None = True  # marker true for this interpreter (None: could not be evaluated)
    satisfied: bool | None = None  # the child's installed version satisfies ``specifier``

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"parent": self.parent, "child": self.child, "relation": self.relation, "specifier": self.specifier}
        for key in ("marker", "extra", "group"):
            if getattr(self, key):
                data[key] = getattr(self, key)
        if self.extras:
            data["extras"] = list(self.extras)
        data.update(source=self.source, active=self.active, satisfied=self.satisfied)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Edge:
        return cls(
            str(data["parent"]), str(data["child"]), str(data["relation"]), str(data.get("specifier", "")),
            data.get("marker"), tuple(data.get("extras", ())), data.get("extra"), data.get("group"),
            str(data.get("source", "")), data.get("active"), data.get("satisfied"),
        )


@dataclass
class Node:
    name: str
    installed_version: str | None = None
    locked_versions: list[str] = field(default_factory=list)
    direct: bool = False  # declared by the project
    groups: list[str] = field(default_factory=list)  # declaration groups, for direct dependencies
    extras: list[str] = field(default_factory=list)  # extras requested by active edges
    problems: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "installed": self.installed_version, "direct": self.direct}
        if self.locked_versions:
            data["locked"] = list(self.locked_versions)
        if self.groups:
            data["groups"] = list(self.groups)
        if self.extras:
            data["extras"] = list(self.extras)
        if self.problems:
            data["problems"] = list(self.problems)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Node:
        return cls(
            str(data["name"]), data.get("installed"), list(data.get("locked", [])), bool(data.get("direct")),
            list(data.get("groups", [])), list(data.get("extras", [])), list(data.get("problems", [])),
        )


@dataclass
class DependencyGraph:
    project_dir: Path
    project_name: str | None
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    lock_file: str | None = None
    environment: str = ""
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    skipped_inactive: int = 0

    # -- queries ----------------------------------------------------------------
    def out_edges(self, name: str, active_only: bool = True) -> list[Edge]:
        return [e for e in self.edges if e.parent == name and (e.active is True or not active_only)]

    def in_edges(self, name: str, active_only: bool = True) -> list[Edge]:
        return [e for e in self.edges if e.child == name and (e.active is True or not active_only)]

    def dependencies(self, name: str, transitive: bool = True) -> list[str]:
        return self._walk(name, lambda n: [e.child for e in self.out_edges(n)], transitive)

    def dependents(self, name: str, transitive: bool = True) -> list[str]:
        """Who requires ``name`` (``<project>`` included), directly or transitively."""
        return self._walk(canonicalize_name(name), lambda n: [e.parent for e in self.in_edges(n)], transitive)

    def _walk(self, start: str, step: Any, transitive: bool) -> list[str]:
        seen: set[str] = set()
        queue = deque(step(start))
        while queue:
            current = queue.popleft()
            if current in seen or current == start:
                continue
            seen.add(current)
            if transitive and current != PROJECT:
                queue.extend(step(current))
        return sorted(seen, key=lambda n: (n != PROJECT, n))

    def paths(self, name: str, limit: int = MAX_PATHS) -> list[list[str]]:
        """Shortest-first chains ``<project> -> ... -> name`` over active edges ("why is it here?")."""
        target = canonicalize_name(name)
        found: list[list[str]] = []
        queue: deque[list[str]] = deque([[PROJECT]])
        while queue and len(found) < limit:
            path = queue.popleft()
            for child in sorted({e.child for e in self.out_edges(path[-1])}):
                if child in path:
                    continue
                extended = [*path, child]
                if child == target:
                    found.append(extended)
                elif len(extended) <= len(self.nodes) + 1:
                    queue.append(extended)
        return found

    def constraints(self, name: str) -> list[Edge]:
        """Every active requirement on ``name``: what any version of it must satisfy."""
        return self.in_edges(canonicalize_name(name))

    def allowed(self, name: str, version: str) -> tuple[bool | None, list[Edge]]:
        """Would ``version`` satisfy every active requirement on ``name``? Returns the violated ones."""
        try:
            parsed = Version(version)
        except InvalidVersion:
            return None, []
        violated = [e for e in self.constraints(name) if e.specifier and not _contains(e.specifier, parsed)]
        return not violated, violated

    def shared(self) -> dict[str, list[str]]:
        """Distributions required by two or more parents."""
        parents: dict[str, set[str]] = {}
        for edge in self.edges:
            if edge.active is True:
                parents.setdefault(edge.child, set()).add(edge.parent)
        return {name: sorted(p) for name, p in sorted(parents.items()) if len(p) > 1}

    def cycles(self) -> list[list[str]]:
        return _strongly_connected(self)

    def subgraph(self, name: str, depth: int = 1) -> dict[str, Any]:
        """A targeted view of one distribution: itself, its requirements to ``depth``, who requires it, and why."""
        key = canonicalize_name(name)
        node = self.nodes.get(key)
        frontier, below = {key}, set()
        for _ in range(max(depth, 0)):
            frontier = {e.child for n in frontier for e in self.out_edges(n)} - below - {key}
            below |= frontier
        edges = [e for e in self.edges if e.active is True and (e.child == key or (e.parent in below | {key} and e.child in below))]
        return {
            "node": node.to_dict() if node else None,
            "requires": [e.to_dict() for e in sorted(self.out_edges(key), key=lambda e: e.child)],
            "required_by": [e.to_dict() for e in sorted(self.in_edges(key), key=lambda e: e.parent)],
            "dependents": self.dependents(key),
            "paths": self.paths(key),
            "edges": [e.to_dict() for e in sorted(edges, key=lambda e: (e.parent, e.child, e.relation))],
            "nodes": [self.nodes[n].to_dict() for n in sorted(below) if n in self.nodes],
        }

    def stats(self) -> dict[str, Any]:
        active = [e for e in self.edges if e.active is True]
        return {
            "nodes": len(self.nodes),
            "direct": sum(1 for n in self.nodes.values() if n.direct),
            "transitive": sum(1 for n in self.nodes.values() if not n.direct),
            "edges": len(self.edges),
            "active_edges": len(active),
            "by_relation": {r: sum(1 for e in self.edges if e.relation == r) for r in RELATIONS},
            "installed": sum(1 for n in self.nodes.values() if n.installed_version),
            "not_installed": sorted(n.name for n in self.nodes.values() if not n.installed_version),
            "shared": len(self.shared()),
            "cycles": len(self.cycles()),
            "skipped_inactive_requirements": self.skipped_inactive,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DependencyGraph:
        """Rebuild a graph from :meth:`to_dict` output (for queries over a saved document)."""
        if not isinstance(data, dict) or data.get("kind") != "graph":
            raise ValueError("not a SAMANTA graph document (expected \"kind\": \"graph\")")
        project = data.get("project") or {}
        stats = data.get("stats") or {}
        return cls(
            project_dir=Path(str(project.get("dir", "."))),
            project_name=project.get("name"),
            nodes={n["name"]: Node.from_dict(n) for n in data.get("nodes", [])},
            edges=[Edge.from_dict(e) for e in data.get("edges", [])],
            sources=list(data.get("sources", [])),
            lock_file=data.get("lock_file"),
            environment=str(data.get("environment", "")),
            findings=[Finding.from_dict(f) for f in data.get("findings", [])],
            notes=list(data.get("notes", [])),
            skipped_inactive=int(stats.get("skipped_inactive_requirements", 0)),
        )

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "graph",
            "samanta_version": __version__,
            "schema_version": 1,
            "project": {"dir": str(self.project_dir), "name": self.project_name},
            "environment": self.environment,
            "sources": self.sources,
            "lock_file": self.lock_file,
            "stats": self.stats(),
            "nodes": [self.nodes[n].to_dict() for n in sorted(self.nodes)],
            "edges": [e.to_dict() for e in sorted(self.edges, key=lambda e: (e.parent, e.child, e.relation, e.extra or ""))],
            "shared": self.shared(),
            "cycles": self.cycles(),
            "findings": [f.to_dict() for f in self.findings],
            "notes": self.notes,
        }


def _contains(specifier: str, version: Version) -> bool:
    from packaging.specifiers import InvalidSpecifier, SpecifierSet

    try:
        return SpecifierSet(specifier).contains(version, prereleases=True)
    except InvalidSpecifier:
        return True  # an unparsable specifier is reported elsewhere, not counted as a violation


# ---------------------------------------------------------------------------
# Installed environment
# ---------------------------------------------------------------------------

@dataclass
class _Installed:
    version: str
    requires: list[str]
    location: str
    problems: list[str] = field(default_factory=list)


class _InstalledLookup:
    """The installed environment, looked up by name on demand.

    Only the distributions the project reaches are read: one by-name search of
    the import path each (``importlib.metadata.distributions(name=...)``), never
    a parse of every installed distribution's metadata. Copies are listed in
    path order, so the first one wins, as for imports, and the rest are
    duplicates.
    """

    def __init__(self) -> None:
        self.found: dict[str, _Installed | None] = {}
        self.duplicates: dict[str, list[str]] = {}

    def get(self, name: str) -> _Installed | None:
        if name not in self.found:
            index, duplicates = _installed_index(importlib_metadata.distributions(name=name))
            self.found[name] = index.get(name)
            if name in duplicates:
                self.duplicates[name] = duplicates[name]
        return self.found[name]

    def __getitem__(self, name: str) -> _Installed:
        info = self.get(name)
        if info is None:
            raise KeyError(name)
        return info


def _installed_index(distributions: Iterable[Any]) -> tuple[dict[str, _Installed], dict[str, list[str]]]:
    """Installed distributions by canonical name (first on the path wins, as for imports) and duplicates."""
    index: dict[str, _Installed] = {}
    duplicates: dict[str, list[str]] = {}
    for dist in distributions:
        meta = dist.metadata  # each access re-reads and re-parses METADATA: once per distribution
        raw_name = meta.get("Name") if meta is not None else None
        if not raw_name:
            continue
        name = canonicalize_name(raw_name)
        location = str(getattr(dist, "_path", "") or "")
        version = meta.get("Version") or ""
        if name in index:
            duplicates.setdefault(name, [f"{index[name].version} ({index[name].location})"]).append(f"{version} ({location})")
            continue
        problems = []
        try:
            Version(version)
        except InvalidVersion:
            problems.append(f"installed version {version!r} is not a valid version")
        requires = meta.get_all("Requires-Dist")
        if requires is None:  # none in METADATA: egg-info keeps them in requires.txt, which dist.requires reads
            requires = dist.requires
        index[name] = _Installed(version, list(requires or []), location, problems)
    return index, duplicates


# ---------------------------------------------------------------------------
# Lock files
# ---------------------------------------------------------------------------

@dataclass
class _Lock:
    path: str
    versions: dict[str, list[str]] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    root: str | None = None
    has_edges: bool = True
    problems: list[str] = field(default_factory=list)


def _read_lock(root: Path, project_name: str | None) -> _Lock | None:
    for name in LOCK_FILES:
        path = root / name
        if not path.is_file():
            continue
        lock = _Lock(name)
        if path.stat().st_size > MAX_LOCK_BYTES:
            lock.problems.append(f"{name} is larger than {MAX_LOCK_BYTES} bytes; not read")
            return lock
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            lock.problems.append(f"{name} is not valid TOML: {exc}")
            return lock
        if name == "uv.lock":
            _parse_uv_lock(data, lock, project_name)
        else:
            _parse_pylock(data, lock)
        return lock
    return None


def _valid_name(value: Any) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value):
        return canonicalize_name(value)
    return None


def _parse_uv_lock(data: dict[str, Any], lock: _Lock, project_name: str | None) -> None:
    packages = data.get("package", [])
    if not isinstance(packages, list):
        lock.problems.append("uv.lock: 'package' is not an array; ignored")
        return
    wanted_root = canonicalize_name(project_name) if project_name else None
    for package in packages:
        if not isinstance(package, dict):
            continue
        name = _valid_name(package.get("name"))
        if name is None:
            lock.problems.append(f"uv.lock: package with invalid name {package.get('name')!r} ignored")
            continue
        source = package.get("source") if isinstance(package.get("source"), dict) else {}
        is_root = source.get("editable") == "." or source.get("virtual") == "." or name == wanted_root
        parent = PROJECT if is_root else name
        if is_root:
            lock.root = name
        version = package.get("version")
        if isinstance(version, str) and not is_root:
            lock.versions.setdefault(name, [])
            if version not in lock.versions[name]:
                lock.versions[name].append(version)
        sections: list[tuple[list[Any], str | None, str | None]] = [(package.get("dependencies", []), None, None)]
        for extra, deps in (package.get("optional-dependencies") or {}).items():
            sections.append((deps, str(extra), None))
        for group, deps in (package.get("dev-dependencies") or {}).items():
            sections.append((deps, None, f"group:{group}"))
        for deps, extra, group in sections:
            if not isinstance(deps, list):
                continue
            for dep in deps:
                child = _valid_name(dep.get("name")) if isinstance(dep, dict) else None
                if child is None:
                    continue
                marker = dep.get("marker") if isinstance(dep.get("marker"), str) else None
                extras = tuple(sorted(str(e) for e in dep.get("extra", []) if isinstance(e, str))) if isinstance(dep.get("extra"), list) else ()
                lock.edges.append(Edge(parent, child, RESOLVED, "", marker, extras, extra, group, "uv.lock"))


def _parse_pylock(data: dict[str, Any], lock: _Lock) -> None:
    packages = data.get("packages", [])
    if not isinstance(packages, list):
        lock.problems.append("pylock.toml: 'packages' is not an array; ignored")
        return
    any_edges = False
    for package in packages:
        if not isinstance(package, dict):
            continue
        name = _valid_name(package.get("name"))
        if name is None:
            continue
        version = package.get("version")
        if isinstance(version, str):
            lock.versions.setdefault(name, [])
            if version not in lock.versions[name]:
                lock.versions[name].append(version)
        deps = package.get("dependencies")
        if isinstance(deps, list):
            for dep in deps:
                child = _valid_name(dep.get("name")) if isinstance(dep, dict) else None
                if child is not None:
                    any_edges = True
                    lock.edges.append(Edge(name, child, RESOLVED, "", None, (), None, None, "pylock.toml"))
    lock.has_edges = any_edges


# ---------------------------------------------------------------------------
# Building the graph
# ---------------------------------------------------------------------------

def _evaluate(marker: Marker | None, extras: Iterable[str], environment: dict[str, str]) -> tuple[bool | None, str | None]:
    """Is the marker true for some requested extra? Returns (active, the extra that activated it)."""
    if marker is None:
        return True, None
    try:
        if marker.evaluate({**environment, "extra": ""}):
            return True, None
        for extra in sorted(extras):
            if marker.evaluate({**environment, "extra": extra}):
                return True, extra
        return False, None
    except Exception:  # packaging raises several types for markers it cannot evaluate here
        return None, None


def build_graph(
    project_dir: str | os.PathLike[str],
    *,
    surface: Any = None,
    use_lock: bool = True,
    distributions: Iterable[Any] | None = None,
    environment: dict[str, str] | None = None,
) -> DependencyGraph:
    """Build the dependency graph of the project in ``project_dir``.

    ``surface`` (a :class:`~samanta.analyzers.api_surface.SurfaceReport`) adds
    ``inferred`` edges for imported but undeclared distributions.
    ``distributions`` replaces the installed environment (default: every
    distribution visible to ``importlib.metadata``); ``environment`` replaces
    the marker environment (default: the running interpreter).
    """
    root = Path(project_dir).resolve()
    deps = analyze_project(root)
    env = {**default_environment(), **(environment or {})}
    graph = DependencyGraph(
        project_dir=root,
        project_name=deps.project_name,
        sources=list(deps.sources),
        environment=f"python {env.get('python_full_version', '?')} on {env.get('sys_platform', '?')}",
    )
    for line in deps.unparsed:
        graph.notes.append(f"{line.source}: {line.text} - {line.reason}")
    installed: Any
    if distributions is not None:
        installed, duplicates = _installed_index(distributions)
    else:
        installed = _InstalledLookup()
        duplicates = installed.duplicates  # filled as names are looked up
    requested: dict[str, set[str]] = {}
    expanded: set[str] = set()
    pending: deque[str] = deque()

    def node(name: str) -> Node:
        if name not in graph.nodes:
            info = installed.get(name)
            graph.nodes[name] = Node(name, installed_version=info.version if info else None, problems=list(info.problems) if info else [])
        return graph.nodes[name]

    def request(name: str, extras: Iterable[str]) -> None:
        current = requested.setdefault(name, set())
        new = set(extras) - current
        node(name)
        if new or name not in expanded:
            current |= new
            expanded.add(name)
            pending.append(name)

    # 1. the project's declarations
    for dep in deps.dependencies:
        requirement = Requirement(dep.requirement)
        name = canonicalize_name(requirement.name)
        edge = Edge(
            PROJECT, name, DECLARED, str(requirement.specifier), str(requirement.marker) if requirement.marker else None,
            tuple(sorted(requirement.extras)), None, dep.group, dep.source, dep.marker_applies,
        )
        graph.edges.append(edge)
        target = node(name)
        target.direct = True
        if dep.group not in target.groups:
            target.groups.append(dep.group)
        if dep.marker_applies:
            request(name, requirement.extras)
    # 2. imports the project does not declare
    if surface is not None:
        for name in surface.undeclared:
            key = canonicalize_name(name)
            graph.edges.append(Edge(PROJECT, key, INFERRED, source="imported by the project's source but not declared (SURFACE)"))
            request(key, ())
    # 3. installed metadata, to a fixed point over requested extras
    parsed: dict[str, list[tuple[Requirement | None, str]]] = {}
    while pending:
        name = pending.popleft()
        info = installed.get(name)
        if info is None:
            continue
        if name not in parsed:
            parsed[name] = []
            for text in info.requires:
                try:
                    parsed[name].append((Requirement(text), text))
                except InvalidRequirement as exc:
                    parsed[name].append((None, text))
                    graph.nodes[name].problems.append(f"invalid Requires-Dist {text!r}: {exc}")
        for requirement, _ in parsed[name]:
            if requirement is None:
                continue
            active, _extra = _evaluate(requirement.marker, requested.get(name, ()), env)
            if active:
                request(canonicalize_name(requirement.name), requirement.extras)
    for name, requirements in sorted(parsed.items()):
        info = installed[name]
        for requirement, _text in requirements:
            if requirement is None:
                continue
            active, extra = _evaluate(requirement.marker, requested.get(name, ()), env)
            if active is False:
                graph.skipped_inactive += 1
                continue
            graph.edges.append(Edge(
                name, canonicalize_name(requirement.name), INSTALLED, str(requirement.specifier),
                str(requirement.marker) if requirement.marker else None, tuple(sorted(requirement.extras)), extra, None,
                f"{name} {info.version} Requires-Dist", active,
            ))
    for name, extras in requested.items():
        graph.nodes[name].extras = sorted(e for e in extras if e)
    # 4. the lock file
    if use_lock:
        lock = _read_lock(root, deps.project_name)
        if lock is not None:
            _merge_lock(graph, lock, env, installed)
    # 5. versions against constraints, then findings
    for edge in graph.edges:
        child = graph.nodes.get(edge.child)
        if child is not None and child.installed_version and edge.specifier:
            try:
                edge.satisfied = _contains(edge.specifier, Version(child.installed_version))
            except InvalidVersion:
                edge.satisfied = None
        elif edge.specifier == "" and child is not None and child.installed_version:
            edge.satisfied = True
    graph.findings = sort_findings(_findings(graph, duplicates, surface))
    return graph


def _merge_lock(graph: DependencyGraph, lock: _Lock, env: dict[str, str], installed: Any) -> None:
    graph.lock_file = lock.path
    graph.sources.append(lock.path)
    graph.notes.extend(lock.problems)
    if not lock.has_edges:
        graph.notes.append(f"{lock.path} lists resolved versions but no dependency relationships; only versions were used")
    for name, versions in lock.versions.items():
        if name in graph.nodes:
            graph.nodes[name].locked_versions = sorted(versions, key=_sort_key)
    # Follow locked edges from the project and every node already in the graph, to a fixed point: the lock can
    # reach distributions the installed metadata did not (not installed here, or locked for this platform only).
    processed: set[int] = set()
    changed = True
    while changed:
        changed = False
        for position, edge in enumerate(lock.edges):
            if position in processed or (edge.parent != PROJECT and edge.parent not in graph.nodes):
                continue
            processed.add(position)
            changed = True
            if edge.marker:
                try:
                    edge.active, _ = _evaluate(Marker(edge.marker), (), env)
                except InvalidMarker:
                    edge.active = None
            if edge.active is False:
                graph.skipped_inactive += 1
                continue
            if edge.child not in graph.nodes:
                info = installed.get(edge.child)
                graph.nodes[edge.child] = Node(edge.child, installed_version=info.version if info else None,
                                               locked_versions=sorted(lock.versions.get(edge.child, []), key=_sort_key))
            if edge.parent == PROJECT:
                child = graph.nodes[edge.child]
                child.direct = True
                if edge.group and edge.group not in child.groups:
                    child.groups.append(edge.group)
            graph.edges.append(edge)


def _sort_key(version: str) -> Any:
    try:
        return (0, Version(version))
    except InvalidVersion:
        return (1, version)


def _strongly_connected(graph: DependencyGraph) -> list[list[str]]:
    """Cycles: strongly connected components with more than one node (iterative Tarjan)."""
    adjacency: dict[str, list[str]] = {}
    for edge in graph.edges:
        if edge.active is True and edge.parent != PROJECT:
            adjacency.setdefault(edge.parent, []).append(edge.child)
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    result: list[list[str]] = []
    counter = 0
    for start in sorted(adjacency):
        if start in index:
            continue
        work = [(start, iter(sorted(set(adjacency.get(start, [])))))]
        index[start] = low[start] = counter
        counter += 1
        stack.append(start)
        on_stack.add(start)
        while work:
            current, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(set(adjacency.get(child, []))))))
                    advanced = True
                    break
                if child in on_stack:
                    low[current] = min(low[current], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[current])
            if low[current] == index[current]:
                component = []
                while True:
                    item = stack.pop()
                    on_stack.discard(item)
                    component.append(item)
                    if item == current:
                        break
                if len(component) > 1:
                    result.append(sorted(component))
    return sorted(result)


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------

def _edge_evidence(edge: Edge) -> Evidence:
    requirement = f"{edge.child}{edge.specifier}" + (f"; {edge.marker}" if edge.marker else "")
    parent = "the project" if edge.parent == PROJECT else edge.parent
    return Evidence("graph", edge.source or edge.relation, f"{parent} requires {requirement} ({edge.relation})",
                    {"parent": edge.parent, "child": edge.child, "relation": edge.relation, "specifier": edge.specifier})


def _edge_subject(edge: Edge) -> str:
    """Edge-level findings are about one requirement, so the subject names it (distinct ids per parent and group)."""
    return f"{edge.parent}->{edge.child}" + (f" [{edge.group}]" if edge.group else "") + (f" [{edge.relation}]" if edge.relation != DECLARED else "")


def _findings(graph: DependencyGraph, duplicates: dict[str, list[str]], surface: Any) -> list[Finding]:
    findings: list[Finding] = []
    for edge in graph.edges:
        child = graph.nodes.get(edge.child)
        if child is None or edge.active is not True or edge.relation == INFERRED:
            continue
        if not child.installed_version and edge.relation in (DECLARED, INSTALLED):
            runtime = edge.relation == INSTALLED or edge.group == RUNTIME
            findings.append(Finding(
                ENGINE, DEPENDENCY_MISSING, CONFIRMED, HIGH if runtime else MEDIUM, edge.child, _edge_subject(edge),
                f"{edge.child} is required by {'the project' if edge.parent == PROJECT else edge.parent} but is not installed",
                [_edge_evidence(edge), Evidence("graph", "installed environment", f"no installed distribution named {edge.child}")],
                limitations=["checked against the environment SAMANTA runs in"],
            ))
        elif edge.satisfied is False:
            findings.append(Finding(
                ENGINE, CONSTRAINT_VIOLATED, CONFIRMED, HIGH, edge.child, _edge_subject(edge),
                f"installed {edge.child} {child.installed_version} does not satisfy {edge.specifier} "
                f"required by {'the project' if edge.parent == PROJECT else edge.parent}",
                [_edge_evidence(edge), Evidence("graph", "installed environment", f"{edge.child} {child.installed_version} is installed")],
            ))
    for edge in graph.edges:
        if edge.active is None:
            findings.append(Finding(
                ENGINE, MARKER_UNEVALUABLE, UNKNOWN, LOW, edge.child, _edge_subject(edge),
                f"the marker on {edge.parent} -> {edge.child} could not be evaluated: {edge.marker}", [_edge_evidence(edge)],
            ))
    if surface is not None:
        for name in surface.undeclared:
            key = canonicalize_name(name)
            usage = surface.dependencies.get(key)
            first_use: dict[str, int] = {}
            for api in usage.apis.values() if usage else ():
                for ref in api.references:
                    first_use[ref.file] = min(first_use.get(ref.file, ref.line), ref.line)
            locations = [Location(file, line) for file, line in sorted(first_use.items())]  # first use per file; no invented lines
            paths = [p for p in graph.paths(key) if len(p) > 2]
            how = f"installed only through {' -> '.join(paths[0][1:])}" if paths else "not required by any declared dependency"
            findings.append(Finding(
                ENGINE, DEPENDENCY_UNDECLARED, CONFIRMED, MEDIUM, key, key,
                f"the project imports {key} but does not declare it ({how})",
                [Evidence("static-usage", "project source", f"{key} is imported in {len(usage.imported_in) if usage else 0} file(s)"),
                 Evidence("graph", "project declarations", f"{key} is not in {', '.join(graph.sources) or 'any declaration file'}")],
                locations[:20],
            ))
    for name, node in sorted(graph.nodes.items()):
        for problem in node.problems:
            findings.append(Finding(ENGINE, METADATA_INVALID, UNKNOWN, LOW, name, name, f"{name}: {problem}",
                                    [Evidence("graph", f"{name} installed metadata", problem)]))
        if node.installed_version and node.locked_versions and node.installed_version not in node.locked_versions:
            findings.append(Finding(
                ENGINE, LOCK_DRIFT, CONFIRMED, LOW, name, name,
                f"{name} {node.installed_version} is installed but {graph.lock_file} pins {', '.join(node.locked_versions)}",
                [Evidence("graph", graph.lock_file or "lock file", f"locked: {', '.join(node.locked_versions)}"),
                 Evidence("graph", "installed environment", f"installed: {node.installed_version}")],
            ))
    for name, copies in sorted(duplicates.items()):
        if name in graph.nodes:
            findings.append(Finding(
                ENGINE, DUPLICATE_INSTALLATION, CONFIRMED, MEDIUM, name, name,
                f"{name} is installed more than once; the first on the path is used: {'; '.join(copies)}",
                [Evidence("graph", "installed environment", f"{len(copies)} installations of {name}")],
            ))
    for cycle in graph.cycles():
        findings.append(Finding(
            ENGINE, DEPENDENCY_CYCLE, CONFIRMED, INFO, cycle[0], " -> ".join(cycle),
            f"dependency cycle: {' -> '.join(cycle)}",
            [_edge_evidence(e) for e in graph.edges if e.active is True and e.parent in cycle and e.child in cycle][:10],
        ))
    return findings


__all__ = [
    "CODES",
    "CONSTRAINT_VIOLATED",
    "DECLARED",
    "DEPENDENCY_CYCLE",
    "DEPENDENCY_MISSING",
    "DEPENDENCY_UNDECLARED",
    "DUPLICATE_INSTALLATION",
    "INFERRED",
    "INSTALLED",
    "LOCK_DRIFT",
    "MARKER_UNEVALUABLE",
    "METADATA_INVALID",
    "PROJECT",
    "RESOLVED",
    "DependencyGraph",
    "Edge",
    "Node",
    "build_graph",
]
