"""Text reports for the upgrade-intelligence commands.

Every renderer takes the command's JSON document (``to_dict()``), so the text
and the JSON can never disagree about what was found.
"""

from __future__ import annotations

from typing import Any

from samanta.evidence import CERTAINTIES

MAX_LOCATIONS = 5


def findings_block(findings: list[dict[str, Any]], verbose: bool = False, empty: str = "No findings.") -> list[str]:
    """Findings grouped by certainty, with locations; evidence and limitations with ``verbose``."""
    if not findings:
        return [empty, ""]
    lines: list[str] = []
    for certainty in CERTAINTIES:
        group = [f for f in findings if f["certainty"] == certainty]
        if not group:
            continue
        lines.append(f"{certainty.upper()} ({len(group)})")
        for f in group:
            lines.append(f"  {f['severity']:<6}  {f['code']:<28}  {f['message']}")
            locations = [loc if isinstance(loc, str) else f"{loc['file']}:{loc['line']}" for loc in f.get("locations", [])]
            if locations:
                shown = ", ".join(locations[:MAX_LOCATIONS]) + (f", +{len(locations) - MAX_LOCATIONS} more" if len(locations) > MAX_LOCATIONS else "")
                lines.append(f"          at {shown}")
            remediation = f.get("data", {}).get("remediation")
            if remediation:
                lines.append(f"          remediation: {_remediation(remediation)}")
            if verbose:
                for item in f.get("evidence", []):
                    lines.append(f"          [{item['kind']}] {item['source']}: {item['detail']}")
                for limit in f.get("limitations", []):
                    lines.append(f"          limitation: {limit}")
        lines.append("")
    return lines


def _remediation(item: dict[str, Any]) -> str:
    if item.get("action") == "upgrade":
        text = f"upgrade to {item['to']}"
        if item.get("blocked_by"):
            text += f" (blocked by: {', '.join(item['blocked_by'])})"
        return text
    action = item.get("action", "")
    reason = item.get("reason") or item.get("detail")
    return f"{action}: {reason}" if reason else action


def _notes(doc: dict[str, Any]) -> list[str]:
    return [f"Note: {note}" for note in doc.get("notes", [])]


def security_text(doc: dict[str, Any], verbose: bool = False) -> str:
    s = doc["summary"]
    lines = [f"SAMANTA security: {doc['project']['name'] or doc['project']['dir']}",
             f"Advisory store: {doc['store']}" + (" (offline)" if doc["offline"] else ""),
             f"Packages checked: {s['packages_checked']}; vulnerabilities: {s['vulnerabilities']}"
             + (f"; no advisory data for: {', '.join(s['packages_without_data'][:10])}" if s["packages_without_data"] else ""),
             "Exposure: " + ", ".join(f"{k} {v}" for k, v in s["by_exposure"].items()), ""]
    lines += findings_block(doc["findings"], verbose, "No known vulnerability affects the checked versions.")
    if verbose:
        lines += [f"  {p['distribution']} {p['version']}: {p['source'] or 'no data'}, fetched {p['fetched'] or '-'}, "
                  f"{p['advisories']} advisory record(s), {p['vulnerable']} affecting" for p in doc["packages"]]
    lines += [f"Limitation: {x}" for x in doc["limitations"]] if verbose else ["Exposure is not exploitability: see --verbose for the limits."]
    return "\n".join(lines + _notes(doc))


