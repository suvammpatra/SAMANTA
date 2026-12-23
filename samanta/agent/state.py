"""Build, save and load the agent state: every engine's findings for one project, in one document.

``inspect_project`` runs the offline engines (GRAPH, SURFACE + tapes ->
COVERAGE) and, when asked, the release-data engines (BREAK, FLOOR). It
converts every engine's findings into one list with stable ids, moves their
evidence into a de-duplicated table, adds a deterministic "next" action per
finding, and records what each engine could not do. Nothing is upgraded,
installed, executed or published: this module only reads.

The state is a JSON document in ``.samanta/agent/state.json``; the previous
one is kept as ``previous.json`` so an agent can ask what changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any
from collections.abc import Iterable

from packaging.utils import canonicalize_name

from samanta.evidence import CONFIRMED, HIGH, INFO, LOW, POSSIBLE, UNKNOWN, Evidence, Finding, Location, sort_findings

STATE_KIND = "agent-state"
SCHEMA_VERSION = 1
STATE_DIR = Path(".samanta") / "agent"
STATE_FILE = "state.json"
PREVIOUS_FILE = "previous.json"
MAX_STATE_BYTES = 200_000_000

DEPENDENCY_FILES = ("pyproject.toml", "setup.cfg", "setup.py", "uv.lock", "pylock.toml", "samanta.toml")

# Deterministic next actions, per finding code. ``{subject}``, ``{distribution}`` and ``{to}`` are filled in.
NEXT_ACTIONS = {
    "api-removed": "replace {subject} at the listed locations before upgrading {distribution} to {to}",
    "call-incompatible": "change the listed calls to match the {to} signature of {subject}",
    "kind-changed": "review how {subject} is used: it is a different kind of object in {to}",
    "signature-changed": "check the listed calls against the {to} signature of {subject}",
    "default-changed": "check whether the listed calls rely on the old default of {subject}",
    "keyword-absorbed": "check in the {to} documentation of {subject} whether the keyword passed at the listed calls is still supported",
    "api-deprecated": "plan a replacement for {subject}; it is deprecated in {to}",
    "api-unverifiable": "verify {subject} by hand: the release could not be analysed for it",
    "call-unverifiable": "verify the listed calls to {subject} by hand: their arguments could not be checked",
    "api-added": "no action needed",
    "dependency-missing": "install the missing distribution or correct the requirement ({subject})",
    "constraint-violated": "install a version the constraint allows, or relax the constraint ({subject})",
    "dependency-undeclared": "declare {distribution} in the project's dependencies",
    "metadata-invalid": "reinstall {distribution}: its installed metadata could not be read",
    "marker-unevaluable": "check the environment marker on {subject} by hand",
    "dependency-cycle": "no action needed unless the cycle causes import-order problems",
    "lock-drift": "sync the environment with the lock file, or update the lock",
    "duplicate-installation": "remove the shadowed copy of {distribution}",
    "affected-api-unobserved": "record a run that exercises {subject} (samanta record) to confirm the upgrade behaviour",
    "floor-too-low": "raise the lower bound of {distribution} (see the message for the evidence)",
    "floor-over-tight": "optional: the lower bound of {distribution} could be relaxed",
    "floor-unverifiable": "review the lower bound of {distribution} by hand: the evidence is incomplete",
    "vulnerable-dependency": "upgrade {distribution} to a fixed version (see data.remediation; samanta fix --security can propose the constraint)",
    "advisory-data-unavailable": "fetch advisories (run samanta security without --offline) or import an OSV export (--import-advisories PATH)",
    "requires-python-changed": "check that every supported Python version satisfies {distribution}'s new Requires-Python",
    "requirement-added": "no action needed unless the new requirement conflicts with the environment",
    "requirement-removed": "no action needed; declare it yourself if the project imports it directly",
    "requirement-changed": "check that the installed environment satisfies {distribution}'s changed requirement ({subject})",
    "return-changed": "review the listed calls to {subject}: the same call returns a different value",
    "exception-changed": "review the error handling around {subject}: it raises differently",
    "warning-changed": "address the new warnings from {subject} (often deprecations)",
    "effects-changed": "review {subject}: its side effects changed",
    "receiver-changed": "review {subject}: the object's state after the call changed",
    "stream-changed": "review the iteration over {subject}: it yields different items",
    "call-missing": "check why {subject} is no longer called in the candidate recording",
    "call-new": "check why {subject} is newly called in the candidate recording",
    "call-order-changed": "check whether the project depends on the order of calls to {distribution}",
    "replay-failed": "re-run the replay of {subject} with --isolate, or check its error",
    "upgrade-blocked": "upgrade or relax the requiring package first ({subject})",
    "declared-constraint-excludes": "change the project's requirement on {distribution} (samanta fix can propose it)",
    "python-incompatible": "keep {distribution} below this version, or move to a Python version it supports",
    "requirement-unsatisfied": "upgrade the required dependency together with {distribution} ({subject})",
    "version-capped": "optional: a requirement excludes {distribution}'s newest release ({subject})",
    "upgrade-risk": "inspect the risk factors: samanta agent risk {distribution}",
    "upgrade-recommended": "review the recommendation and its unresolved items: samanta agent advice {distribution}",
    "no-safe-candidate": "no newer release passes the checks: see samanta agent advice {distribution} for the rejections",
    "estimate-version-jump": "no action needed: an estimate from the version numbers",
    "estimate-unassessed-usage": "make the unresolved references resolvable, or review them by hand",
    "estimate-unverified-behaviour": "record a run that exercises the unobserved APIs of {distribution} (samanta record)",
    "estimate-migration-effort": "no action needed: an estimate of the work the breaking findings imply",
    "estimate-transitive-impact": "check the packages that depend on {distribution} after upgrading",
    "estimate-api-churn": "no action needed: an estimate from past releases",
}


class AgentError(Exception):
    """A structured error for agents: a stable code, a message and a hint."""

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code, self.message, self.hint = code, message, hint

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "error", "error": {"code": self.code, "message": self.message, "hint": self.hint}}


@dataclass(frozen=True)
class BreakTarget:
    distribution: str
    from_version: str | None = None
    to_version: str | None = None

    @classmethod
    def parse(cls, text: str) -> BreakTarget:
        """``DIST``, ``DIST@TO`` or ``DIST@FROM..TO``."""
        name, _, versions = text.partition("@")
        if not name.strip():
            raise AgentError("invalid-argument", f"no distribution in {text!r}", "use DIST, DIST@TO or DIST@FROM..TO")
        start, sep, end = versions.partition("..")
        if not sep:
            start, end = "", versions
        return cls(canonicalize_name(name.strip()), start.strip() or None, end.strip() or None)


# ---------------------------------------------------------------------------
# Fingerprints: is the saved state still describing this project?
# ---------------------------------------------------------------------------

def input_fingerprint(project_dir: Path, exclude: Iterable[str] = (), tape_dir: Path | None = None) -> str:
    """Hash of the analysed inputs' names, sizes and modification times (cheap; no file contents)."""
    from samanta.analyzers.api_surface import _discover

    entries = []
    files = list(_discover(project_dir, [project_dir], list(exclude)))
    files += [project_dir / name for name in DEPENDENCY_FILES]
    files += sorted(project_dir.glob("requirements*.txt"))
    if tape_dir is not None and tape_dir.is_dir():
        files += sorted(tape_dir.glob("*.json"))
    for path in sorted(set(files)):
        try:
            stat = path.stat()
        except OSError:
            continue  # absent optional file: its absence is part of the fingerprint
        entries.append([path.relative_to(project_dir).as_posix() if path.is_relative_to(project_dir) else str(path), stat.st_size, stat.st_mtime_ns])
    return hashlib.sha256(json.dumps(entries).encode("utf-8")).hexdigest()[:16]


