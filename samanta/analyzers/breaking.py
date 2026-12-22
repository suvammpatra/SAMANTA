"""BREAK: which changes between two releases of a dependency affect this project.

For one distribution, BREAK loads the static API of two releases (through
the same :class:`~samanta.analyzers.releases.ReleaseHistory` and cache as
FLOOR), takes the project's usage of that distribution from SURFACE, and
checks every used API and every call shape against both releases.

Findings use the shared evidence model (:mod:`samanta.evidence`):

* ``confirmed``: the project's resolved usage fails against the new release
  (a used name is gone, a call no longer binds);
* ``possible``: the change is real but its effect depends on values or code
  that static analysis cannot see (a changed default the project relies on,
  a kind change, a signature change of an API that is referenced but not
  called);
* ``unknown``: the new release cannot be analysed for that API (compiled
  module without a stub, dynamic module, undecidable signature).

Nothing here executes code from either release.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from collections.abc import Callable, Iterable, Sequence

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.analyzers.api_diff import (
    DEFAULT_CHANGED,
    PARAM_ABSORBED,
    ApiChange,
    change_counts,
    describe,
    diff_indexes,
    missing_required,
    param_changes,
    signature_of,
)
from samanta.analyzers.api_index import FOUND, MISSING, ApiIndex, Resolution, call_compatibility
from samanta.analyzers.api_surface import ApiUsage, DependencySurface, Reference, SurfaceReport, analyze_surface
from samanta.analyzers.dependency import import_names_for
from samanta.analyzers.releases import (
    DEFAULT_INDEX_URL,
    ApiCache,
    LocalDirectory,
    PyPIIndex,
    Release,
    ReleaseError,
    ReleaseHistory,
    Snapshot,
)
from samanta.evidence import (
    CONFIRMED,
    HIGH,
    INFO,
    LOW,
    MEDIUM,
    POSSIBLE,
    UNKNOWN,
    Evidence,
    Finding,
    Location,
    count_by,
    sort_findings,
)
from samanta.storage.metadata import installed_version

ENGINE = "break"

# Finding codes. Certainty and severity are fixed per code (docs/break.md).
API_REMOVED = "api-removed"
CALL_INCOMPATIBLE = "call-incompatible"
KIND_CHANGED = "kind-changed"
SIGNATURE_CHANGED = "signature-changed"
DEFAULT_CHANGED_CODE = "default-changed"
KEYWORD_ABSORBED = "keyword-absorbed"
API_DEPRECATED = "api-deprecated"
API_UNVERIFIABLE = "api-unverifiable"
CALL_UNVERIFIABLE = "call-unverifiable"
API_ADDED = "api-added"
CODES = {
    API_REMOVED: (CONFIRMED, HIGH),
    CALL_INCOMPATIBLE: (CONFIRMED, HIGH),
    KIND_CHANGED: (POSSIBLE, MEDIUM),
    SIGNATURE_CHANGED: (POSSIBLE, MEDIUM),
    DEFAULT_CHANGED_CODE: (POSSIBLE, MEDIUM),
    KEYWORD_ABSORBED: (POSSIBLE, MEDIUM),
    API_DEPRECATED: (CONFIRMED, LOW),
    API_UNVERIFIABLE: (UNKNOWN, MEDIUM),
    CALL_UNVERIFIABLE: (UNKNOWN, MEDIUM),
    API_ADDED: (CONFIRMED, INFO),
}
BREAKING_SEVERITIES = (HIGH, MEDIUM)
FAIL_LEVELS = ("confirmed", "possible", "never")


class BreakError(ValueError):
    """BREAK could not run: unknown distribution or version, no release data, offline without cache."""


@dataclass
class BreakReport:
    project_dir: Path
    project_name: str | None
    distribution: str
    from_version: str
    to_version: str
    source: str
    offline: bool
    from_file: str = ""
    to_file: str = ""
    roots: tuple[str, ...] = ()
    findings: list[Finding] = field(default_factory=list)
    apis_checked: int = 0
    apis_unchanged: int = 0
    unresolved_references: int = 0
    unresolved_examples: list[str] = field(default_factory=list)
    not_in_either: list[str] = field(default_factory=list)  # used names found in neither release
    library_changes: list[ApiChange] | None = None  # only with all_changes=True
    downloads: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    cache: str | None = None

    @property
    def breaking(self) -> list[Finding]:
        return [f for f in self.findings if f.severity in BREAKING_SEVERITIES and f.certainty in (CONFIRMED, POSSIBLE)]

    def fails(self, level: str = "confirmed") -> bool:
        """Does the report fail at this ``--fail-on`` level?"""
        if level == "never":
            return False
        wanted = (CONFIRMED,) if level == "confirmed" else (CONFIRMED, POSSIBLE)
        return any(f.certainty in wanted for f in self.breaking)

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        data: dict[str, Any] = {
            "kind": "break",
            "samanta_version": __version__,
            "schema_version": 1,
            "project": {"dir": str(self.project_dir), "name": self.project_name},
            "distribution": self.distribution,
            "from": {"version": self.from_version, "file": self.from_file},
            "to": {"version": self.to_version, "file": self.to_file},
            "import_names": list(self.roots),
            "source": self.source,
            "offline": self.offline,
            "cache": self.cache,
            "summary": {
                "apis_checked": self.apis_checked,
                "apis_unchanged": self.apis_unchanged,
                "findings": len(self.findings),
                "breaking": len(self.breaking),
                "certainty": count_by(self.findings, "certainty"),
                "severity": count_by(self.findings, "severity"),
            },
            "findings": [f.to_dict() for f in self.findings],
            "unassessed": {
                "unresolved_references": self.unresolved_references,
                "unresolved_examples": self.unresolved_examples,
                "not_in_either_release": self.not_in_either,
            },
            "downloads": self.downloads,
            "notes": self.notes,
        }
        if self.library_changes is not None:
            data["library_changes"] = {
                "counts": change_counts(self.library_changes),
                "changes": [c.to_dict() for c in self.library_changes],
            }
        return data


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def analyze_break(
    project_dir: str | os.PathLike[str],
    distribution: str,
    *,
    from_version: str | None = None,
    to_version: str | None = None,
    history: ReleaseHistory | None = None,
    index_url: str = DEFAULT_INDEX_URL,
    find_links: str | os.PathLike[str] | None = None,
    offline: bool = False,
    refresh: bool = False,
    cache_dir: str | os.PathLike[str] | None = None,
    use_cache: bool = True,
    paths: Sequence[str | os.PathLike[str]] = (),
    exclude: Sequence[str] = (),
    tapes: Iterable[Any] = (),
    all_changes: bool = False,
    surface: SurfaceReport | None = None,
    remap: bool | None = None,
) -> BreakReport:
    """Find the changes between two releases of ``distribution`` that affect the project.

    ``from_version`` defaults to the installed version, ``to_version`` to the
    newest stable, non-yanked release. Releases come from ``history`` if given,
    otherwise from ``find_links`` or ``index_url`` through the cache, exactly
    as for :func:`samanta.analyze_floor`. ``all_changes`` also lists every
    change to the public API, used or not. Raises :class:`BreakError` when the
    analysis cannot run.

    ``surface`` reuses a SURFACE report for the import names and the installed
    version. ``remap`` (default: true unless ``surface`` is given) maps the
    project's usage again against the baseline release, so that receiver types
    come from the version being upgraded from even when it is not installed;
    without it the given report's usage is checked as it is.
    """
    name = canonicalize_name(distribution)
    reanalyze: Callable[[ApiIndex, tuple[str, ...]], SurfaceReport] | None = None
    if remap is None:
        remap = surface is None
    if surface is None:
        surface = analyze_surface(project_dir, paths=paths, exclude=exclude, tapes=tapes)
    if remap:

        def reanalyze(index: ApiIndex, roots: tuple[str, ...]) -> SurfaceReport:
            # The usage is mapped against the baseline release rather than whatever is installed: receiver
            # types and re-exports then come from the version being upgraded from, and a distribution that is
            # neither installed nor declared is still attributed by its import names.
            return analyze_surface(
                project_dir, paths=paths, exclude=exclude, tapes=tapes, import_hints={root: name for root in roots}, indexes={name: index},
            )
    usage = surface.dependencies.get(name)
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
    try:
        return _run(surface, usage, name, from_version, to_version, history, cache, all_changes, reanalyze)
    finally:
        if owns_cache and cache is not None:
            cache.close()


def _roots(name: str, usage: DependencySurface | None) -> tuple[str, ...]:
    if usage is not None and usage.import_names:
        return tuple(sorted(usage.import_names))
    installed = import_names_for(name)
    if installed:
        return tuple(sorted(installed))
    return (name.replace("-", "_"),)


def _pick(releases: list[Release], wanted: str | None, name: str, role: str) -> Release:
    if wanted is None:
        stable = [r for r in releases if not r.yanked and not r.version.is_prerelease and r.best_file() is not None]
        if not stable:
            raise BreakError(f"{name} has no stable, non-yanked release with a wheel or sdist")
        return max(stable, key=lambda r: r.version)
    try:
        version = Version(wanted)
    except InvalidVersion as exc:
        raise BreakError(f"--{role} {wanted!r} is not a valid version") from exc
    for release in releases:
        if release.version == version:
            return release
    raise BreakError(f"{name} {wanted} is not in the release list ({len(releases)} releases known)")


def _snapshot(history: ReleaseHistory, name: str, release: Release, roots: tuple[str, ...]) -> Snapshot:
    try:
        snapshot = history.snapshot(name, release, roots)
    except ReleaseError as exc:
        raise BreakError(f"cannot read {name} {release.version}: {exc}") from exc
    if not any(module.split(".")[0] in roots for module in [*snapshot.modules, *snapshot.opaque]):
        raise BreakError(f"{snapshot.filename} contains no module named {', '.join(roots)}")
    return snapshot


def _run(
    surface: SurfaceReport,
    usage: DependencySurface | None,
    name: str,
    from_version: str | None,
    to_version: str | None,
    history: ReleaseHistory,
    cache: ApiCache | None,
    all_changes: bool,
    reanalyze: Callable[[ApiIndex, tuple[str, ...]], SurfaceReport] | None = None,
) -> BreakReport:
    if from_version is None:
        from_version = (usage.installed_version if usage is not None else None) or installed_version(name)
        if from_version is None:
            raise BreakError(f"{name} is not installed; pass --from VERSION")
    try:
        releases = history.releases(name)
    except ReleaseError as exc:
        raise BreakError(f"no release list for {name}: {exc}") from exc
    if not releases:
        raise BreakError(f"no releases of {name} found in {history.source.label}")
    old_release = _pick(releases, from_version, name, "from")
    new_release = _pick(releases, to_version, name, "to")
    if old_release.version == new_release.version:
        raise BreakError(f"--from and --to are the same version ({old_release.version})")
    roots = _roots(name, usage)
    old_snapshot = _snapshot(history, name, old_release, roots)
    new_snapshot = _snapshot(history, name, new_release, roots)
    report = BreakReport(
        project_dir=surface.project_dir,
        project_name=surface.project_name,
        distribution=name,
        from_version=str(old_release.version),
        to_version=str(new_release.version),
        source=history.source.label,
        offline=history.offline,
        from_file=old_snapshot.filename,
        to_file=new_snapshot.filename,
        roots=roots,
        cache=str(cache.path) if cache is not None else None,
    )
    for snapshot in (old_snapshot, new_snapshot):
        report.notes.extend(f"{snapshot.distribution} {snapshot.version}: {problem}" for problem in snapshot.problems[:10])
    old_index, new_index = old_snapshot.index(), new_snapshot.index()
    if reanalyze is not None:
        surface = reanalyze(old_index, roots)
        usage = surface.dependencies.get(name)
    if usage is None:
        report.notes.append(f"the analysed files do not import {name}; no project usage to check")
    else:
        _ProjectCheck(report, usage, old_index, new_index, old_snapshot, new_snapshot).run()
    if all_changes:
        report.library_changes = diff_indexes(old_index, new_index, old_snapshot.infos, new_snapshot.infos, roots)
    report.findings = sort_findings(report.findings)
    report.downloads = list(history.downloads)
    if cache is not None:
        report.notes.extend(cache.problems)
    return report


# ---------------------------------------------------------------------------
# Usage check
# ---------------------------------------------------------------------------

def _label(snapshot: Snapshot) -> str:
    return f"{snapshot.distribution} {snapshot.version} ({snapshot.filename})"


class _ProjectCheck:
    def __init__(
        self, report: BreakReport, usage: DependencySurface, old: ApiIndex, new: ApiIndex, old_snapshot: Snapshot, new_snapshot: Snapshot,
    ) -> None:
        self.report = report
        self.usage = usage
        self.old = old
        self.new = new
        self.old_label = _label(old_snapshot)
        self.new_label = _label(new_snapshot)

    def run(self) -> None:
        report = self.report
        report.unresolved_references = len(self.usage.unresolved)
        report.unresolved_examples = [f"{u.file}:{u.line} {u.expression} ({u.reason})" for u in self.usage.unresolved[:10]]
        for api in sorted(self.usage.apis.values(), key=lambda a: a.name):
            report.apis_checked += 1
            before_count = len(report.findings)
            self.check(api)
            if len(report.findings) == before_count and api.name not in report.not_in_either:
                report.apis_unchanged += 1

    # -- helpers -------------------------------------------------------------------
    def add(self, code: str, api: ApiUsage, message: str, evidence: list[Evidence], refs: Iterable[Reference] = (), limitations: Iterable[str] = ()) -> None:
        certainty, severity = CODES[code]
        locations = sorted({Location(r.file, r.line) for r in refs}, key=lambda loc: (loc.file, loc.line))
        if not locations:
            locations = sorted({Location(r.file, r.line) for r in api.references}, key=lambda loc: (loc.file, loc.line))
        usage_evidence = Evidence(
            "static-usage" if api.references else "tape",
            "project source" if api.references else "recorded calls",
            f"{api.name} is referenced {len(api.references)} time(s)" + (f" and was called {api.observed} time(s) in tapes" if api.observed else ""),
        )
        limits = list(limitations)
        if not api.references and api.observed:
            limits.append("only observed in tapes: call shapes were not checked statically")
        self.report.findings.append(Finding(ENGINE, code, certainty, severity, self.report.distribution, api.name, message, [*evidence, usage_evidence], locations, limits))

    def side(self, label: str, index: ApiIndex, resolution: Resolution, role: str) -> Evidence:
        if resolution.status == FOUND:
            where = f" (defined at {resolution.canonical})" if resolution.canonical and resolution.canonical != resolution.name else ""
            detail = f"{role}: {resolution.name} is a {describe(index, resolution)}{where}"
        else:
            detail = f"{role}: {resolution.name} is {resolution.status}" + (f" ({resolution.reason})" if resolution.reason else "")
        return Evidence("release-snapshot", label, detail, {"status": resolution.status, "kind": resolution.kind})

    # -- the check of one used API ---------------------------------------------------
    def check(self, api: ApiUsage) -> None:
        before = self.old.resolve(api.name)
        after = self.new.resolve(api.name)
        evidence = [self.side(self.old_label, self.old, before, "before"), self.side(self.new_label, self.new, after, "after")]
        if after.status == MISSING:
            if before.status == MISSING:
                self.report.not_in_either.append(api.name)
                return
            self.add(API_REMOVED, api, f"{api.name} does not exist in {self.report.to_version}", evidence,
                     limitations=[] if before.status == FOUND else [f"its presence in {self.report.from_version} could not be established"])
            return
        if after.status != FOUND:
            self.add(API_UNVERIFIABLE, api, f"{api.name} cannot be analysed in {self.report.to_version}: {after.reason}", evidence,
                     limitations=[after.reason or "not resolvable statically"])
            return
        if before.status == MISSING:
            self.add(API_ADDED, api, f"{api.name} does not exist in {self.report.from_version} but does in {self.report.to_version}", evidence)
            return
        if before.status != FOUND:
            self.add(API_UNVERIFIABLE, api, f"{api.name} cannot be analysed in {self.report.from_version}: {before.reason}", evidence,
                     limitations=[before.reason or "not resolvable statically"])
            return
        if before.kind != after.kind and {before.kind, after.kind} != {"function", "method"}:
            self.add(KIND_CHANGED, api, f"{api.name} changed from a {before.kind} to a {after.kind}", evidence,
                     limitations=["whether the project's use still works depends on how it is used at run time"])
        self.check_calls(api, before, after, evidence)
        if after.symbol is not None and after.symbol.deprecated and not (before.symbol is not None and before.symbol.deprecated):
            self.add(API_DEPRECATED, api, f"{api.name} is deprecated in {self.report.to_version} ({after.symbol.deprecated})", evidence)

    def check_calls(self, api: ApiUsage, before: Resolution, after: Resolution, evidence: list[Evidence]) -> None:
        old_params, _ = signature_of(self.old, before)
        new_params, new_reason = signature_of(self.new, after)
        changes = param_changes(old_params, new_params) if old_params is not None and new_params is not None else []
        if changes:
            evidence = [*evidence, Evidence("release-snapshot", f"{self.old_label} -> {self.new_label}", "; ".join(c.detail for c in changes),
                                            {"changes": [c.code for c in changes]})]
        calls = [r for r in api.references if r.kind == "call"]
        broken: dict[str, list[Reference]] = {}
        undecided: dict[str, list[Reference]] = {}
        for ref in calls:
            old_ok, _ = call_compatibility(self.old, before, ref.positional, ref.keywords, ref.star_args)
            new_ok, why = call_compatibility(self.new, after, ref.positional, ref.keywords, ref.star_args)
            if new_ok is True and new_params is not None:
                missing = missing_required(new_params, ref.positional, ref.keywords, ref.star_args)
                old_missing = missing_required(old_params, ref.positional, ref.keywords, ref.star_args) if old_params is not None else None
                if missing and not old_missing:
                    new_ok, why = False, missing
            if old_ok is False:
                continue  # already did not bind before the upgrade: a SURFACE signature problem, not a change
            if new_ok is False:
                broken.setdefault(why or "does not bind", []).append(ref)
            elif new_ok is None and (changes or old_params is None or new_params is None) and old_ok is True:
                undecided.setdefault(why or new_reason or "signature not comparable", []).append(ref)
        for why, refs in sorted(broken.items()):
            self.add(CALL_INCOMPATIBLE, api, f"call to {api.name} no longer binds in {self.report.to_version}: {why}", evidence, refs)
        for why, refs in sorted(undecided.items()):
            self.add(CALL_UNVERIFIABLE, api, f"call to {api.name} cannot be checked against {self.report.to_version}: {why}", evidence, refs,
                     limitations=[why])
        defaults = [c for c in changes if c.code == DEFAULT_CHANGED]
        if defaults and new_params is not None:
            positions = [p.name for p in new_params if p.kind in ("positional-only", "positional")]
            for change in defaults:
                relying = [
                    r for r in calls
                    if r.star_args or (change.param not in r.keywords and not (change.param in positions and positions.index(change.param) < r.positional))
                ]
                if relying or not calls:
                    self.add(DEFAULT_CHANGED_CODE, api, f"{api.name}: {change.detail}; the project relies on the default", evidence, relying,
                             limitations=["the effect of a different default depends on the library's behaviour"] + (
                                 ["no call site was found: the API may be called indirectly"] if not calls else []))
        for change in (c for c in changes if c.code == PARAM_ABSORBED):
            # The call still binds (**kwargs takes the keyword), but the parameter it named is gone from the
            # signature: whether the keyword still has an effect, is ignored or fails further down is the
            # library's code, which is not analysed. Only calls that pass that keyword are affected.
            passing = [r for r in calls if change.param in r.keywords]
            if passing:
                self.add(KEYWORD_ABSORBED, api, f"call to {api.name} passes {change.param}=, which {self.report.to_version} no longer declares; "
                         "only **kwargs accepts it", evidence, passing,
                         limitations=["what the library does with a keyword it receives through **kwargs is not analysed: "
                                      "it may still be supported, ignored, or rejected further down"])
        breaking = [c for c in changes if c.breaking]
        if breaking and not calls and api.references:
            self.add(SIGNATURE_CHANGED, api, f"{api.name}'s signature changed in {self.report.to_version} and the project refers to it without a visible call",
                     evidence, limitations=["the project may call it indirectly (callback, alias, subclass)"])


__all__ = [
    "API_ADDED",
    "API_DEPRECATED",
    "API_REMOVED",
    "API_UNVERIFIABLE",
    "CALL_INCOMPATIBLE",
    "CALL_UNVERIFIABLE",
    "CODES",
    "DEFAULT_CHANGED_CODE",
    "KEYWORD_ABSORBED",
    "FAIL_LEVELS",
    "KIND_CHANGED",
    "SIGNATURE_CHANGED",
    "BreakError",
    "BreakReport",
    "analyze_break",
]