def changes_text(doc: dict[str, Any], verbose: bool = False) -> str:
    s = doc["summary"]
    lines = [f"SAMANTA changes: {doc['distribution']} {doc['from']} -> {doc['to']}  ({doc['scope']})",
             f"Releases from: {doc['source']}" + (" (offline)" if doc["offline"] else "") + f"; snapshots read: {s['snapshots_read']}",
             f"{s['changes']} API change(s), {s['breaking']} breaking, in {s['files']} file(s); {s['metadata_changes']} metadata change(s)", ""]
    for c in doc["changes"]:
        where = f"  at {', '.join(c['locations'][:3])}" if c.get("locations") else ""
        when = f"  (in {c['introduced_in']}, {c['determination']})" if c.get("introduced_in") else f"  ({c['determination']})"
        lines.append(f"  {'!' if c['breaking'] else ' '} {c['kind']:<18} {c['api']}{when}{where}")
        if verbose and c.get("detail"):
            lines.append(f"      {c['detail']}")
    for m in doc["metadata"]:
        lines.append(f"  * {m['kind']:<18} {m['name']}: {m['old'] or '-'} -> {m['new'] or '-'}" + (f"  (in {m['introduced_in']})" if m.get("introduced_in") else ""))
    lines.append("")
    if doc["files"]:
        lines.append("Affected files: " + ", ".join(doc["files"]))
    for version, items in doc["timeline"].items():
        lines.append(f"  {version}: {', '.join(items[:8])}" + (" ..." if len(items) > 8 else ""))
    lines.append("")
    lines += findings_block(doc["findings"], verbose)
    return "\n".join(lines + _notes(doc))


def regression_text(doc: dict[str, Any], verbose: bool = False) -> str:
    s = doc["summary"]
    skipped = s["not_compared"]
    skipped_text = (f"{sum(skipped.values())} not compared ({', '.join(f'{n} {reason}' for reason, n in sorted(skipped.items()))})"
                    if isinstance(skipped, dict) and skipped else f"{skipped or 0} not compared")
    lines = [f"SAMANTA regression: {doc['baseline']} vs {doc['candidate']}  ({doc['mode']})",
             f"Calls compared: {s['calls_compared']}, matched {s['matched']}, {skipped_text}",
             f"Behaviour changes: {s['findings']} ({s['explained']} explained by API changes, {s['unexplained']} unexplained); "
             f"{s['regressions']} of them are regressions (high or medium severity)"]
    lines += [f"  package changed: {p['package']} {p['baseline']} -> {p['candidate']}" for p in doc["package_changes"]]
    lines.append("")
    lines += findings_block(doc["findings"], verbose, "No behaviour changed in the compared calls.")
    explained = [f for f in doc["findings"] if (f.get("data") or {}).get("explanation") == "explained"]
    if explained:
        lines.append("Explained by BREAK findings:")
        lines += [f"  {f['subject']} ({f['code']}): by {', '.join(f['data'].get('explained_by', [])[:3])}" for f in explained]
        lines.append("")
    if verbose:
        lines += [f"Limitation: {x}" for x in doc["limitations"]]
    return "\n".join(lines + _notes(doc))


def ecosystem_text(doc: dict[str, Any], verbose: bool = False) -> str:
    lines = [f"SAMANTA ecosystem: {doc['project']['name'] or doc['project']['dir']}", ""]
    if doc["concentration"]:
        lines.append("Most depended-on packages (graph):")
        for row in doc["concentration"][:10]:
            lines.append(f"  {row['distribution']:<28} {row['transitive_dependents']} transitive dependent(s), "
                         f"required by {row['required_by_direct']} direct dependency(ies)" + (" [direct]" if row["direct"] else ""))
        lines.append("")
    if doc["activity"]:
        lines.append("Release activity (from the release listings; dates as uploaded):")
        for a in doc["activity"]:
            lines.append(f"  {a['distribution']:<28} installed {a['installed'] or '-'}, latest {a['latest'] or '-'} ({a['latest_uploaded'] or 'date unknown'}), "
                         f"{a['releases']} release(s), {a['releases_last_365_days'] if a['releases_last_365_days'] is not None else '?'} in the last 365 days, "
                         f"{a['behind'] if a['behind'] is not None else '?'} behind")
        lines.append("")
    for t in doc["targets"]:
        python = t["requires_python"] or ("any (none declared)" if t.get("requirements_known") else "unknown (release metadata not read)")
        lines.append(f"Target {t['distribution']}=={t['version']}: requires Python {python}; "
                     f"blocked by {', '.join(t['blocked_by']) or 'nothing'}; declared excludes {', '.join(t['declared_excludes']) or 'none'}")
    if doc["targets"]:
        lines.append("")
    lines += findings_block(doc["findings"], verbose)
    if verbose:
        lines += [f"Limitation: {x}" for x in doc["limitations"]]
    return "\n".join(lines + _notes(doc))