def staleness(state: dict[str, Any], project_dir: Path | None = None) -> list[str]:
    """Reasons the state no longer describes the project (empty when it is current)."""
    reasons = []
    root = Path(project_dir or state["project"]["dir"])
    inputs = state.get("inputs", {})
    tape_dir = inputs.get("tape_dir")
    current = input_fingerprint(root, inputs.get("exclude", []), Path(tape_dir) if tape_dir else None)
    if current != inputs.get("fingerprint"):
        reasons.append("project sources, dependency files or tapes changed since the state was built")
    for name, version in sorted(inputs.get("installed", {}).items()):
        try:
            now = metadata.version(name)
        except metadata.PackageNotFoundError:
            now = None
        if now != version:
            reasons.append(f"{name} is now {now or 'not installed'} (state: {version or 'not installed'})")
    from samanta import __version__

    if state.get("samanta_version") != __version__:
        reasons.append(f"built by SAMANTA {state.get('samanta_version')}, this is {__version__}")
    return reasons


# ---------------------------------------------------------------------------
# FLOOR -> findings
# ---------------------------------------------------------------------------

def floor_findings(report: Any) -> list[Finding]:
    """FLOOR statuses as findings: TOO_LOW is confirmed; OVER_TIGHT is information; incomplete analysis is unknown."""
    from samanta.analyzers.dependency_floor import OVER_TIGHT, PARTIALLY_ANALYZABLE, TOO_LOW, UNKNOWN as FLOOR_UNKNOWN

    findings = []
    for name, dep in sorted(report.dependencies.items()):
        inspected = dep.versions_inspected
        source = f"{name} releases {inspected[0]}..{inspected[-1]} ({len(inspected)} inspected)" if inspected else f"{name} releases"
        evidence = [Evidence("release-snapshot", source, dep.summary or dep.status)]
        by_name = {r.name: r for r in dep.requirements}
        if dep.status == TOO_LOW:
            failing = [loc for api in dep.failing_at_declared if api in by_name for loc in by_name[api].locations]
            findings.append(Finding(
                "floor", "floor-too-low", CONFIRMED, HIGH, name, name,
                f"{name} {dep.specifier}: {dep.summary}", evidence, _locations(failing),
                [f"{dep.unresolved} reference(s) could not be resolved"] if dep.unresolved else [],
            ))
        elif dep.status == OVER_TIGHT:
            findings.append(Finding(
                "floor", "floor-over-tight", CONFIRMED if not dep.unresolved else POSSIBLE, INFO, name, name,
                f"{name} {dep.specifier}: {dep.summary}", evidence,
                limitations=[f"{dep.unresolved} reference(s) could not be resolved"] if dep.unresolved else [],
            ))
        elif dep.status in (PARTIALLY_ANALYZABLE, FLOOR_UNKNOWN):
            findings.append(Finding(
                "floor", "floor-unverifiable", UNKNOWN, LOW, name, name,
                f"{name} {dep.specifier}: {dep.summary or 'the lower bound could not be verified'}", evidence,
                limitations=list(dep.notes[:5]) + [f"unresolved: {x}" for x in dep.unresolved_examples[:5]],
            ))
    return findings


