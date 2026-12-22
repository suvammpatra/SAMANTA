"""Dependency metadata detection.

Reads the dependencies a project *declares* (``pyproject.toml`` runtime
dependencies, optional-dependency extras, PEP 735 dependency groups and
top-level ``requirements*.txt`` files), and reports for each one:

* the installed version in the current environment (if any);
* whether that version satisfies the declared specifier;
* whether the requirement's environment marker applies here;
* the top-level import names the installed distribution provides.

Lines that cannot be interpreted are listed explicitly, never dropped.
"""

from __future__ import annotations

import os
import re
import tomllib
from importlib import metadata as importlib_metadata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.storage.metadata import installed_version, top_level_names

RUNTIME = "runtime"


@dataclass
class DependencyInfo:
    requirement: str
    name: str
    specifier: str
    group: str
    marker_applies: bool
    installed_version: str | None
    satisfied: bool | None
    import_names: list[str] = field(default_factory=list)
    note: str | None = None
    source: str = ""  # where it is declared, e.g. "pyproject.toml [project.dependencies]"

    @property
    def status(self) -> str:
        if not self.marker_applies:
            return "marker-excluded"
        if self.installed_version is None:
            return "not-installed"
        if self.satisfied is False:
            return "version-mismatch"
        if self.satisfied is None:
            return "unknown"
        return "ok"


@dataclass
class UnparsedLine:
    source: str
    text: str
    reason: str


@dataclass
class DependencyReport:
    project_dir: Path
    project_name: str | None
    sources: list[str] = field(default_factory=list)
    dependencies: list[DependencyInfo] = field(default_factory=list)
    unparsed: list[UnparsedLine] = field(default_factory=list)

    def runtime_import_names(self) -> list[str]:
        """Import names of installed, applicable runtime dependencies (for ``samanta init``)."""
        names: list[str] = []
        for dep in self.dependencies:
            if dep.group == RUNTIME and dep.marker_applies and dep.installed_version is not None:
                for name in dep.import_names:
                    if name not in names:
                        names.append(name)
        return names

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "dependencies",
            "samanta_version": __version__,
            "project_dir": str(self.project_dir),
            "project_name": self.project_name,
            "sources": self.sources,
            "dependencies": [dict(asdict(d), status=d.status) for d in self.dependencies],
            "unparsed": [asdict(u) for u in self.unparsed],
        }


def analyze_project(project_dir: str | os.PathLike[str]) -> DependencyReport:
    root = Path(project_dir).resolve()
    report = DependencyReport(project_dir=root, project_name=None)
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        _read_pyproject(pyproject, report)
    for requirements in sorted(root.glob("requirements*.txt")):
        _read_requirements(requirements, report)
    return report


def _read_pyproject(path: Path, report: DependencyReport) -> None:
    report.sources.append(path.name)
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        report.unparsed.append(UnparsedLine(path.name, "<whole file>", f"invalid TOML, dependencies not read: {exc}"))
        return
    project = _table(data, "project", path, report)
    name = project.get("name")
    report.project_name = name if isinstance(name, str) else None
    for text in _strings(project.get("dependencies", []), path, "project.dependencies", report):
        _add(report, text, RUNTIME, f"{path.name} [project.dependencies]")
    for extra, items in _table(project, "optional-dependencies", path, report).items():
        for text in _strings(items, path, f"project.optional-dependencies.{extra}", report):
            _add(report, text, f"extra:{extra}", f"{path.name} [project.optional-dependencies.{extra}]")
    groups = _table(data, "dependency-groups", path, report)
    for group in groups:
        for text in _expand_group(groups, group, (), path, report):
            _add(report, text, f"group:{group}", f"{path.name} [dependency-groups.{group}]")


def _table(data: dict[str, Any], key: str, path: Path, report: DependencyReport) -> dict[str, Any]:
    value = data.get(key, {})
    if isinstance(value, dict):
        return value
    report.unparsed.append(UnparsedLine(path.name, f"{key} = {value!r}"[:200], f"{key} must be a table; ignored"))
    return {}