def predict_text(doc: dict[str, Any], verbose: bool = False) -> str:
    lines = [f"SAMANTA predict: {doc['distribution']} {doc['from'] or '?'} -> {doc['to'] or '?'}",
             f"Certainty: estimate ({doc['disclaimer']})", ""]
    for f in doc["findings"]:
        lines.append(f"  {f['severity']:<6}  {f['code']:<30}  {f['message']}")
        if verbose:
            data = f.get("data", {})
            lines.append(f"          basis: {data.get('basis', '-')}; rule: {data.get('rule', '-')}")
    if not doc["findings"]:
        lines.append("  no estimate could be made")
    lines.append("")
    return "\n".join(lines + _notes(doc))


def risk_text(doc: dict[str, Any], verbose: bool = False) -> str:
    project = doc["project"]
    lines = [f"SAMANTA risk ({doc['model']}, policy {doc['policy']['name']}, thresholds medium >= {doc['policy']['thresholds']['medium']}, "
             f"high >= {doc['policy']['thresholds']['high']})",
             f"Project: {project['band']}" + (f" (score {project['score']}, driven by {project['driven_by']})" if project["score"] is not None else ""), ""]
    for d in doc["dependencies"]:
        target = f" -> {d['target']['to']}" if d.get("target") and d["target"].get("to") else ""
        lines.append(f"{d['distribution']}{target}: {d['band']}" + (f" score {d['score']} (confirmed-only {d['confirmed_score']}), {d['certainty']}"
                                                                    if d["score"] is not None else "") + f"; completeness {d['completeness']:.0%}")
        for factor in sorted(d["factors"], key=lambda f: -f["points"])[: None if verbose else 5]:
            lines.append(f"    +{factor['points']:<3} {factor['rule']:<40} {factor['certainty']:<9} {len(factor['findings'])} finding(s)"
                         + (" (capped)" if factor["capped"] else ""))
        if d["not_assessed"]:
            lines.append(f"    not assessed: {', '.join(d['not_assessed'])}")
        if d["unknown_findings"]:
            lines.append(f"    {len(d['unknown_findings'])} undecided finding(s) (not scored)")
        if d["predictions"]:
            lines.append(f"    {len(d['predictions'])} estimate(s) (not scored)")
    comparison = doc.get("comparison")
    if comparison:
        lines.append("")
        lines.append("Compared with the previous assessment" + ("" if comparison["comparable"] else " (different model or policy: scores are not comparable)") + ":")
        for name, c in comparison["changes"].items():
            lines.append(f"  {name}: {c['band'][0] or '-'} -> {c['band'][1] or '-'} (score {c['score'][0]} -> {c['score'][1]}); "
                         f"{len(c['new_findings'])} new, {len(c['resolved_findings'])} resolved factor finding(s)")
        if not comparison["changes"]:
            lines.append("  nothing changed")
    lines.append("")
    return "\n".join(lines + _notes(doc))