def _locations(items: Iterable[str]) -> list[Location]:
    out = set()
    for text in items:
        file, _, line = str(text).rpartition(":")
        if file and line.isdigit():
            out.add(Location(file, int(line)))
    return sorted(out, key=lambda loc: (loc.file, loc.line))


# ---------------------------------------------------------------------------
# Inspect
# ---------------------------------------------------------------------------

def inspect_project(
    project_dir: str | os.PathLike[str] = ".",
    *,
    breaks: Iterable[str | BreakTarget] = (),
    break_all: bool = False,
    floor: bool = False,
    tapes: Iterable[Any] | None = None,
    offline: bool = False,
    index_url: str | None = None,
    find_links: str | os.PathLike[str] | None = None,
    cache_dir: str | os.PathLike[str] | None = None,
    use_cache: bool = True,
    exclude: Iterable[str] = (),
    use_lock: bool = True,
    previous: dict[str, Any] | None = None,
    security: bool = False,
    advisories: Iterable[str | os.PathLike[str]] = (),
    advise: bool | Iterable[str] = False,
    changes: bool = False,
    release_activity: bool = False,
    regression: tuple[Any, Any] | None = None,
    fixes: bool = False,
    risk_policy: Any = None,
    risk_overrides: dict[str, int] | None = None,
    python_version: str | None = None,
) -> dict[str, Any]:
    """Run the engines and return the agent state document (not saved; see :func:`save_state`).

    ``tapes=None`` uses every readable tape in the configured tape directory.
    ``previous`` (an earlier state) lets unchanged BREAK runs be reused.

    Upgrade intelligence (each optional): ``security`` (OSV advisories; with
    ``offline`` only the local store), ``advisories`` (OSV exports to import
    first), ``advise`` (ADVISOR for the direct dependencies, or for the names
    given), ``changes`` (CHANGE-MAP per BREAK target), ``release_activity``
    (ECOSYSTEM release counts and dates; reads release lists), ``regression``
    (a ``(baseline, candidate)`` pair of tapes) and ``fixes`` (an AUTO-FIX
    plan, saved under ``.samanta/fixes/``, never applied). PREDICT runs for
    every BREAK target, ECOSYSTEM's offline part and RISK always run.
    """
    from samanta import __version__
    from samanta.analyzers.api_surface import analyze_surface
    from samanta.analyzers.graph import build_graph
    from samanta.config import ConfigError, load_config
    from samanta.storage.tape import TapeFormatError, list_tapes, load_tape
    from samanta.upgrade.coverage import analyze_coverage

    started = time.perf_counter()
    root = Path(project_dir).resolve()
    try:
        config = load_config(root)
    except ConfigError as exc:
        raise AgentError("invalid-config", str(exc), "fix the [tool.samanta] table") from exc
    exclude = [*config.analysis_exclude, *exclude]
    index_url = index_url or config.index_url
    find_links = find_links or config.find_links
    cache_dir = cache_dir or config.cache_dir
    errors: list[dict[str, str]] = []
    notes: list[str] = []
    timings: dict[str, float] = {}

    tape_list: list[Any] = []
    if tapes is None:
        for path in list_tapes(config.tape_dir):
            try:
                tape_list.append(load_tape(path))
            except (OSError, TapeFormatError) as exc:
                notes.append(f"tape {path.name} was skipped: {exc}")
    else:
        tape_list = list(tapes)
    # Taken before any engine runs: a file edited during the run then shows up as stale afterwards.
    fingerprint = input_fingerprint(root, exclude, config.tape_dir)
    run_fingerprint = fingerprint
    if tapes is not None:  # tapes given directly are part of the input, whatever is in the tape directory
        digest = hashlib.sha256(json.dumps([t.to_dict() for t in tape_list], sort_keys=True, default=str).encode("utf-8"))
        run_fingerprint = hashlib.sha256(f"{fingerprint}:{digest.hexdigest()}".encode()).hexdigest()

    def timed(name: str, func: Any, *args: Any, **kwargs: Any) -> Any:
        begin = time.perf_counter()
        try:
            return func(*args, **kwargs)
        finally:
            timings[name] = round(timings.get(name, 0.0) + time.perf_counter() - begin, 4)

    surface = timed("surface", analyze_surface, root, exclude=exclude, tapes=tape_list)
    graph = timed("graph", build_graph, root, surface=surface, use_lock=use_lock)

    targets = [t if isinstance(t, BreakTarget) else BreakTarget.parse(t) for t in breaks]
    history = _history(offline, index_url, find_links, cache_dir, use_cache,
                       needed=bool(targets or break_all or advise or changes or release_activity or fixes), errors=errors)
    if break_all:
        named = {t.distribution for t in targets}
        targets += [BreakTarget(name) for name in sorted(surface.dependencies)
                    if name not in named and surface.dependencies[name].installed_version and graph.nodes.get(name) is not None and graph.nodes[name].direct]
    break_docs, break_runs, break_findings, break_reports = [], [], [], []
    reusable = {run["key"]: run for run in (previous or {}).get("engines", {}).get("break", []) if "key" in run}
    previous_findings = {f["id"]: f for f in (previous or {}).get("findings", [])}
    previous_evidence = (previous or {}).get("evidence", {})
    for target in targets:
        run_info = {"distribution": target.distribution, "from": target.from_version, "to": target.to_version}
        cached = None
        if target.from_version and target.to_version:
            key = _break_key(target.distribution, target.from_version, target.to_version, run_fingerprint)
            cached = reusable.get(key)
            if cached and not all(fid in previous_findings for fid in cached["finding_ids"]):
                cached = None
        if cached is not None:
            findings = [_restore(previous_findings[fid], previous_evidence) for fid in cached["finding_ids"]]
            break_findings += findings
            break_runs.append({**cached, "reused": True})
            break_docs.append(_break_doc(cached, findings))
            continue
        try:
            report = timed("break", _run_break, root, target, offline=offline, index_url=index_url, find_links=find_links,
                           cache_dir=cache_dir, use_cache=use_cache, exclude=exclude, tapes=tape_list, surface=surface, remap=True,
                           history=history)
        except AgentError as exc:
            errors.append({"engine": "break", "distribution": target.distribution, "code": exc.code, "message": exc.message})
            continue
        run_info = {
            "distribution": report.distribution, "from": report.from_version, "to": report.to_version,
            "source": report.source, "offline": report.offline, "apis_checked": report.apis_checked,
            "unresolved_references": report.unresolved_references,
            "key": _break_key(report.distribution, report.from_version, report.to_version, run_fingerprint),
            "finding_ids": [f.id for f in report.findings], "notes": report.notes, "reused": False,
        }
        break_runs.append(run_info)
        break_findings += report.findings
        break_docs.append(report.to_dict())
        break_reports.append(report)

    floor_list: list[Finding] = []
    floor_info: dict[str, Any] | None = None
    if floor:
        try:
            floor_report = timed("floor", _run_floor, root, offline=offline, index_url=index_url, find_links=find_links,
                                 cache_dir=cache_dir, use_cache=use_cache, exclude=exclude, tapes=tape_list)
        except AgentError as exc:
            errors.append({"engine": "floor", "distribution": "", "code": exc.code, "message": exc.message})
        else:
            floor_list = floor_findings(floor_report)
            floor_info = {
                "dependencies": {n: d.status for n, d in sorted(floor_report.dependencies.items())},
                "not_analysed": floor_report.not_analysed, "notes": floor_report.notes, "source": floor_report.source,
            }

    coverage = timed("coverage", analyze_coverage, root, surface=surface, graph=graph, breaks=break_docs)

    extra = _upgrade_engines(
        root, timed, errors, notes, surface=surface, graph=graph, coverage=coverage, history=history, break_runs=break_runs,
        break_docs=break_docs, break_reports=break_reports, tape_list=tape_list, offline=offline, cache_dir=cache_dir,
        security=security, advisories=list(advisories), advise=advise, changes=changes, release_activity=release_activity,
        regression=regression, fixes=fixes, exclude=exclude, python_version=python_version, risk_policy=risk_policy,
    )
    from samanta.upgrade.risk import PolicyError, assess_risk, assessed_dimensions

    pre_risk = [*graph.findings, *coverage.findings, *break_findings, *floor_list, *extra["findings"]]
    dims = assessed_dimensions(graph=graph, coverage=coverage, break_runs=break_runs, security=extra["reports"].get("security"),
                               regression=extra["reports"].get("regression"))
    try:
        risk = timed("risk", assess_risk, pre_risk, assessed=dims, policy=risk_policy, overrides=risk_overrides,
                     targets={run["distribution"]: {"from": run["from"], "to": run["to"]} for run in break_runs},
                     previous=(previous or {}).get("risk") if (previous or {}).get("risk") else None)
    except PolicyError as exc:
        raise AgentError("invalid-argument", str(exc), "risk policies: default, strict, security-first") from exc
    extra["docs"]["risk"] = risk.to_dict()

    all_findings = sort_findings([*pre_risk, *risk.findings])
    evidence_table: dict[str, dict[str, Any]] = {}
    observed = {(name, a.api): a.observed_calls for name, dep in coverage.dependencies.items() for a in dep.apis}
    versions = {run["distribution"]: {"from": run["from"], "to": run["to"]} for run in break_runs}
    records = []
    seen: set[str] = set()
    for finding in all_findings:
        if finding.id in seen:
            continue  # the same statement from two engines' runs: keep one
        seen.add(finding.id)
        records.append(_record(finding, evidence_table, observed, versions))

    installed = {name: node.installed_version for name, node in sorted(graph.nodes.items())}
    state = {
        "kind": STATE_KIND,
        "schema_version": SCHEMA_VERSION,
        "samanta_version": __version__,
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "project": {"dir": str(root), "name": graph.project_name or surface.project_name},
        "inputs": {
            "fingerprint": fingerprint,
            "exclude": exclude,
            "tape_dir": str(config.tape_dir),
            "tapes": [str(t) for t in coverage.tapes],
            "installed": installed,
            "offline": offline,
        },
        "engines": {
            "surface": {"files": surface.files_analyzed, "file_errors": surface.file_errors,
                        "dependencies": len(surface.dependencies), "undeclared": surface.undeclared},
            "graph": graph.stats(),
            "coverage": coverage.totals(),
            "break": break_runs,
            "floor": floor_info,
            **extra["engines"],
            "risk": risk.project(),
        },
        "timings": timings | {"total": round(time.perf_counter() - started, 4)},
        "errors": errors,
        "dependencies": _dependencies(graph, coverage, records),
        "findings": records,
        "evidence": dict(sorted(evidence_table.items())),
        "graph": _without_findings(graph.to_dict()),
        "coverage": _without_findings(coverage.to_dict()),
        **{key: _strip(doc) for key, doc in extra["docs"].items()},
        "notes": notes + graph.notes + [n for n in coverage.notes if n not in notes],
    }
    if history is not None and history.cache is not None:
        history.cache.close()
    return state


