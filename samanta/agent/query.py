"""Read-only, token-economical queries over a saved agent state.

Every function takes the state document and returns a small JSON-ready
dict. Findings are listed in a *brief* form by default (no evidence, at most
three locations); ``show`` and ``evidence=True`` give the rest on demand.
Lists are paginated with an opaque cursor: the next offset plus a tag of the
state and the filters, so a cursor from another state (``inspect`` ran in
between) or from other filters is refused instead of silently skipping or
repeating findings.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from packaging.utils import canonicalize_name

from samanta.agent.state import NEXT_ACTIONS, AgentError, staleness
from samanta.evidence import CERTAINTIES, SEVERITIES

BRIEF_LOCATIONS = 3
DEFAULT_LIMIT = 20
MAX_LIMIT = 500
ENGINES = ("graph", "coverage", "break", "floor", "security", "ecosystem", "change-map", "predict", "regression", "advisor", "risk")
#: ``data`` keys a brief record keeps: the few that decide what to do (the rest via ``show``).
BRIEF_DATA = ("advisory", "aliases", "fixed_versions", "exposure", "reachability", "remediation", "explanation", "band", "score",
              "value", "recommended")


def _brief(record: dict[str, Any]) -> dict[str, Any]:
    out = {k: record[k] for k in ("id", "code", "certainty", "severity", "distribution", "subject", "message", "next")}
    locations = record.get("locations", [])
    out["locations"] = locations[:BRIEF_LOCATIONS]
    if len(locations) > BRIEF_LOCATIONS:
        out["more_locations"] = len(locations) - BRIEF_LOCATIONS
    if "observed_calls" in record:
        out["observed_calls"] = record["observed_calls"]
    data = {k: record["data"][k] for k in BRIEF_DATA if k in record.get("data", {})}
    if data:
        out["data"] = data
    return out


def _with_evidence(records: list[dict[str, Any]], state: dict[str, Any]) -> dict[str, Any]:
    ids = sorted({e for r in records for e in r.get("evidence", [])})
    return {e: state["evidence"][e] for e in ids if e in state["evidence"]}


def _counts(records: list[dict[str, Any]], key: str, values: tuple[str, ...] | None = None) -> dict[str, int]:
    counts: dict[str, int] = {}
    for record in records:
        counts[record[key]] = counts.get(record[key], 0) + 1
    if values:
        return {v: counts[v] for v in values if counts.get(v)}
    return dict(sorted(counts.items()))


def summary(state: dict[str, Any], *, top: int = 5, check_stale: bool = True) -> dict[str, Any]:
    findings = state["findings"]
    actionable = [r for r in findings if r["severity"] != "info"]
    stale = staleness(state) if check_stale else []
    return {
        "kind": "agent-summary",
        "project": state["project"]["name"] or state["project"]["dir"],
        "created": state.get("created"),
        "stale": bool(stale),
        "stale_reasons": stale,
        "engines": {
            "graph": {k: state["engines"]["graph"][k] for k in ("nodes", "direct", "transitive", "cycles")},
            "coverage": {k: state["engines"]["coverage"][k] for k in ("identified_apis", "both", "static_only", "dynamic_only", "unresolved_references")},
            "break": [{k: run.get(k) for k in ("distribution", "from", "to")} | {"findings": len(run.get("finding_ids", []))} for run in state["engines"]["break"]],
            "floor": None if state["engines"]["floor"] is None else state["engines"]["floor"]["dependencies"],
            "tapes": len(state["inputs"]["tapes"]),
            **{key: state["engines"][key] for key in ("security", "risk", "advice", "regression", "fixes") if state["engines"].get(key) is not None},
        },
        "findings": {
            "total": len(findings),
            "by_severity": _counts(findings, "severity", SEVERITIES),
            "by_certainty": _counts(findings, "certainty", CERTAINTIES),
            "by_engine": _counts(findings, "engine"),
        },
        "top": [_brief(r) for r in actionable[:top]],
        "errors": state["errors"],
    }


def findings(
    state: dict[str, Any],
    *,
    dependency: str | None = None,
    file: str | None = None,
    engine: str | None = None,
    code: str | None = None,
    certainty: str | None = None,
    min_severity: str | None = None,
    changed_since: dict[str, Any] | None = None,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    evidence: bool = False,
    full: bool = False,
) -> dict[str, Any]:
    if certainty is not None and certainty not in CERTAINTIES:
        raise AgentError("invalid-argument", f"unknown certainty {certainty!r}", f"one of: {', '.join(CERTAINTIES)}")
    if min_severity is not None and min_severity not in SEVERITIES:
        raise AgentError("invalid-argument", f"unknown severity {min_severity!r}", f"one of: {', '.join(SEVERITIES)}")
    if not 1 <= limit <= MAX_LIMIT:
        raise AgentError("invalid-argument", f"limit must be between 1 and {MAX_LIMIT}", "")
    if engine is not None and engine not in ENGINES:
        raise AgentError("invalid-argument", f"unknown engine {engine!r}", f"one of: {', '.join(ENGINES)}")
    if code is not None and code not in NEXT_ACTIONS:
        raise AgentError("invalid-argument", f"unknown finding code {code!r}", f"one of: {', '.join(sorted(NEXT_ACTIONS))}")
    filters = [dependency and canonicalize_name(dependency), file, engine, code, certainty, min_severity,
               changed_since.get("created") if changed_since is not None else None]
    tag = _page_tag(state, filters)
    offset = _offset(cursor, tag)
    selected = state["findings"]
    if dependency:
        name = canonicalize_name(dependency)
        selected = [r for r in selected if r["distribution"] == name]
    if file:
        wanted = file.replace("\\", "/").strip("/")
        selected = [r for r in selected if any(loc.rpartition(":")[0] == wanted or loc.startswith(wanted + "/") for loc in r["locations"])]
    if engine:
        selected = [r for r in selected if r["engine"] == engine]
    if code:
        selected = [r for r in selected if r["code"] == code]
    if certainty:
        selected = [r for r in selected if r["certainty"] == certainty]
    if min_severity:
        allowed = set(SEVERITIES[: SEVERITIES.index(min_severity) + 1])
        selected = [r for r in selected if r["severity"] in allowed]
    resolved: list[str] = []
    if changed_since is not None:
        before = {r["id"] for r in changed_since.get("findings", [])}
        now = {r["id"] for r in state["findings"]}
        selected = [r for r in selected if r["id"] not in before]
        resolved = sorted(before - now)
    if offset > len(selected):
        raise AgentError("invalid-argument", f"cursor {cursor!r} is past the end ({len(selected)} findings)", "start again without --cursor")
    page = selected[offset: offset + limit]
    out: dict[str, Any] = {
        "kind": "agent-findings",
        "total": len(selected),
        "offset": offset,
        "returned": len(page),
        "next_cursor": f"{offset + limit}.{tag}" if offset + limit < len(selected) else None,
        "findings": page if full else [_brief(r) for r in page],
    }
    if changed_since is not None:
        out["resolved"] = resolved
    if evidence:
        out["evidence"] = _with_evidence(page, state)
    return out


def _page_tag(state: dict[str, Any], filters: list[Any]) -> str:
    """Identity of one listing: the state's findings and the filters (8 hex characters)."""
    material = json.dumps([state.get("created"), [r["id"] for r in state["findings"]], filters])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:8]