def advice_text(doc: dict[str, Any], verbose: bool = False) -> str:
    lines = [f"SAMANTA advise (policy {doc['policy']}, Python {doc['python']})", doc["disclaimer"], ""]
    for a in doc["advice"]:
        rec = a["recommended"]
        if rec:
            risk = rec.get("risk") or {}
            lines.append(f"{a['distribution']} {a['installed'] or '-'} -> {rec['version']}  level {rec['level']}"
                         + (f", risk {risk.get('band')} ({risk.get('score')})" if risk else ""))
        else:
            lines.append(f"{a['distribution']} {a['installed'] or '-'}: no recommendation")
        vulns = a.get("installed_vulnerabilities")
        if vulns:
            lines.append(f"    installed {a['installed']} is affected by: {', '.join(vulns)}")
        elif vulns is None and a["installed"]:
            lines.append("    security: not checked (no advisory data for it)")
        lines += [f"    because: {r}" for r in a["reasons"]]
        lines += [f"    action needed: {m}" for m in a["migration_actions"]]
        lines += [f"    unresolved: {u}" for u in a["unresolved"]]
        for alt in a["alternatives"][: None if verbose else 3]:
            risk = alt.get("risk") or {}
            lines.append(f"    alternative {alt['version']}: level {alt['level']}" + (f", risk {risk.get('band')}" if risk else ""))
        for rej in a["rejected"][: None if verbose else 5]:
            lines.append(f"    rejected {rej['version']}: {'; '.join(rej['reasons'])}")
        if len(a["rejected"]) > 5 and not verbose:
            lines.append(f"    ... {len(a['rejected']) - 5} more rejected (--verbose)")
        if a["not_evaluated"]:
            lines.append(f"    not evaluated: {', '.join(a['not_evaluated'][:10])}")
        lines.append("")
    attention = [f for f in doc.get("findings", []) if f["code"] == "no-safe-candidate"]
    for f in attention:
        lines.append(f"! {f['message']}")
    if attention:
        lines.append("")
    return "\n".join(lines + _notes(doc))


def fix_text(doc: dict[str, Any], diff: str, verbose: bool = False) -> str:
    s = doc["summary"]
    lines = [f"SAMANTA fix plan {doc['id']}: {s['applicable']} applicable fix(es), {s['conflicts']} conflict(s), {s['manual']} manual item(s)", ""]
    for f in doc["fixes"]:
        lines.append(f"  [{f['id']}] {f['status']:<9} {f['kind']:<10} {f['title']}")
        if verbose:
            lines.append(f"      {f['explanation']}")
        if f.get("validated") is not None:
            lines.append(f"      validation: {'passed' if f['validated'] else 'FAILED'}: {f['validation']}")
    for m in doc["manual"]:
        lines.append(f"  manual: {m['subject']}: {m['reason']}" + (f"  at {', '.join(m['locations'][:3])}" if m.get("locations") else ""))
    lines.append("")
    if diff:
        lines += [diff.rstrip("\n"), ""]
    lines += _notes(doc)
    if s["applicable"] and not doc.get("applied"):
        lines.append(f"Nothing was changed. To apply after review: samanta fix --apply {doc['id']}")
    return "\n".join(lines)


def upgrade_text(doc: dict[str, Any], verbose: bool = False) -> str:
    risk = doc["risk"] or {}
    lines = [f"SAMANTA upgrade: {doc['distribution']} {doc['installed']} -> {doc['target'] or '(no target)'}"]
    if doc["target"] is None:
        lines.append("Verification level: none, there is no target to verify (see the notes)")
    else:
        lines.append(f"Verification level: {doc['verification_level'] or 'not resolvable'}  ({doc['disclaimer']})")
    if risk:
        lines.append(f"Risk: {risk['band']}" + (f" score {risk['score']}, {risk['certainty']}" if risk.get("score") is not None else "")
                     + f"; {risk['explanation']}")
    stages = doc["stages"]
    if stages.get("break"):
        b = stages["break"]
        lines.append(f"BREAK: {b.get('breaking', 0)} breaking finding(s), {b.get('unresolved_references', 0)} unresolved reference(s)")
    if stages.get("security"):
        s = stages["security"]
        lines.append(f"SECURITY: installed affected by {len(s['installed_vulnerabilities'])}, target by {len(s['target_vulnerabilities'])}; "
                     f"fixed by the upgrade: {', '.join(s['fixed_by_upgrade']) or 'none'}")
    if doc["fix_plan"]:
        fp = doc["fix_plan"]
        lines.append(f"AUTO-FIX: plan {fp['id']}: {fp['applicable']} applicable fix(es), {len(fp['manual'])} manual item(s) (samanta fix --show {fp['id']})")
    lines.append("")
    lines += findings_block(doc["findings"], verbose)
    return "\n".join(lines + _notes(doc))
