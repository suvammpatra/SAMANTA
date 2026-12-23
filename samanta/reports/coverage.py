"""Text report for ``samanta coverage``."""

from __future__ import annotations

from pathlib import Path

from packaging.utils import canonicalize_name

from samanta.upgrade.coverage import UNRESOLVED, CoverageReport


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.0f}%"


def coverage_report(report: CoverageReport, dependency: str | None = None, classification: str | None = None) -> str:
    name = report.project_name or report.project_dir.name
    lines = [f"SAMANTA coverage: {name} ({report.project_dir})"]
    lines.append(f"Tapes: {len(report.tapes)}" + (f" ({', '.join(Path(t).name for t in report.tapes)})" if report.tapes else ""))
    for item in report.breaks:
        lines.append(f"Breaking changes from: {item['distribution']} {item['from']} -> {item['to']}")
    lines.append("This is dependency API coverage, not test coverage: 'not observed' means not observed in these tapes.")
    lines.append("")
    names = [canonicalize_name(dependency)] if dependency else sorted(report.dependencies)
    for dist in names:
        dep = report.dependencies[dist]
        m = dep.metrics()
        where = f" ({dep.relation} dependency)" if dep.relation else ""
        lines.append(f"{dist} {dep.installed_version or '(not installed)'}{where}")
        lines.append(
            f"  {m['identified_apis']} APIs: {m['both']} static+dynamic, {m['static_only']} static only, "
            f"{m['dynamic_only']} dynamic only; {m['unresolved_references']} unresolved reference(s)"
        )
        lines.append(
            f"  observed share of static {_pct(m['observed_share_of_static'])}, static share of observed "
            f"{_pct(m['static_share_of_observed'])}, resolution rate {_pct(m['resolution_rate'])}"
        )
        if m["affected_apis"]:
            lines.append(f"  breaking: {m['affected_apis']} affected API(s), {m['affected_observed']} observed, {m['affected_unobserved']} NOT observed")
        if classification != UNRESOLVED:
            for api in dep.apis:
                if classification and api.classification != classification:
                    continue
                flag = "  BREAKING: " + ", ".join(sorted({b["code"] for b in api.breaking})) if api.breaking else ""
                where_used = f"  {api.locations[0]}" + (f" (+{len(api.locations) - 1})" if len(api.locations) > 1 else "") if api.locations else ""
                lines.append(f"    {api.classification:<18} {api.api}  static {api.static_references}, calls {api.observed_calls}{where_used}{flag}")
        if classification in (None, UNRESOLVED):
            for item in dep.unresolved:
                lines.append(f"    {UNRESOLVED:<18} {item['expression']}  {item['location']}  ({item['reason']})")
        lines.append("")
    totals = report.totals()
    if not dependency:
        lines.append(
            f"Total: {totals['identified_apis']} APIs across {len(report.dependencies)} distribution(s); observed share of static "
            f"{_pct(totals['observed_share_of_static'])}, static share of observed {_pct(totals['static_share_of_observed'])}"
        )
    for finding in report.findings:
        if not dependency or finding.distribution == canonicalize_name(dependency):
            lines.append(f"  {finding.certainty.upper():<9} {finding.severity:<6}  {finding.code}  {finding.message}")
    lines.extend(f"Note: {note}" for note in report.notes)
    return "\n".join(lines)