def _strings(value: Any, path: Path, where: str, report: DependencyReport) -> list[str]:
    """``value`` as a list of requirement strings; anything else is reported, not guessed at."""
    if not isinstance(value, list):
        report.unparsed.append(UnparsedLine(path.name, f"{where} = {value!r}"[:200], f"{where} must be an array of strings; ignored"))
        return []
    items = []
    for item in value:
        if isinstance(item, str):
            items.append(item)
        else:
            report.unparsed.append(UnparsedLine(path.name, repr(item)[:200], f"entry of {where} is not a string; ignored"))
    return items


def _expand_group(groups: dict[str, Any], name: str, seen: tuple[str, ...], path: Path, report: DependencyReport) -> list[str]:
    if name in seen:
        report.unparsed.append(UnparsedLine(path.name, f"include-group = {name!r}", "dependency group include cycle"))
        return []
    items: list[str] = []
    entries = groups.get(name, [])
    if not isinstance(entries, list):
        report.unparsed.append(UnparsedLine(path.name, f"{name} = {entries!r}"[:200], f"dependency group {name!r} must be an array; ignored"))
        return []
    for entry in entries:
        if isinstance(entry, str):
            items.append(entry)
        elif isinstance(entry, dict) and isinstance(entry.get("include-group"), str):
            items.extend(_expand_group(groups, entry["include-group"], (*seen, name), path, report))
        else:
            report.unparsed.append(UnparsedLine(path.name, repr(entry), f"unsupported entry in dependency group {name!r}"))
    return items


def _read_requirements(path: Path, report: DependencyReport) -> None:
    report.sources.append(path.name)
    logical: list[str] = []
    buffer = ""
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        report.unparsed.append(UnparsedLine(path.name, "<whole file>", f"not UTF-8 text, not read: {exc}"))
        return
    for raw in content.splitlines():
        line = raw.rstrip()
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        logical.append(buffer + line)
        buffer = ""
    if buffer:
        logical.append(buffer)
    for line in logical:
        text = re.sub(r"(^|\s)#.*$", "", line).strip()
        if not text:
            continue
        if text.startswith("-"):
            report.unparsed.append(UnparsedLine(path.name, text, "pip option lines (-r, -e, --index-url, ...) are not interpreted"))
            continue
        _add(report, text, f"requirements:{path.name}", path.name)


def _add(report: DependencyReport, text: str, group: str, source: str) -> None:
    try:
        requirement = Requirement(text)
    except InvalidRequirement as exc:
        report.unparsed.append(UnparsedLine(source, text, f"invalid requirement: {exc}"))
        return
    try:
        marker_applies = requirement.marker.evaluate() if requirement.marker is not None else True
    except Exception as exc:  # packaging raises several types for markers it cannot evaluate here
        report.unparsed.append(UnparsedLine(source, text, f"environment marker could not be evaluated: {exc}"))
        return
    version = installed_version(requirement.name)
    satisfied: bool | None = None
    note = None
    if requirement.url:
        note = "direct URL requirement; version constraint not checked"
    elif version is not None:
        try:
            satisfied = requirement.specifier.contains(Version(version), prereleases=True)
        except InvalidVersion:
            note = f"installed version {version!r} is not PEP 440 compliant"
    report.dependencies.append(
        DependencyInfo(
            requirement=text,
            name=canonicalize_name(requirement.name),
            specifier=str(requirement.specifier),
            group=group,
            marker_applies=marker_applies,
            installed_version=version,
            satisfied=satisfied,
            import_names=import_names_for(requirement.name) if version is not None else [],
            note=note,
            source=source,
        )
    )


def import_names_for(distribution: str) -> list[str]:
    """Top-level import names provided by an installed distribution."""
    found = next(iter(importlib_metadata.distributions(name=canonicalize_name(distribution))), None)  # by name: no scan of every distribution
    names = sorted(top_level_names(found)) if found is not None else []
    public = [name for name in names if not name.startswith("_") and name.isidentifier()]
    return public or [name for name in names if name.isidentifier()]