def _strip(doc: Any) -> Any:
    if isinstance(doc, list):
        return [_strip(d) for d in doc]
    return _without_findings(doc) if isinstance(doc, dict) and "findings" in doc else doc


def _history(offline: bool, index_url: str | None, find_links: Any, cache_dir: Any, use_cache: bool, *, needed: bool,
             errors: list[dict[str, str]]) -> Any:
    """One release history (and cache) shared by every engine of this inspection, or None when none needs release data."""
    if not needed:
        return None
    from samanta.analyzers.releases import DEFAULT_INDEX_URL, ApiCache, LocalDirectory, PyPIIndex, ReleaseError, ReleaseHistory

    try:
        source = LocalDirectory(find_links) if find_links else PyPIIndex(index_url or DEFAULT_INDEX_URL)
    except ReleaseError as exc:
        errors.append({"engine": "releases", "distribution": "", "code": "release-data-unavailable", "message": str(exc)})
        return None
    return ReleaseHistory(source, ApiCache(cache_dir) if use_cache else None, offline=offline)


def _upgrade_engines(root: Path, timed: Any, errors: list[dict[str, str]], notes: list[str], *, surface: Any, graph: Any, coverage: Any,
                     history: Any, break_runs: list[dict[str, Any]], break_docs: list[dict[str, Any]], break_reports: list[Any],
                     tape_list: list[Any], offline: bool, cache_dir: Any, security: bool, advisories: list[Any], advise: Any,
                     changes: bool, release_activity: bool, regression: tuple[Any, Any] | None, fixes: bool, exclude: list[str],
                     python_version: str | None, risk_policy: Any = None) -> dict[str, Any]:
    """SECURITY, ECOSYSTEM, CHANGE-MAP, PREDICT, REGRESSION, ADVISOR and AUTO-FIX for one inspection."""
    if changes and not break_runs:
        notes.append("CHANGE-MAP did not run: it maps BREAK targets, and no --break target was given")
    from samanta.upgrade.ecosystem import analyze_ecosystem
    from samanta.upgrade.predict import predict_upgrade

    findings: list[Finding] = []
    engines: dict[str, Any] = {}
    docs: dict[str, Any] = {}
    reports: dict[str, Any] = {}
    store = None
    if security or advisories:
        from samanta.analyzers.advisories import AdvisoryError, AdvisoryStore
        from samanta.upgrade.security import analyze_security

        try:
            store = AdvisoryStore(cache_dir)
        except (OSError, AdvisoryError) as exc:
            errors.append({"engine": "security", "distribution": "", "code": "advisory-store-unavailable", "message": str(exc)})
        else:
            sec = timed("security", analyze_security, root, graph=graph, surface=surface, store=store, offline=offline, import_paths=advisories)
            reports["security"] = sec
            findings += sec.findings
            docs["security"] = sec.to_dict()
            summary = docs["security"]["summary"]
            engines["security"] = {k: summary[k] for k in ("packages_checked", "vulnerabilities", "by_exposure")} | {
                "without_data": len(summary["packages_without_data"])}
            targets = {run["distribution"]: run["to"] for run in break_runs if run.get("to")}
            if targets:  # the upgrade targets' own vulnerabilities (from the store only): what RISK scores for an upgrade
                target_check = timed("security", analyze_security, root, graph=graph, surface=surface, packages=sorted(targets),
                                     versions=targets, store=store, offline=True)
                found = [f for f in target_check.findings if f.code == "vulnerable-dependency"]
                findings += found
                engines["security"]["target_vulnerabilities"] = {name: sorted(f.data["advisory"] for f in found if f.distribution == name)
                                                                 for name in sorted(targets)}
    eco = timed("ecosystem", analyze_ecosystem, root, graph=graph, history=history if release_activity else None,
                targets=[(run["distribution"], run["to"]) for run in break_runs], activity=release_activity, python_version=python_version)
    findings += eco.findings
    docs["ecosystem"] = eco.to_dict()
    engines["ecosystem"] = {"shared": len(eco.shared), "activity": len(eco.activity), "targets": len(eco.targets), "findings": len(eco.findings)}
    notes += eco.notes
    predictions, change_docs = [], []
    for run, doc in zip(break_runs, break_docs, strict=True):
        name = run["distribution"]
        prediction = timed("predict", predict_upgrade, name, breaking=doc, coverage=coverage, graph=graph,
                           apis=list(surface.dependencies[name].apis) if name in surface.dependencies else [])
        findings += prediction.findings
        predictions.append(prediction.to_dict())
        if changes and history is not None:
            from samanta.analyzers.breaking import BreakError
            from samanta.upgrade.change_map import analyze_changes

            try:
                cmap = timed("changes", analyze_changes, root, name, from_version=run["from"], to_version=run["to"], history=history,
                             surface=surface, break_findings=[Finding.from_dict(f) for f in doc["findings"]], exclude=exclude,
                             python_version=python_version)
            except BreakError as exc:
                errors.append({"engine": "changes", "distribution": name, "code": "release-data-unavailable", "message": str(exc)})
            else:
                findings += cmap.findings
                change_docs.append(cmap.to_dict())
    if predictions:
        docs["predict"] = predictions
        engines["predict"] = [{"distribution": p["distribution"], "estimates": len(p["findings"])} for p in predictions]
    if change_docs:
        docs["changes"] = change_docs
        engines["changes"] = [{"distribution": c["distribution"], "from": c["from"], "to": c["to"], **c["summary"]} for c in change_docs]
    if regression is not None:
        from samanta.upgrade.regression import analyze_regression

        reg = timed("regression", analyze_regression, root, regression[0], candidate=regression[1], breaks=break_docs, surface=surface)
        reports["regression"] = reg
        findings += reg.findings
        docs["regression"] = reg.to_dict()
        engines["regression"] = docs["regression"]["summary"]
    if advise and history is not None:
        from samanta.upgrade.advisor import advise as run_advisor

        names = None if advise is True else list(advise)
        try:
            advice = timed("advisor", run_advisor, root, names, graph=graph, surface=surface, coverage=coverage, history=history, store=store,
                           python_version=python_version, regressions=[reports["regression"]] if "regression" in reports else [], exclude=exclude,
                           risk_policy=risk_policy)  # the inspection's policy (a name or a loaded table), as RISK uses
        except ValueError as exc:
            errors.append({"engine": "advisor", "distribution": "", "code": "invalid-argument", "message": str(exc)})
        else:
            findings += advice.findings
            docs["advice"] = advice.to_dict()
            engines["advice"] = {a.distribution: (a.recommended.version if a.recommended else None) for a in advice.advice.values()}
    if fixes:
        from samanta.upgrade.fix import plan_fixes, save_plan

        plan = timed("fix", plan_fixes, root, break_reports=break_reports, history=history, security=reports.get("security"),
                     upgrades={run["distribution"]: run["to"] for run in break_runs if run.get("to")})
        if plan.fixes or plan.manual:
            save_plan(plan)
        doc = plan.to_dict()
        docs["fixes"] = {k: doc[k] for k in ("id", "summary", "manual", "notes")} | {
            "fixes": [{k: f[k] for k in ("id", "kind", "title", "status", "files", "finding_ids")} for f in doc["fixes"]]}
        engines["fixes"] = {"plan": plan.id, **doc["summary"]}
    if store is not None:
        store.close()
    return {"findings": findings, "engines": engines, "docs": docs, "reports": reports}


