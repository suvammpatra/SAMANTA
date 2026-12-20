"""Plain-text rendering of recordings, replays, comparisons and dependency reports."""

from __future__ import annotations

import collections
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
        lines.append(f"[{label}] #{result.call_id} {result.target}{reason}")
        for difference in result.differences[:MAX_DIFFS_PER_CALL]:
            lines.append(f"    {difference.describe()}")
        if len(result.differences) > MAX_DIFFS_PER_CALL:
            lines.append(f"    ... {len(result.differences) - MAX_DIFFS_PER_CALL} more differences")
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
    for prefix in ("side effects not allowed during replay", "cannot rebuild inputs", "refused"):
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