def _offset(cursor: str | None, tag: str) -> int:
    if not cursor:
        return 0
    number, _, cursor_tag = cursor.partition(".")
    if not number.isdigit() or (cursor_tag and len(cursor_tag) != 8):
        raise AgentError("invalid-argument", f"invalid cursor {cursor!r}", "pass the next_cursor of the previous page")
    if cursor_tag and cursor_tag != tag:
        raise AgentError("stale-cursor", "the cursor belongs to another state or other filters",
                         "start again without --cursor (the state changed, or the filters differ from the first page)")
    return int(number)


def show(state: dict[str, Any], finding_id: str, *, evidence: bool = True) -> dict[str, Any]:
    prefix = finding_id.strip().lower()
    if len(prefix) < 4:
        raise AgentError("invalid-argument", "give at least 4 characters of the finding id", "")
    matches = [r for r in state["findings"] if r["id"].startswith(prefix)]
    if not matches:
        raise AgentError("unknown-finding", f"no finding with id {finding_id!r}", "list ids with: samanta agent findings")
    if len(matches) > 1:
        raise AgentError("ambiguous-id", f"{len(matches)} findings start with {finding_id!r}: {', '.join(r['id'] for r in matches[:10])}",
                         "give more characters of the id")
    record = matches[0]
    out: dict[str, Any] = {"kind": "agent-finding", "finding": record}
    if evidence:
        out["evidence"] = _with_evidence([record], state)
    return out