def _without_findings(document: dict[str, Any]) -> dict[str, Any]:
    """An engine document embedded in the state: its findings are already in state["findings"], so only their ids stay."""
    out = {k: v for k, v in document.items() if k != "findings"}
    out["finding_ids"] = [f["id"] for f in document.get("findings", [])]
    return out


def _break_key(distribution: str, start: str, end: str, fingerprint: str) -> str:
    """Identity of a BREAK run: same releases, same project inputs (sources, dependency files, tapes), same analyser.

    The whole input fingerprint is used rather than the installed usage of the
    distribution: BREAK maps usage against the baseline release, which can
    resolve references the installed environment cannot (a dependency that is
    not installed), so only unchanged inputs guarantee an unchanged result.
    """
    from samanta import __version__
    from samanta.analyzers.releases import SNAPSHOT_FORMAT

    return hashlib.sha256(json.dumps([distribution, start, end, fingerprint, __version__, SNAPSHOT_FORMAT]).encode("utf-8")).hexdigest()[:16]


def _break_doc(run: dict[str, Any], findings: list[Finding]) -> dict[str, Any]:
    return {"kind": "break", "distribution": run["distribution"], "from": {"version": run["from"]}, "to": {"version": run["to"]},
            "summary": {"apis_checked": run.get("apis_checked", 0)},
            "unassessed": {"unresolved_references": run.get("unresolved_references", 0)},
            "findings": [f.to_dict() for f in findings]}


