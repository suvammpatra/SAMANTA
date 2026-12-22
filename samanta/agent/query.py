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
ENGINES = ("graph", "coverage", "break", "floor")


def _brief(record: dict[str, Any]) -> dict[str, Any]:
    out = {k: record[k] for k in ("id", "code", "certainty", "severity", "distribution", "subject", "message", "next")}
    locations = record.get("locations", [])
    out["locations"] = locations[:BRIEF_LOCATIONS]
    if len(locations) > BRIEF_LOCATIONS:
        out["more_locations"] = len(locations) - BRIEF_LOCATIONS
    if "observed_calls" in record:
        out["observed_calls"] = record["observed_calls"]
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


__all__ = ["coverage", "dependency", "export", "findings", "graph", "show", "summary"]