def dependency(state: dict[str, Any], name: str) -> dict[str, Any]:
    key = canonicalize_name(name)
    info = state["dependencies"].get(key)
    if info is None:
        raise AgentError("unknown-dependency", f"{name} is not in the project's graph or usage",
                         f"known: {', '.join(sorted(state['dependencies'])[:30])}")
    coverage_dep = next((d for d in state["coverage"]["dependencies"] if d["distribution"] == key), None)
    graph_view = graph(state, key, depth=1)
    return {
        "kind": "agent-dependency",
        "distribution": key,
        **info,
        "required_by": _edges(graph_view["required_by"]),
        "requires": _edges(graph_view["requires"]),
        "paths": graph_view["paths"][:5],
        "coverage": coverage_dep["metrics"] if coverage_dep else None,
        "break": [run for run in state["engines"]["break"] if run["distribution"] == key],
        "floor": (state["engines"]["floor"] or {}).get("dependencies", {}).get(key),
        "findings": [_brief(r) for r in state["findings"] if r["distribution"] == key],
    }


def _edges(edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per (parent, child): the relations that support it, and its specifiers."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for edge in edges:
        entry = merged.setdefault((edge["parent"], edge["child"]), {"parent": edge["parent"], "child": edge["child"], "relations": [], "specifiers": []})
        if edge["relation"] not in entry["relations"]:
            entry["relations"].append(edge["relation"])
        if edge.get("specifier") and edge["specifier"] not in entry["specifiers"]:
            entry["specifiers"].append(edge["specifier"])
        if edge.get("satisfied") is False:
            entry["satisfied"] = False
    return list(merged.values())


def graph(state: dict[str, Any], name: str, *, depth: int = 1) -> dict[str, Any]:
    from samanta.analyzers.graph import DependencyGraph

    key = canonicalize_name(name)
    model = DependencyGraph.from_dict(state["graph"])
    if key not in model.nodes:
        raise AgentError("unknown-dependency", f"{name} is not in the dependency graph", "")
    if not 0 <= depth <= 10:
        raise AgentError("invalid-argument", "depth must be between 0 and 10", "")
    return {"kind": "agent-graph", "distribution": key, **model.subgraph(key, depth=depth)}


def coverage(state: dict[str, Any], *, dependency: str | None = None, classification: str | None = None, file: str | None = None) -> dict[str, Any]:
    from samanta.upgrade.coverage import CLASSES, UNRESOLVED

    if classification is not None and classification not in CLASSES:
        raise AgentError("invalid-argument", f"unknown class {classification!r}", f"one of: {', '.join(CLASSES)}")
    deps = state["coverage"]["dependencies"]
    if dependency:
        key = canonicalize_name(dependency)
        deps = [d for d in deps if d["distribution"] == key]
        if not deps:
            raise AgentError("unknown-dependency", f"no usage of {dependency} was found", "")
    wanted = file.replace("\\", "/").strip("/") if file else None
    out = []
    for dep in deps:
        apis = dep["apis"]
        if classification:
            apis = [a for a in apis if a["class"] == classification] if classification != UNRESOLVED else []
        if wanted:
            apis = [a for a in apis if any(loc.rpartition(":")[0] == wanted for loc in a["locations"])]
        unresolved = dep.get("unresolved", []) if classification in (None, UNRESOLVED) else []
        if wanted:
            unresolved = [u for u in unresolved if u["location"].rpartition(":")[0] == wanted]
        out.append({
            "distribution": dep["distribution"],
            "metrics": dep["metrics"],
            "apis": [{k: a[k] for k in ("api", "class", "static_references", "observed_calls")} | ({"breaking": a["breaking"]} if a.get("breaking") else {})
                     for a in apis],
            "unresolved": unresolved,
        })
    return {"kind": "agent-coverage", "totals": state["coverage"]["totals"], "dependencies": out,
            "limitations": state["coverage"]["limitations"]}


def export(state: dict[str, Any]) -> dict[str, Any]:
    """Everything, for tools that want the whole document."""
    return state


# ---------------------------------------------------------------------------
# Upgrade intelligence: RISK, ADVISOR, SECURITY, AUTO-FIX, CHANGE-MAP, REGRESSION, ECOSYSTEM, PREDICT
# ---------------------------------------------------------------------------

_HOW_TO_RUN = {
    "risk": "samanta agent inspect (RISK always runs; give --break DIST for API evidence)",
    "advice": "samanta agent inspect --advise [DIST]",
    "security": "samanta agent inspect --security",
    "fixes": "samanta agent inspect --break DIST --fixes",
    "changes": "samanta agent inspect --break DIST --changes",
    "regression": "samanta agent inspect --regression BASELINE CANDIDATE",
    "ecosystem": "samanta agent inspect (ECOSYSTEM always runs; --activity adds release activity)",
    "predict": "samanta agent inspect --break DIST",
}


def _section(state: dict[str, Any], key: str) -> Any:
    if state.get(key) is None:
        raise AgentError("not-run", f"the saved state has no {key} result", _HOW_TO_RUN[key])
    return state[key]


def _by_id(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {r["id"]: r for r in state["findings"]}


def _briefs(state: dict[str, Any], ids: list[str]) -> list[dict[str, Any]]:
    table = _by_id(state)
    return [_brief(table[i]) for i in ids if i in table]


def _known(state: dict[str, Any], name: str, entries: list[str]) -> str:
    key = canonicalize_name(name)
    if key not in entries:
        raise AgentError("unknown-dependency", f"no result for {name}", f"results exist for: {', '.join(entries[:30]) or 'none'}")
    return key


def risk(state: dict[str, Any], dependency: str | None = None, *, evidence: bool = False) -> dict[str, Any]:
    """The project's band, or one dependency's: score, every factor with its findings, unknowns and predictions (the "why")."""
    doc = _section(state, "risk")
    deps = {d["distribution"]: d for d in doc["dependencies"]}
    if dependency is None:
        return {"kind": "agent-risk", "model": doc["model"], "policy": doc["policy"], "project": doc["project"],
                "dependencies": [{k: d[k] for k in ("distribution", "band", "score", "certainty", "completeness")} for d in doc["dependencies"]],
                "comparison": doc.get("comparison")}
    key = _known(state, dependency, sorted(deps))
    entry = deps[key]
    ids = [i for f in entry["factors"] for i in f["findings"]]
    out = {"kind": "agent-risk", "model": doc["model"], "policy": doc["policy"], "dependency": entry,
           "factor_findings": _briefs(state, ids), "unknown": _briefs(state, entry["unknown_findings"]),
           "predictions": _briefs(state, entry["predictions"])}
    if evidence:
        table = _by_id(state)
        out["evidence"] = _with_evidence([table[i] for i in ids if i in table], state)
    return out


def advice(state: dict[str, Any], dependency: str | None = None) -> dict[str, Any]:
    """ADVISOR: the recommendation per dependency, or one dependency's full advice (alternatives and every rejection)."""
    doc = _section(state, "advice")
    entries = {a["distribution"]: a for a in doc["advice"]}
    if dependency is None:
        return {"kind": "agent-advice", "policy": doc["policy"], "python": doc["python"], "disclaimer": doc["disclaimer"],
                "advice": [{"distribution": a["distribution"], "installed": a["installed"],
                            "recommended": (a["recommended"] or {}).get("version"), "level": (a["recommended"] or {}).get("level"),
                            "band": (a["recommended"] or {}).get("risk", {}).get("band"), "rejected": len(a["rejected"]),
                            "unresolved": len(a["unresolved"])} for a in doc["advice"]],
                "notes": doc["notes"]}
    key = _known(state, dependency, sorted(entries))
    return {"kind": "agent-advice", "policy": doc["policy"], "python": doc["python"], "disclaimer": doc["disclaimer"], "advice": entries[key]}


def security(state: dict[str, Any], dependency: str | None = None, *, exposure: str | None = None) -> dict[str, Any]:
    """SECURITY: vulnerabilities (brief, with advisory, exposure, fixed versions and remediation) and the data's freshness."""
    from samanta.upgrade.security import EXPOSURES

    doc = _section(state, "security")
    if exposure is not None and exposure not in EXPOSURES:
        raise AgentError("invalid-argument", f"unknown exposure {exposure!r}", f"one of: {', '.join(EXPOSURES)}")
    records = [r for r in state["findings"] if r["engine"] == "security"]
    if dependency:
        key = canonicalize_name(dependency)
        records = [r for r in records if r["distribution"] == key]
    if exposure:
        records = [r for r in records if r.get("data", {}).get("exposure") == exposure]
    packages = doc["packages"] if not dependency else [p for p in doc["packages"] if p["distribution"] == canonicalize_name(dependency)]
    return {"kind": "agent-security", "summary": doc["summary"], "store": doc["store"], "packages": packages,
            "findings": [_brief(r) for r in records], "limitations": doc["limitations"]}


def fixes(state: dict[str, Any]) -> dict[str, Any]:
    """AUTO-FIX: the saved plan's id, its fixes (titles and status) and the manual items. The diff is in the plan directory."""
    doc = _section(state, "fixes")
    return {"kind": "agent-fixes", **doc,
            "apply": f"review .samanta/fixes/{doc['id']}/changes.patch, then: samanta fix --apply {doc['id']} (asks for confirmation)"}


def changes(state: dict[str, Any], dependency: str, *, file: str | None = None, limit: int = DEFAULT_LIMIT, cursor: str | None = None) -> dict[str, Any]:
    """CHANGE-MAP for one upgrade: the API changes that touch the project's usage, paginated, optionally for one file."""
    docs = {d["distribution"]: d for d in _section(state, "changes")}
    key = _known(state, dependency, sorted(docs))
    if not 1 <= limit <= MAX_LIMIT:
        raise AgentError("invalid-argument", f"limit must be between 1 and {MAX_LIMIT}", "")
    doc = docs[key]
    items = doc["changes"]
    wanted = file.replace("\\", "/").strip("/") if file else None
    if wanted:
        items = [c for c in items if any(loc.rpartition(":")[0] == wanted for loc in c.get("locations", []))]
    tag = _page_tag(state, [key, wanted, "changes"])
    offset = _offset(cursor, tag)
    page = items[offset:offset + limit]
    more = offset + limit < len(items)
    return {"kind": "agent-changes", "distribution": key, "from": doc["from"], "to": doc["to"], "summary": doc["summary"],
            "metadata": doc["metadata"], "total": len(items), "changes": page,
            "next_cursor": f"{offset + limit}.{tag}" if more else None, "timeline": doc["timeline"], "files": doc["files"]}


def regression(state: dict[str, Any], dependency: str | None = None) -> dict[str, Any]:
    """REGRESSION: behaviour changes between two recordings, mapped to dependencies and explained (or not) by BREAK."""
    doc = _section(state, "regression")
    records = [r for r in state["findings"] if r["engine"] == "regression"]
    if dependency:
        key = canonicalize_name(dependency)
        records = [r for r in records if r["distribution"] == key]
    return {"kind": "agent-regression", "baseline": doc["baseline"], "candidate": doc["candidate"], "summary": doc["summary"],
            "package_changes": doc["package_changes"], "findings": [_brief(r) for r in records], "limitations": doc["limitations"]}


def ecosystem(state: dict[str, Any], dependency: str | None = None) -> dict[str, Any]:
    """ECOSYSTEM: concentration, shared dependencies, release activity (when collected) and upgrade-target constraints."""
    doc = _section(state, "ecosystem")
    records = [r for r in state["findings"] if r["engine"] == "ecosystem"]
    if dependency is None:
        return {"kind": "agent-ecosystem", "concentration": doc["concentration"][:10], "shared": dict(list(doc["shared"].items())[:10]),
                "activity": doc["activity"], "findings": [_brief(r) for r in records], "limitations": doc["limitations"]}
    key = canonicalize_name(dependency)
    return {"kind": "agent-ecosystem", "distribution": key,
            "concentration": [c for c in doc["concentration"] if c.get("distribution") == key],
            "activity": [a for a in doc["activity"] if a.get("distribution") == key],
            "targets": [t for t in doc["targets"] if t.get("distribution") == key],
            "findings": [_brief(r) for r in records if r["distribution"] == key], "limitations": doc["limitations"]}


def predict(state: dict[str, Any], dependency: str) -> dict[str, Any]:
    """PREDICT: the estimates for one upgrade (every one labelled an estimate, with its basis)."""
    docs = {d["distribution"]: d for d in _section(state, "predict")}
    key = _known(state, dependency, sorted(docs))
    doc = docs[key]
    return {"kind": "agent-predict", "distribution": key, "from": doc["from"], "to": doc["to"], "disclaimer": doc["disclaimer"],
            "estimates": _briefs(state, doc["finding_ids"]), "notes": doc["notes"]}


def file(state: dict[str, Any], path: str) -> dict[str, Any]:
    """Everything about one source file: its findings (all engines), the dependency APIs it uses and its unresolved references."""
    wanted = path.replace("\\", "/").strip("/")
    if not wanted:
        raise AgentError("invalid-argument", "give a project-relative file path", "")
    records = [r for r in state["findings"] if any(loc.rpartition(":")[0] == wanted for loc in r["locations"])]
    apis, unresolved = [], []
    for dep in state["coverage"]["dependencies"]:
        for api in dep["apis"]:
            lines = [loc for loc in api["locations"] if loc.rpartition(":")[0] == wanted]
            if lines:
                apis.append({"distribution": dep["distribution"], "api": api["api"], "class": api["class"], "locations": lines[:BRIEF_LOCATIONS]})
        unresolved += [u for u in dep.get("unresolved", []) if u["location"].rpartition(":")[0] == wanted]
    if not records and not apis and not unresolved:
        raise AgentError("unknown-file", f"nothing is known about {path}", "paths are project-relative with '/' separators, e.g. src/app.py")
    return {"kind": "agent-file", "file": wanted, "findings": [_brief(r) for r in records], "apis": apis, "unresolved": unresolved}


__all__ = [
    "advice", "changes", "coverage", "dependency", "ecosystem", "export", "file", "findings", "fixes", "graph", "predict",
    "regression", "risk", "security", "show", "summary",
]