def _run_break(root: Path, target: BreakTarget, **kwargs: Any) -> Any:
    from samanta.analyzers.breaking import BreakError, analyze_break
    from samanta.analyzers.releases import DEFAULT_INDEX_URL, ReleaseError

    kwargs["index_url"] = kwargs.get("index_url") or DEFAULT_INDEX_URL
    try:
        return analyze_break(root, target.distribution, from_version=target.from_version, to_version=target.to_version, **kwargs)
    except (BreakError, ReleaseError) as exc:
        raise AgentError("release-data-unavailable", f"BREAK {target.distribution}: {exc}",
                         "run without --offline once to cache the releases, or pass --find-links DIR") from exc


def _run_floor(root: Path, **kwargs: Any) -> Any:
    from samanta.analyzers.dependency_floor import analyze_floor
    from samanta.analyzers.releases import DEFAULT_INDEX_URL, ReleaseError

    kwargs["index_url"] = kwargs.get("index_url") or DEFAULT_INDEX_URL
    try:
        return analyze_floor(root, **kwargs)
    except ReleaseError as exc:
        raise AgentError("release-data-unavailable", f"FLOOR: {exc}", "run without --offline once to cache the releases") from exc


def _evidence_id(item: dict[str, Any]) -> str:
    return "e" + hashlib.sha256(json.dumps(item, sort_keys=True).encode("utf-8")).hexdigest()[:11]


