"""Rendering of recordings, replays, comparisons and dependency reports: text, JSON-ready dicts and JUnit XML.

Conventions shared by every command (see docs/cli.md): text goes to stdout;
``--format json`` prints one JSON document on stdout instead; JSON documents
carry ``"samanta_version"`` and a ``"kind"``; JUnit XML has one ``<testsuite>``
per pytest test (call context) and one ``<testcase>`` per call.
"""

from __future__ import annotations

import collections
import re
import xml.etree.ElementTree as ET
from typing import Any

from samanta.analyzers.dependency import DependencyReport
from samanta.core.comparator import TapeComparison
from samanta.core import effects
from samanta.core.replay import BLOCKED, CHANGED, CRASHED, ERROR, MATCH, NONDETERMINISTIC, SKIPPED, TIMEOUT, ReplayReport
from samanta.storage.metadata import version_summary
from samanta.storage.tape import Tape

MAX_DIFFS_PER_CALL = 5


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    widths = [len(h) for h in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    lines = [fmt.format(*headers), fmt.format(*("-" * w for w in widths))]
    lines += [fmt.format(*row) for row in rows]
    return [line.rstrip() for line in lines]


def recording_report(tape: Tape, verbose: bool = False) -> str:
    meta = tape.metadata
    lines = [f"SAMANTA tape: {tape.path or '<unsaved>'}"]
    if meta.get("command"):
        lines.append(f"Command:      {' '.join(meta['command'])}")
    env = meta.get("environment", {})
    lines.append(f"Recorded:     {meta.get('created_at')} (Python {env.get('python_version')}, SAMANTA {env.get('samanta_version')})")
    lines.append("Packages:")
    for name, info in meta.get("packages", {}).items():
        note = f"  ({info['note']})" if info.get("note") else ""
        lines.append(f"  {name}: {version_summary(info)}{note}")

    calls = tape.calls
    raised = sum(1 for c in calls if c["outcome"].get("status") == "raised")
    incomplete = sum(1 for c in calls if c["outcome"].get("status") not in ("returned", "raised"))
    warned = sum(1 for c in calls if c.get("warnings"))
    replayable = sum(1 for c in calls if (c.get("replay") or {}).get("replayable"))
    lines += [
        "",
        f"Calls recorded: {len(calls)}  (raised: {raised}, with warnings: {warned}, "
        f"incomplete/unrecorded: {incomplete}, replayable: {replayable})",
    ]
    if meta.get("dropped_calls"):
        lines.append(f"  {meta['dropped_calls']} further calls were NOT recorded: the max_calls limit ({meta.get('max_calls')}) was reached")
    if meta.get("capture_effects") is False:
        lines.append("  Side effects were not captured (capture_effects = false): replay cannot tell which calls are safe")
    kinds = call_kinds(calls)
    extras = [f"{count} {label}" for label, count in kinds.items() if count]
    if extras:
        lines.append(f"  Includes: {', '.join(extras)}")
    contexts = sorted({c.get("context") for c in calls if isinstance(c.get("context"), str)})
    if contexts:
        lines.append(f"  Recorded in {len(contexts)} pytest test(s); 'samanta report --list-contexts' lists them, '--context ID' filters")

    if calls:
        per_target: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for call in calls:
            per_target[call["target"]].append(call)
        rows = []
        for target in sorted(per_target):
            group = per_target[target]
            rows.append([
                target,
                group[0]["kind"],
                str(len(group)),
                str(sum(1 for c in group if c["outcome"].get("status") == "raised")),
                str(sum(len(c.get("warnings") or []) for c in group)),
                str(sum(1 for c in group if (c.get("replay") or {}).get("replayable"))),
            ])
        lines.append("")
        lines += _table(["target", "kind", "calls", "raised", "warnings", "replayable"], rows)

        effect_counts: collections.Counter[str] = collections.Counter()
        unknown_effects = 0
        for call in calls:
            recorded = call.get("effects")
            if recorded is None:
                unknown_effects += 1
                continue
            effect_counts.update(category for category in recorded)
        if effect_counts or unknown_effects:
            lines += ["", "Side effects (calls performing each):"]
            for category in effects.CATEGORIES:
                if effect_counts[category]:
                    lines.append(f"  {category}: {effect_counts[category]}")
            if unknown_effects:
                lines.append(f"  not captured (async calls, or capture disabled): {unknown_effects}")

        reasons = collections.Counter(
            (c.get("replay") or {}).get("reason") for c in calls if not (c.get("replay") or {}).get("replayable")
        )
        if reasons:
            lines += ["", "Not replayable:"]
            for reason, count in reasons.most_common():
                lines.append(f"  {count:>4} x {reason}")

    inst = tape.instrumentation
    lines += ["", f"Instrumentation: {inst.get('wrapped_count', 0)} callables wrapped in {len(inst.get('modules', []))} modules"]
    skipped = inst.get("skipped", [])
    if skipped:
        lines.append(f"  {len(skipped)} items could not be instrumented" + ("" if verbose else " (use --verbose to list)"))
        if verbose:
            for item in skipped:
                lines.append(f"    {item['target']}: {item['reason']}")
    if tape.errors:
        lines += ["", f"RECORDING ERRORS ({len(tape.errors)}): some interactions may be missing"]
        for error in tape.errors:
            lines.append(f"  [{error.get('phase')}] {error.get('target', '')} {error.get('error')}")
    return "\n".join(lines)


def call_kinds(calls: list[dict[str, Any]]) -> dict[str, int]:
    """Counts of call features worth knowing about (async, generators, threads, native code)."""
    streams = [c.get("stream") for c in calls if isinstance(c.get("stream"), dict)]
    return {
        "async calls": sum(1 for c in calls if c.get("async")),
        "generator calls": sum(1 for st in streams if st.get("kind") == "generator"),
        "async-generator calls": sum(1 for st in streams if st.get("kind") == "async-generator"),
        "generators driven with send()/throw() (not replayable)": sum(1 for st in streams if st.get("interactions")),
        "calls that started threads": sum(1 for c in calls if c.get("threads_started")),
        "calls using native code via ctypes": sum(1 for c in calls if "native" in (c.get("effects") or {})),
    }


def recording_summary(tape: Tape) -> dict[str, Any]:
    """Machine-readable counterpart of :func:`recording_report` (``samanta report --format json``)."""
    from samanta import __version__

    calls = tape.calls
    per_target: dict[str, dict[str, Any]] = {}
    for call in calls:
        entry = per_target.setdefault(call["target"], {"kind": call["kind"], "calls": 0, "raised": 0, "warnings": 0, "replayable": 0})
        entry["calls"] += 1
        entry["raised"] += call["outcome"].get("status") == "raised"
        entry["warnings"] += len(call.get("warnings") or [])
        entry["replayable"] += bool((call.get("replay") or {}).get("replayable"))
    reasons = collections.Counter(
        (c.get("replay") or {}).get("reason") or "not replayable" for c in calls if not (c.get("replay") or {}).get("replayable")
    )
    effect_counts = collections.Counter(category for c in calls for category in (c.get("effects") or {}))
    return {
        "kind": "recording",
        "samanta_version": __version__,
        "tape": str(tape.path) if tape.path else None,
        "metadata": tape.metadata,
        "calls": len(calls),
        "replayable": sum(1 for c in calls if (c.get("replay") or {}).get("replayable")),
        "features": call_kinds(calls),
        "side_effects": dict(effect_counts),
        "targets": per_target,
        "not_replayable": [{"reason": reason, "count": count} for reason, count in reasons.most_common()],
        "contexts": contexts_summary(tape),
        "instrumentation": tape.instrumentation,
        "errors": tape.errors,
        "warnings": recording_warnings(tape),
    }


def contexts_summary(tape: Tape) -> list[dict[str, Any]]:
    """Calls per recorded pytest test (``context``), in recording order."""
    counts: dict[str, int] = {}
    for call in tape.calls:
        context = call.get("context")
        if isinstance(context, str):
            counts[context] = counts.get(context, 0) + 1
    return [{"context": context, "calls": count} for context, count in counts.items()]


def recording_warnings(tape: Tape) -> list[str]:
    """Problems with a fresh recording that the user should know about at once."""
    found = []
    instrumented = tape.instrumentation.get("modules", [])
    for name, info in tape.metadata.get("packages", {}).items():
        if info.get("note"):
            found.append(f"{name}: {info['note']} - is it installed in this environment?")
        elif not any(module == name or module.startswith(name + ".") for module in instrumented):
            found.append(f"{name} was never imported while recording, so none of its calls could be seen")
    if not tape.calls:
        found.append(
            "no calls were recorded. Calls are recorded only when made directly from files under "
            f"project_roots ({', '.join(tape.metadata.get('project_roots', [])) or '-'}) to the configured packages"
        )
    if tape.metadata.get("dropped_calls"):
        found.append(f"{tape.metadata['dropped_calls']} calls were not recorded because max_calls ({tape.metadata.get('max_calls')}) was reached")
    attribution = tape.metadata.get("warning_attribution")
    if isinstance(attribution, str) and attribution != "ok":
        found.append(f"warning attribution: {attribution}")
    return found


def replay_report(report: ReplayReport, verbose: bool = False) -> str:
    lines = [f"Replaying {report.tape}" + (" (isolated worker process)" if report.isolated else "")]
    lines.append(f"Side effects allowed: {', '.join(report.allowed_effects) or 'none'}; others are skipped or blocked")
    if report.package_changes:
        lines.append("Package versions changed since recording:")
        for change in report.package_changes:
            lines.append(f"  {change['package']}: {change['baseline']} -> {change['candidate']}")
    else:
        lines.append("Package versions: unchanged since recording")
    lines.append("")
    for result in report.results:
        if result.status in (MATCH, SKIPPED) and not verbose:
            continue
        label = result.status.upper()
        reason = f" ({result.reason})" if result.reason else ""
        where = f" [{result.context}]" if result.context and verbose else ""
        lines.append(f"[{label}] #{result.call_id} {result.target}{where}{reason}")
        for difference in result.differences[:MAX_DIFFS_PER_CALL]:
            lines.append(f"    {difference.describe()}")
        if len(result.differences) > MAX_DIFFS_PER_CALL:
            lines.append(f"    ... {len(result.differences) - MAX_DIFFS_PER_CALL} more differences")
        for note in result.notes:
            lines.append(f"    note: {note}")
    if not verbose and report.count(SKIPPED):
        reasons = collections.Counter(_reason_group(r.reason) for r in report.results if r.status == SKIPPED)
        lines += ["", "Skipped (not replayed):"]
        for reason, count in reasons.most_common():
            lines.append(f"  {count:>4} x {reason}")
    for note in report.notes:
        lines += ["", f"Note: {note}"]
    extra = [
        f"{report.count(status)} {status}" for status in (BLOCKED, ERROR, TIMEOUT, CRASHED) if report.count(status)
    ]
    lines += [
        "",
        f"Summary: {report.count(MATCH)} matched, {report.count(CHANGED)} changed, "
        f"{report.count(NONDETERMINISTIC)} nondeterministic, "
        + "".join(f"{item}, " for item in extra)
        + f"{report.count(SKIPPED)} skipped"
        + ("" if verbose or not report.count(SKIPPED) else " (use --verbose to list them)"),
    ]
    return "\n".join(lines)


def _reason_group(reason: str | None) -> str:
    """Skip reasons without call-specific details, so they can be counted."""
    if not reason:
        return "not replayable"
    for prefix in ("side effects not allowed during replay", "cannot rebuild inputs", "refused", "instance method"):
        if reason.startswith(prefix):
            category = reason.split(":")[1].strip().split(" ")[0] if prefix.startswith("side") else ""
            return f"{prefix} ({category})" if category else prefix
    return reason


def comparison_report(comparison: TapeComparison) -> str:
    lines = [f"Baseline:  {comparison.baseline}", f"Candidate: {comparison.candidate}"]
    if comparison.package_changes:
        lines.append("Package versions:")
        for change in comparison.package_changes:
            lines.append(f"  {change['package']}: {change['baseline']} -> {change['candidate']}")
    lines.append("")
    for changed in comparison.changed:
        lines.append(f"[CHANGED] {changed.target} (baseline #{changed.baseline_id}, candidate #{changed.candidate_id})")
        for difference in changed.differences[:MAX_DIFFS_PER_CALL]:
            lines.append(f"    {difference.describe()}")
        if len(changed.differences) > MAX_DIFFS_PER_CALL:
            lines.append(f"    ... {len(changed.differences) - MAX_DIFFS_PER_CALL} more differences")
    for call in comparison.only_in_baseline:
        lines.append(f"[ONLY IN BASELINE] #{call['id']} {call['target']}")
    for call in comparison.only_in_candidate:
        lines.append(f"[ONLY IN CANDIDATE] #{call['id']} {call['target']}")
    lines += [
        "",
        f"Summary: {comparison.matched} matched, {len(comparison.changed)} changed, "
        f"{len(comparison.only_in_baseline)} only in baseline, {len(comparison.only_in_candidate)} only in candidate",
    ]
    return "\n".join(lines)


def dependency_report(report: DependencyReport) -> str:
    title = report.project_name or report.project_dir.name
    lines = [f"Dependencies of {title} ({report.project_dir})"]
    if not report.sources:
        lines.append("No pyproject.toml or requirements*.txt found.")
        return "\n".join(lines)
    lines.append(f"Sources: {', '.join(report.sources)}")
    lines.append("")
    if report.dependencies:
        rows = [
            [
                dep.name,
                dep.group,
                dep.specifier or "*",
                dep.installed_version or "-",
                dep.status,
                ", ".join(dep.import_names) or "-",
            ]
            for dep in report.dependencies
        ]
        lines += _table(["distribution", "group", "requires", "installed", "status", "import names"], rows)
        notes = [dep for dep in report.dependencies if dep.note]
        for dep in notes:
            lines.append(f"  note: {dep.name}: {dep.note}")
    else:
        lines.append("No dependencies declared.")
    if report.unparsed:
        lines += ["", "Not interpreted:"]
        for item in report.unparsed:
            lines.append(f"  {item.source}: {item.text!r} - {item.reason}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# JUnit XML
# ---------------------------------------------------------------------------

# Characters XML 1.0 cannot contain, even escaped.
_XML_INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _xml_text(value: Any) -> str:
    return _XML_INVALID.sub("?", str(value))


def _junit_document(name: str, suites: dict[str, list[ET.Element]]) -> str:
    root = ET.Element("testsuites", name=name)
    totals = collections.Counter()
    for suite_name, cases in suites.items():
        counts = collections.Counter()
        for case in cases:
            counts["tests"] += 1
            for child in case:
                counts[{"failure": "failures", "error": "errors", "skipped": "skipped"}.get(child.tag, "other")] += 1
        suite = ET.SubElement(
            root, "testsuite", name=_xml_text(suite_name),
            tests=str(counts["tests"]), failures=str(counts["failures"]), errors=str(counts["errors"]), skipped=str(counts["skipped"]),
        )
        suite.extend(cases)
        totals.update(counts)
    for key in ("tests", "failures", "errors", "skipped"):
        root.set(key, str(totals[key]))
    ET.indent(root)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def replay_junit(report: ReplayReport) -> str:
    """JUnit XML for ``samanta replay --junit``: one suite per pytest test (or per tape), one case per call.

    changed -> failure; error, timeout, crashed -> error; skipped, blocked and
    nondeterministic -> skipped (with the reason); match -> passed.
    """
    suites: dict[str, list[ET.Element]] = {}
    for result in report.results:
        suite_name = result.context or f"samanta replay {report.tape}"
        module = str(result.target).partition(":")[0]
        case = ET.Element("testcase", classname=_xml_text(module), name=_xml_text(f"#{result.call_id} {result.target}"), time="0")
        details = "\n".join([d.describe() for d in result.differences] + [f"note: {n}" for n in result.notes])
        message = _xml_text(result.reason or result.status)
        if result.status == CHANGED:
            failure = ET.SubElement(case, "failure", message=_xml_text(result.differences[0].describe() if result.differences else message), type="changed")
            failure.text = _xml_text(details)
        elif result.status in (ERROR, TIMEOUT, CRASHED):
            error = ET.SubElement(case, "error", message=message, type=result.status)
            error.text = _xml_text(details)
        elif result.status in (SKIPPED, BLOCKED, NONDETERMINISTIC):
            ET.SubElement(case, "skipped", message=_xml_text(f"{result.status}: {message}"))
        suites.setdefault(suite_name, []).append(case)
    return _junit_document(f"samanta replay {report.tape}", suites)


def comparison_junit(comparison: TapeComparison) -> str:
    """JUnit XML for ``samanta compare --junit``: changed and unmatched calls fail; matched calls are counted in one case."""
    cases: list[ET.Element] = []
    for changed in comparison.changed:
        case = ET.Element("testcase", classname=_xml_text(changed.target.partition(":")[0]), name=_xml_text(f"#{changed.baseline_id} {changed.target}"), time="0")
        failure = ET.SubElement(case, "failure", message=_xml_text(changed.differences[0].describe() if changed.differences else "changed"), type="changed")
        failure.text = _xml_text("\n".join(d.describe() for d in changed.differences))
        cases.append(case)
    for label, calls in (("only in baseline", comparison.only_in_baseline), ("only in candidate", comparison.only_in_candidate)):
        for call in calls:
            case = ET.Element("testcase", classname=_xml_text(str(call["target"]).partition(":")[0]), name=_xml_text(f"#{call['id']} {call['target']}"), time="0")
            ET.SubElement(case, "failure", message=_xml_text(f"call {label}"), type=label.replace(" ", "-"))
            cases.append(case)
    cases.append(ET.Element("testcase", classname="samanta", name=f"{comparison.matched} calls matched", time="0"))
    return _junit_document(f"samanta compare {comparison.baseline} {comparison.candidate}", {"samanta compare": cases})


# ---------------------------------------------------------------------------
# SURFACE
# ---------------------------------------------------------------------------

def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def surface_report(report: Any, verbose: bool = False) -> str:
    """Text rendering of a :class:`~samanta.analyzers.api_surface.SurfaceReport`."""
    data = report.to_dict()
    title = data["project_name"] or report.project_dir.name
    lines = [f"SAMANTA surface: {title} ({report.project_dir})"]
    errors = f" ({len(data['file_errors'])} could not be parsed)" if data["file_errors"] else ""
    lines.append(f"Files analysed: {data['files_analyzed']}{errors}")
    lines.append(f"Coverage: {_percent(data['coverage'])} of references to dependencies were resolved to a named API")
    if data["tapes"]:
        lines.append(f"Recorded calls merged from: {', '.join(data['tapes'])}")
    for dep in data["dependencies"]:
        declared = ", ".join(f"{d['specifier'] or 'any version'} ({d['group']})" for d in dep["declared"]) or "NOT DECLARED"
        lines += ["", f"{dep['distribution']} {dep['installed_version'] or '(not installed)'}  declared: {declared}"]
        if dep["mapping"] != "installed metadata":
            lines.append(f"  import names: {', '.join(dep['import_names'])} ({dep['mapping']})")
        status = dep["index_status"]
        checked = f"{status['found']} found, {status['missing']} missing, {status['unknown']} unknown in the installed version"
        if status["not-checked"]:
            checked = f"{status['not-checked']} not checked"
        lines.append(f"  APIs: {dep['api_count']} ({checked}); coverage {_percent(dep['coverage'])}")
        if dep["index_note"]:
            lines.append(f"  note: {dep['index_note']}")
        rows = []
        for api in dep["apis"]:
            refs = f"{api['static_references']} refs" if api["static_references"] else "-"
            observed = f"{api['observed_calls']} recorded" if api["observed_calls"] else ""
            where = api["locations"][0] if api["locations"] else ""
            marker = "" if api["status"] in ("found", "not-checked") else f"[{api['status'].upper()}] "
            rows.append([f"    {marker}{api['name']}", api["kind"], refs, observed, where])
        if rows:
            lines += _table(["    API", "kind", "static", "observed", "first use"], rows)
        for api in dep["apis"]:
            if api["status"] in ("missing", "unknown") and api["reason"]:
                lines.append(f"    {api['name']}: {api['status']} - {api['reason']}")
            for problem in api["signature_problems"]:
                lines.append(f"    {api['name']}: call may not fit the installed signature: {problem}")
            if verbose and len(api["locations"]) > 1:
                lines.append(f"    {api['name']} used at: {', '.join(api['locations'])}")
        unresolved = dep["unresolved"]
        if unresolved:
            shown = unresolved if verbose else unresolved[:5]
            lines.append(f"  Unresolved references: {len(unresolved)}" + ("" if verbose or len(unresolved) <= 5 else " (first 5; --verbose lists all)"))
            for item in shown:
                lines.append(f"    {item['file']}:{item['line']}  {item['expression']}  - {item['reason']}")
    if data["potentially_unused_declared"]:
        lines += ["", "Declared but no import found (potentially unused):"]
        for item in data["potentially_unused_declared"]:
            lines.append(f"  {item['distribution']}: {item['reason']}")
    if data["undeclared_imports"]:
        lines += ["", f"Imported but not declared as dependencies: {', '.join(data['undeclared_imports'])}"]
    if data["file_errors"]:
        lines += ["", "Files not analysed:"]
        lines += [f"  {e['file']}: {e['error']}" for e in data["file_errors"]]
    for note in data["notes"]:
        lines += [f"Note: {note}"]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# FLOOR
# ---------------------------------------------------------------------------

def _observation_runs(observations: dict[str, dict[str, Any]]) -> list[tuple[str, str, str | None]]:
    """Consecutive inspected versions with the same state, as ("1.0 - 1.4", state, first detail)."""
    runs: list[tuple[list[str], str, str | None]] = []
    for version, observation in observations.items():
        if runs and runs[-1][1] == observation["state"]:
            runs[-1][0].append(version)
        else:
            runs.append(([version], observation["state"], observation["detail"]))
    return [(versions[0] if len(versions) == 1 else f"{versions[0]} - {versions[-1]} ({len(versions)} inspected)", state, detail)
            for versions, state, detail in runs]


def floor_report(report: Any, explain: set[str] | None = None, verbose: bool = False) -> str:
    """Text rendering of a :class:`~samanta.analyzers.dependency_floor.FloorReport`."""
    explain = explain or set()
    data = report.to_dict()
    title = data["project_name"] or report.project_dir.name
    lines = [f"SAMANTA floor: {title} ({report.project_dir})"]
    source = data["release_source"] + (" (offline: cached data only)" if data["offline"] else "")
    lines.append(f"Releases from: {source}")
    if data["downloads"]:
        lines.append(f"Release files read: {len(data['downloads'])}")
    rows = []
    for dep in data["dependencies"]:
        rows.append([
            dep["distribution"], dep["declared"]["specifier"] or "(any)", dep["declared_floor"] or "-",
            (dep["inferred_floor"] or "-") + ("" if dep["inferred_floor_exact"] or not dep["inferred_floor"] else "?"),
            dep["status"], _percent(dep["coverage"]),
        ])
    if rows:
        lines.append("")
        lines += _table(["dependency", "declared", "declared floor", "inferred floor", "status", "coverage"], rows)
    for dep in data["dependencies"]:
        name = dep["distribution"]
        lines += ["", f"{name}: {dep['status']} - {dep['summary']}"]
        if dep["declared_floor_note"]:
            lines.append(f"  {dep['declared_floor_note']}")
        if dep["inferred_floor"] and not dep["inferred_floor_exact"]:
            lines.append("  (?) the inferred floor is an upper estimate: the release below it could not be ruled out with certainty")
        detailed = name in explain or verbose
        failing = set(dep["failing_at_declared_floor"])
        for api in dep["apis"]:
            if not (detailed or api["name"] in failing or api["name"] in dep["binding_apis"]):
                continue
            where = f" (used at {', '.join(api['locations'][:3])})" if api["locations"] else ""
            lines.append(f"  {api['name']}{where}")
            if not api["analyzable"]:
                lines.append(f"    not analysable: {api.get('reason')}")
                continue
            if api.get("introduced"):
                lines.append(f"    introduced in {api['introduced']}: {api['introduced_evidence']}")
            elif api["name"] in failing and dep["declared_floor"] in api["observations"]:
                observation = api["observations"][dep["declared_floor"]]
                lines.append(f"    in the declared floor {dep['declared_floor']}: {observation['state']} ({observation['detail']})")
            if api["keywords_used"]:
                lines.append(f"    keywords used: {', '.join(api['keywords_used'])}")
            if name in explain:
                for versions, state, detail in _observation_runs(api["observations"]):
                    lines.append(f"    {versions}: {state}" + (f" ({detail})" if detail else ""))
        for removal in dep["removals"]:
            lines.append(f"  removed: {removal['api']} is {removal['state']} from {removal['removed_in']} on ({removal['detail']})")
        if dep["unresolved_references"]:
            lines.append(f"  {dep['unresolved_references']} unresolved reference(s), e.g. {'; '.join(dep['unresolved_examples'][:3])}")
        if detailed or name in explain:
            lines.append(f"  versions inspected: {', '.join(dep['versions_inspected']) or 'none'}")
            for version, reason in dep["unusable_versions"].items():
                lines.append(f"  could not read {version}: {reason}")
            for note in dep["notes"]:
                lines.append(f"  note: {note}")
        elif dep["notes"]:
            lines.append(f"  {len(dep['notes'])} note(s); --explain {name} shows them")
    if data["not_analysed"]:
        lines += ["", "Not checked:"]
        lines += [f"  {item['distribution']}: {item['reason']}" for item in data["not_analysed"]]
    for note in data["notes"]:
        lines.append(f"Note: {note}")
    counts = data["counts"]
    lines += ["", "Summary: " + ", ".join(f"{count} {status}" for status, count in counts.items() if count) if any(counts.values()) else "Summary: nothing checked"]
    return "\n".join(lines)
