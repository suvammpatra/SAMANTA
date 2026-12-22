"""Text report for ``samanta break``."""

from __future__ import annotations

from samanta.analyzers.api_diff import change_counts
from samanta.analyzers.breaking import BreakReport
from samanta.evidence import CERTAINTIES

MAX_LOCATIONS = 5
MAX_LIBRARY_CHANGES = 200


def break_report(report: BreakReport, verbose: bool = False) -> str:
    name = report.project_name or report.project_dir.name
    lines = [
        f"SAMANTA break: {name} ({report.project_dir})",
        f"{report.distribution} {report.from_version} -> {report.to_version}  ({report.from_file} -> {report.to_file})",
        f"Releases from: {report.source}" + (" (offline)" if report.offline else ""),
    ]
    if report.downloads:
        lines.append(f"Release files read: {len(report.downloads)}")
    lines.append(
        f"APIs used: {report.apis_checked} checked, {report.apis_unchanged} unaffected"
        + (f"; {report.unresolved_references} unresolved reference(s) not checked" if report.unresolved_references else "")
    )
    lines.append("")
    if not report.findings:
        lines.append(f"No changes affect the project's usage of {report.distribution}.")
    for certainty in CERTAINTIES:
        group = [f for f in report.findings if f.certainty == certainty]
        if not group:
            continue
        lines.append(f"{certainty.upper()} ({len(group)})")
        for finding in group:
            lines.append(f"  {finding.severity:<6}  {finding.code:<18}  {finding.message}")
            locations = [str(loc) for loc in finding.locations]
            if locations:
                shown = ", ".join(locations[:MAX_LOCATIONS]) + (f", +{len(locations) - MAX_LOCATIONS} more" if len(locations) > MAX_LOCATIONS else "")
                lines.append(f"          at {shown}")
            if verbose:
                for item in finding.evidence:
                    lines.append(f"          [{item.kind}] {item.source}: {item.detail}")
                for limit in finding.limitations:
                    lines.append(f"          limitation: {limit}")
        lines.append("")
    if report.not_in_either or report.unresolved_references:
        lines.append("Not assessed:")
        if report.not_in_either:
            lines.append(f"  used names found in neither release: {', '.join(report.not_in_either)}")
        if report.unresolved_references:
            lines.append(f"  {report.unresolved_references} reference(s) could not be resolved to a named API:")
            lines.extend(f"    {example}" for example in report.unresolved_examples[: 10 if verbose else 3])
        lines.append("")
    if report.library_changes is not None:
        counts = change_counts(report.library_changes)
        summary = ", ".join(f"{n} {kind}" for kind, n in counts.items() if n)
        lines.append(f"All public API changes ({summary or 'none'}):")
        for change in report.library_changes[:MAX_LIBRARY_CHANGES]:
            marker = "!" if change.breaking else " "
            text = f"  {marker} {change.kind:<17} {change.api}"
            if change.params:
                text += "  " + "; ".join(p.detail for p in change.params)
            elif change.detail:
                text += f"  {change.detail}"
            lines.append(text)
        if len(report.library_changes) > MAX_LIBRARY_CHANGES:
            lines.append(f"  ... {len(report.library_changes) - MAX_LIBRARY_CHANGES} more (use --format json for all)")
        lines.append("")
    lines.extend(f"Note: {note}" for note in report.notes)
    breaking = report.breaking
    confirmed = sum(1 for f in breaking if f.certainty == "confirmed")
    lines.append(
        f"Summary: {len(breaking)} breaking ({confirmed} confirmed, {len(breaking) - confirmed} possible), "
        f"{sum(1 for f in report.findings if f.certainty == 'unknown')} unknown, {len(report.findings)} finding(s) in total"
    )
    return "\n".join(lines)