def _record(finding: Finding, table: dict[str, dict[str, Any]], observed: dict[tuple[str, str], int],
            versions: dict[str, dict[str, Any]]) -> dict[str, Any]:
    refs = []
    for item in finding.evidence:
        data = item.to_dict()
        eid = _evidence_id(data)
        table.setdefault(eid, data)
        refs.append(eid)
    to = versions.get(finding.distribution, {}).get("to") or "the new release"
    record: dict[str, Any] = {
        "id": finding.id,
        "engine": finding.engine,
        "code": finding.code,
        "certainty": finding.certainty,
        "severity": finding.severity,
        "distribution": finding.distribution,
        "subject": finding.subject,
        "message": finding.message,
        "locations": [str(loc) for loc in finding.locations],
        "evidence": refs,
        "next": NEXT_ACTIONS.get(finding.code, "review the finding").format(subject=finding.subject, distribution=finding.distribution, to=to),
    }
    if finding.engine == "break" and finding.distribution in versions:
        record["versions"] = versions[finding.distribution]
        key = (finding.distribution, finding.subject)
        record["observed_calls"] = observed.get(key)  # None: the API is not in the coverage map
    if finding.certainty == CONFIRMED:
        if finding.limitations:
            record["limitations"] = list(finding.limitations)
    elif finding.limitations:
        record["open_questions"] = list(finding.limitations)
    if finding.data:
        record["data"] = finding.data
    return record


def _restore(record: dict[str, Any], evidence: dict[str, Any]) -> Finding:
    """A :class:`Finding` back from a state record (for reused BREAK runs)."""
    return Finding(
        record["engine"], record["code"], record["certainty"], record["severity"], record["distribution"], record["subject"],
        record["message"], [Evidence.from_dict(evidence[e]) for e in record["evidence"] if e in evidence] or [Evidence("heuristic", "previous state", "evidence not retained")],
        _locations(record.get("locations", [])), list(record.get("limitations", record.get("open_questions", []))),
        dict(record.get("data", {})),
    )


def _dependencies(graph: Any, coverage: Any, records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    names = sorted(set(graph.nodes) | set(coverage.dependencies))
    out: dict[str, dict[str, Any]] = {}
    for name in names:
        node = graph.nodes.get(name)
        dep = coverage.dependencies.get(name)
        mine = [r for r in records if r["distribution"] == name]
        entry: dict[str, Any] = {
            "installed": node.installed_version if node else (dep.installed_version if dep else None),
            "relation": "direct" if node and node.direct else "transitive" if node else "undeclared",
            "findings": len(mine),
        }
        if node and node.groups:
            entry["groups"] = node.groups
        if node and node.locked_versions:
            entry["locked"] = node.locked_versions
        if dep is not None:
            m = dep.metrics()
            entry["apis"] = {k: m[k] for k in ("identified_apis", "both", "static_only", "dynamic_only", "unresolved_references")}
        if mine:
            entry["worst"] = min(mine, key=lambda r: (["high", "medium", "low", "info"].index(r["severity"]),
                                                     ["confirmed", "possible", "unknown", "estimate"].index(r["certainty"])))["id"]
        out[name] = entry
    return out


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def state_path(project_dir: str | os.PathLike[str] = ".", name: str = STATE_FILE) -> Path:
    return Path(project_dir).resolve() / STATE_DIR / name


def save_state(state: dict[str, Any], project_dir: str | os.PathLike[str] | None = None) -> Path:
    """Write the state atomically; the state it replaces becomes ``previous.json``."""
    root = Path(project_dir or state["project"]["dir"])
    target = state_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(state, separators=(",", ":"), ensure_ascii=True), encoding="utf-8")
    if target.exists():
        os.replace(target, state_path(root, PREVIOUS_FILE))
    os.replace(temp, target)
    return target


def load_state(project_dir: str | os.PathLike[str] = ".", name: str = STATE_FILE, path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Read a saved state; :class:`AgentError` ``no-state`` when there is none, ``invalid-state`` when unreadable."""
    file = Path(path) if path else state_path(project_dir, name)
    if not file.is_file():
        raise AgentError("no-state", f"no agent state at {file}", "run: samanta agent inspect")
    try:
        if file.stat().st_size > MAX_STATE_BYTES:
            raise AgentError("invalid-state", f"{file} is larger than {MAX_STATE_BYTES} bytes", "run: samanta agent inspect")
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise AgentError("invalid-state", f"{file} could not be read: {exc}", "run: samanta agent inspect") from exc
    if not isinstance(data, dict) or data.get("kind") != STATE_KIND:
        raise AgentError("invalid-state", f"{file} is not an agent state", "run: samanta agent inspect")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise AgentError("invalid-state", f"{file} has schema version {data.get('schema_version')}, expected {SCHEMA_VERSION}",
                         "run: samanta agent inspect")
    for key, kind in (("findings", list), ("evidence", dict), ("dependencies", dict), ("project", dict), ("inputs", dict)):
        if not isinstance(data.get(key), kind):
            raise AgentError("invalid-state", f"{file}: {key!r} is missing or has the wrong type", "run: samanta agent inspect")
    return data
