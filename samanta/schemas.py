"""JSON Schemas (draft 2020-12) for SAMANTA's machine-readable outputs, and a small validator.

The schemas describe the documents agents and tools consume: the agent
state and every ``samanta agent`` response, plus ``graph``, ``coverage`` and
``error`` documents. ``samanta agent schema KIND`` prints one.

Compatibility: within one ``schema_version`` fields are only ever *added*;
consumers should ignore properties they do not know. Removing or renaming a
field, or changing its type, increments ``schema_version``.

:func:`validate` implements the subset of JSON Schema these schemas use
(``type``, ``enum``, ``const``, ``required``, ``properties``,
``additionalProperties``, ``items``, ``anyOf``, ``allOf``, ``minimum``, ``pattern`` and
local ``$ref``), with the standard library only.
"""

from __future__ import annotations

import re
from typing import Any

DIALECT = "https://json-schema.org/draft/2020-12/schema"

CERTAINTY = {"enum": ["confirmed", "possible", "unknown", "estimate"]}
SEVERITY = {"enum": ["high", "medium", "low", "info"]}
FINDING_ID = {"type": "string", "pattern": "[0-9a-f]{16}"}
EVIDENCE_ID = {"type": "string", "pattern": "e[0-9a-f]{11}"}
LOCATION = {"type": "string", "pattern": ".+:[0-9]+"}
STRINGS = {"type": "array", "items": {"type": "string"}}
NULLABLE_STRING = {"type": ["string", "null"]}
RATIO = {"anyOf": [{"type": "number", "minimum": 0}, {"type": "null"}]}

DEFS: dict[str, Any] = {
    "evidence": {
        "type": "object",
        "required": ["kind", "source", "detail"],
        "properties": {
            "kind": {"enum": ["release-snapshot", "installed-index", "static-usage", "tape", "replay", "advisory", "graph", "heuristic"]},
            "source": {"type": "string"},
            "detail": {"type": "string"},
            "data": {"type": "object"},
        },
    },
    "finding": {
        "description": "An agent finding record: evidence is referenced by id into the evidence table.",
        "type": "object",
        "required": ["id", "engine", "code", "certainty", "severity", "distribution", "subject", "message", "locations", "evidence", "next"],
        "properties": {
            "id": FINDING_ID,
            "engine": {"type": "string"},
            "code": {"type": "string", "pattern": "[a-z0-9-]+"},
            "certainty": CERTAINTY,
            "severity": SEVERITY,
            "distribution": {"type": "string"},
            "subject": {"type": "string"},
            "message": {"type": "string"},
            "locations": {"type": "array", "items": LOCATION},
            "evidence": {"type": "array", "items": EVIDENCE_ID},
            "next": {"type": "string"},
            "versions": {"type": "object", "required": ["from", "to"], "properties": {"from": NULLABLE_STRING, "to": NULLABLE_STRING}},
            "observed_calls": {"type": ["integer", "null"], "minimum": 0},
            "limitations": STRINGS,
            "open_questions": STRINGS,
            "data": {"type": "object", "description": "engine-specific structured detail (e.g. advisory, exposure, remediation, explanation)"},
        },
    },
    "report_finding": {
        "description": "A finding as engine reports print it: evidence inline, locations as objects.",
        "type": "object",
        "required": ["id", "engine", "code", "certainty", "severity", "distribution", "subject", "message", "locations", "evidence", "limitations"],
        "properties": {
            "id": FINDING_ID,
            "engine": {"type": "string"},
            "code": {"type": "string", "pattern": "[a-z0-9-]+"},
            "certainty": CERTAINTY,
            "severity": SEVERITY,
            "distribution": {"type": "string"},
            "subject": {"type": "string"},
            "message": {"type": "string"},
            "locations": {"type": "array", "items": {"type": "object", "required": ["file", "line"]}},
            "evidence": {"type": "array", "items": {"$ref": "#/$defs/evidence"}},
            "limitations": STRINGS,
            "data": {"type": "object"},
        },
    },
    "risk_dependency": {
        "type": "object",
        "required": ["distribution", "band", "score", "confirmed_score", "certainty", "completeness", "assessed", "not_assessed", "factors",
                     "unknown_findings", "predictions", "explanation"],
        "properties": {
            "current_vulnerabilities": {"type": "array", "items": {"type": "string"}},
            "current_state": {"type": "array", "items": {"type": "string"}},
            "band": {"enum": ["LOW", "MEDIUM", "HIGH", "UNASSESSED"]},
            "score": {"type": ["integer", "null"], "minimum": 0},
            "confirmed_score": {"type": ["integer", "null"], "minimum": 0},
            "certainty": CERTAINTY,
            "completeness": {"type": "number", "minimum": 0},
            "assessed": STRINGS,
            "not_assessed": STRINGS,
            "factors": {"type": "array", "items": {"type": "object", "required": ["rule", "dimension", "points", "certainty", "findings", "capped"],
                                                   "properties": {"points": {"type": "integer", "minimum": 0},
                                                                  "findings": {"type": "array", "items": FINDING_ID}}}},
            "unknown_findings": {"type": "array", "items": FINDING_ID},
            "predictions": {"type": "array", "items": FINDING_ID},
            "explanation": {"type": "string"},
        },
    },
    "brief": {
        "description": "A finding without evidence, with at most three locations.",
        "type": "object",
        "required": ["id", "code", "certainty", "severity", "distribution", "subject", "message", "next", "locations"],
        "properties": {
            "id": FINDING_ID,
            "code": {"type": "string"},
            "certainty": CERTAINTY,
            "severity": SEVERITY,
            "distribution": {"type": "string"},
            "subject": {"type": "string"},
            "message": {"type": "string"},
            "next": {"type": "string"},
            "locations": {"type": "array", "items": LOCATION},
            "more_locations": {"type": "integer", "minimum": 1},
            "observed_calls": {"type": ["integer", "null"], "minimum": 0},
            "data": {"type": "object", "description": "the decisive keys of the finding's data (advisory, exposure, remediation, ...)"},
        },
        "additionalProperties": False,
    },
    "evidence_table": {"type": "object", "additionalProperties": {"$ref": "#/$defs/evidence"}},
    "engine_error": {
        "type": "object",
        "required": ["engine", "code", "message"],
        "properties": {"engine": {"type": "string"}, "distribution": {"type": "string"}, "code": {"type": "string"}, "message": {"type": "string"}},
    },
    "edge": {
        "type": "object",
        "required": ["parent", "child", "relation", "specifier", "source", "active", "satisfied"],
        "properties": {
            "parent": {"type": "string"},
            "child": {"type": "string"},
            "relation": {"enum": ["declared", "installed", "resolved", "inferred"]},
            "specifier": {"type": "string"},
            "marker": {"type": "string"},
            "extra": {"type": "string"},
            "extras": STRINGS,
            "group": {"type": "string"},
            "source": {"type": "string"},
            "active": {"type": ["boolean", "null"]},
            "satisfied": {"type": ["boolean", "null"]},
        },
    },
    "node": {
        "type": "object",
        "required": ["name", "installed", "direct"],
        "properties": {
            "name": {"type": "string"},
            "installed": NULLABLE_STRING,
            "direct": {"type": "boolean"},
            "locked": STRINGS,
            "groups": STRINGS,
            "extras": STRINGS,
            "problems": STRINGS,
        },
    },
    "metrics": {
        "type": "object",
        "required": ["identified_apis", "static_apis", "dynamic_apis", "both", "static_only", "dynamic_only", "unresolved_references",
                     "observed_share_of_static", "static_share_of_observed", "resolution_rate"],
        "properties": {
            "identified_apis": {"type": "integer", "minimum": 0},
            "observed_share_of_static": RATIO,
            "static_share_of_observed": RATIO,
            "resolution_rate": RATIO,
        },
    },
    "coverage_api": {
        "type": "object",
        "required": ["api", "class", "static_references", "observed_calls"],
        "properties": {
            "api": {"type": "string"},
            "class": {"enum": ["STATIC_AND_DYNAMIC", "STATIC_ONLY", "DYNAMIC_ONLY"]},
            "static_references": {"type": "integer", "minimum": 0},
            "observed_calls": {"type": "integer", "minimum": 0},
            "locations": {"type": "array", "items": LOCATION},
            "breaking": {"type": "array", "items": {"type": "object", "required": ["id", "code", "certainty"]}},
        },
    },
}


# Added by the CLI to every query answer except summary (which has its own) and export.
FRESHNESS: dict[str, Any] = {"stale": {"type": "boolean"}, "stale_reasons": STRINGS}


def _doc(kind: str, required: list[str], properties: dict[str, Any], description: str) -> dict[str, Any]:
    return {
        "$schema": DIALECT,
        "$id": f"https://github.com/suvammpatra/SAMANTA/schemas/{kind}.json",
        "title": kind,
        "description": description,
        "type": "object",
        "required": ["kind", *required],
        "properties": {"kind": {"const": kind}, **properties},
        "$defs": DEFS,
    }


SCHEMAS: dict[str, dict[str, Any]] = {
    "error": _doc("error", ["error"], {
        "error": {"type": "object", "required": ["code", "message", "hint"],
                  "properties": {"code": {"type": "string"}, "message": {"type": "string"}, "hint": {"type": "string"}}},
    }, "A structured error (exit code 2)."),
    "agent-state": _doc("agent-state", ["schema_version", "samanta_version", "project", "inputs", "engines", "errors", "dependencies",
                                        "findings", "evidence", "graph", "coverage", "notes"], {
        "schema_version": {"const": 1},
        "samanta_version": {"type": "string"},
        "created": {"type": "string"},
        "project": {"type": "object", "required": ["dir", "name"]},
        "inputs": {"type": "object", "required": ["fingerprint", "tapes", "installed"]},
        "engines": {"type": "object", "required": ["surface", "graph", "coverage", "break", "floor"]},
        "timings": {"type": "object"},
        "errors": {"type": "array", "items": {"$ref": "#/$defs/engine_error"}},
        "dependencies": {"type": "object", "additionalProperties": {
            "type": "object", "required": ["installed", "relation", "findings"],
            "properties": {"relation": {"enum": ["direct", "transitive", "undeclared"]}, "findings": {"type": "integer", "minimum": 0}},
        }},
        "findings": {"type": "array", "items": {"$ref": "#/$defs/finding"}},
        "evidence": {"$ref": "#/$defs/evidence_table"},
        "graph": {"type": "object", "required": ["kind", "nodes", "edges"]},
        "coverage": {"type": "object", "required": ["kind", "totals", "dependencies"]},
        "notes": STRINGS,
    }, "Everything 'samanta agent inspect' found, saved in .samanta/agent/state.json."),
    "agent-summary": _doc("agent-summary", ["project", "stale", "stale_reasons", "engines", "findings", "top", "errors"], {
        "stale": {"type": "boolean"},
        "stale_reasons": STRINGS,
        "engines": {"type": "object", "required": ["graph", "coverage", "break", "floor", "tapes"]},
        "findings": {"type": "object", "required": ["total", "by_severity", "by_certainty", "by_engine"]},
        "top": {"type": "array", "items": {"$ref": "#/$defs/brief"}},
        "errors": {"type": "array", "items": {"$ref": "#/$defs/engine_error"}},
    }, "A small overview: counts, the top actionable findings, engine errors, staleness."),
    "agent-findings": _doc("agent-findings", ["total", "offset", "returned", "next_cursor", "findings"], {
        "total": {"type": "integer", "minimum": 0},
        "offset": {"type": "integer", "minimum": 0},
        "returned": {"type": "integer", "minimum": 0},
        "next_cursor": NULLABLE_STRING,
        "findings": {"type": "array", "items": {"anyOf": [{"$ref": "#/$defs/brief"}, {"$ref": "#/$defs/finding"}]}},
        "resolved": {"type": "array", "items": FINDING_ID},
        "evidence": {"$ref": "#/$defs/evidence_table"},
        **FRESHNESS,
    }, "A filtered, paginated page of findings (brief by default)."),
    "agent-finding": _doc("agent-finding", ["finding"], {
        "finding": {"$ref": "#/$defs/finding"},
        "evidence": {"$ref": "#/$defs/evidence_table"},
        **FRESHNESS,
    }, "One finding with its evidence."),
    "agent-dependency": _doc("agent-dependency", ["distribution", "installed", "relation", "required_by", "requires", "paths", "findings"], {
        "distribution": {"type": "string"},
        "installed": NULLABLE_STRING,
        "relation": {"enum": ["direct", "transitive", "undeclared"]},
        "paths": {"type": "array", "items": STRINGS},
        "findings": {"type": "array", "items": {"$ref": "#/$defs/brief"}},
        **FRESHNESS,
    }, "One distribution: how it is required, its usage metrics and findings."),
    "agent-graph": _doc("agent-graph", ["distribution", "node", "requires", "required_by", "dependents", "paths", "edges", "nodes"], {
        "node": {"anyOf": [{"$ref": "#/$defs/node"}, {"type": "null"}]},
        "requires": {"type": "array", "items": {"$ref": "#/$defs/edge"}},
        "required_by": {"type": "array", "items": {"$ref": "#/$defs/edge"}},
        "edges": {"type": "array", "items": {"$ref": "#/$defs/edge"}},
        "nodes": {"type": "array", "items": {"$ref": "#/$defs/node"}},
        "paths": {"type": "array", "items": STRINGS},
        **FRESHNESS,
    }, "The neighbourhood of one distribution in the dependency graph."),
    "agent-coverage": _doc("agent-coverage", ["totals", "dependencies", "limitations"], {
        "dependencies": {"type": "array", "items": {"type": "object", "required": ["distribution", "metrics", "apis", "unresolved"],
                                                    "properties": {"metrics": {"$ref": "#/$defs/metrics"},
                                                                   "apis": {"type": "array", "items": {"$ref": "#/$defs/coverage_api"}}}}},
        "limitations": STRINGS,
        **FRESHNESS,
    }, "Dependency API coverage, filtered."),
    "graph": _doc("graph", ["schema_version", "project", "sources", "stats", "nodes", "edges", "shared", "cycles", "findings", "notes"], {
        "schema_version": {"const": 1},
        "nodes": {"type": "array", "items": {"$ref": "#/$defs/node"}},
        "edges": {"type": "array", "items": {"$ref": "#/$defs/edge"}},
        "cycles": {"type": "array", "items": STRINGS},
        "notes": STRINGS,
    }, "Output of 'samanta graph --format json'."),
    "coverage": _doc("coverage", ["schema_version", "project", "tapes", "totals", "dependencies", "findings", "limitations", "notes"], {
        "schema_version": {"const": 1},
        "totals": {"$ref": "#/$defs/metrics"},
        "dependencies": {"type": "array", "items": {
            "type": "object", "required": ["distribution", "installed_version", "relation", "metrics", "apis"],
            "properties": {"metrics": {"$ref": "#/$defs/metrics"}, "apis": {"type": "array", "items": {"$ref": "#/$defs/coverage_api"}},
                           "relation": {"enum": ["direct", "transitive", "undeclared", None]}},
        }},
        "limitations": STRINGS,
    }, "Output of 'samanta coverage --format json'."),
}

_FINDINGS = {"type": "array", "items": {"$ref": "#/$defs/report_finding"}}
_BRIEFS = {"type": "array", "items": {"$ref": "#/$defs/brief"}}
_REPORT = {"schema_version": {"const": 1}, "samanta_version": {"type": "string"}, "findings": _FINDINGS, "notes": STRINGS}

SCHEMAS.update({
    "security": _doc("security", ["schema_version", "project", "store", "offline", "summary", "packages", "findings", "limitations", "notes"], {
        **_REPORT,
        "summary": {"type": "object", "required": ["packages_checked", "packages_without_data", "vulnerabilities", "by_exposure"]},
        "packages": {"type": "array", "items": {"type": "object", "required": ["distribution", "version", "source", "fetched", "advisories", "vulnerable"]}},
        "limitations": STRINGS,
    }, "Output of 'samanta security --format json'."),
    "change-map": _doc("change-map", ["schema_version", "distribution", "from", "to", "summary", "changes", "metadata", "files", "timeline", "findings"], {
        **_REPORT,
        "changes": {"type": "array", "items": {"type": "object", "required": ["api", "kind", "breaking", "determination"],
                                               "properties": {"breaking": {"type": "boolean"}, "locations": {"type": "array", "items": LOCATION},
                                                              "determination": {"enum": ["confirmed", "stepwise", "undetermined"]}}}},
        "metadata": {"type": "array", "items": {"type": "object", "required": ["kind", "name", "old", "new"]}},
        "files": {"type": "object", "additionalProperties": STRINGS, "description": "file -> the changed APIs it uses"},
        "timeline": {"type": "object", "additionalProperties": STRINGS},
    }, "Output of 'samanta changes --format json'."),
    "regression": _doc("regression", ["schema_version", "baseline", "candidate", "mode", "summary", "package_changes", "findings", "limitations"], {
        **_REPORT,
        "summary": {"type": "object", "required": ["calls_compared", "matched", "not_compared", "regressions", "explained", "unexplained"]},
        "limitations": STRINGS,
    }, "Output of 'samanta regression --format json'."),
    "ecosystem": _doc("ecosystem", ["schema_version", "project", "concentration", "shared", "activity", "targets", "findings", "limitations"], {
        **_REPORT,
        "activity": {"type": "array", "items": {"type": "object", "required": ["distribution", "releases", "latest", "source"]}},
        "targets": {"type": "array", "items": {"type": "object", "required": ["distribution", "version", "blocked_by", "declared_excludes"]}},
        "limitations": STRINGS,
    }, "Output of 'samanta ecosystem --format json'."),
    "predict": _doc("predict", ["schema_version", "distribution", "from", "to", "estimates", "findings", "disclaimer"], {
        **_REPORT,
        "findings": {"type": "array", "items": {"allOf": [{"$ref": "#/$defs/report_finding"}, {"properties": {"certainty": {"const": "estimate"}}}]}},
        "disclaimer": {"type": "string"},
    }, "Output of 'samanta predict --format json': every finding is an estimate."),
    "risk": _doc("risk", ["schema_version", "model", "policy", "project", "dependencies"], {
        **_REPORT,
        "model": {"type": "string"},
        "policy": {"type": "object", "required": ["name", "thresholds"]},
        "project": {"type": "object", "required": ["band", "score", "driven_by", "explanation"]},
        "dependencies": {"type": "array", "items": {"$ref": "#/$defs/risk_dependency"}},
    }, "Output of 'samanta risk --format json'."),
    "advice": _doc("advice", ["schema_version", "policy", "python", "levels", "advice", "findings", "disclaimer"], {
        **_REPORT,
        "levels": {"const": ["resolvable", "api-compatible", "replayed"]},
        "advice": {"type": "array", "items": {"type": "object", "required": ["distribution", "installed", "recommended", "rejected", "reasons", "unresolved"],
                                              "properties": {"recommended": {"anyOf": [{"type": "null"}, {"type": "object", "required": ["version", "level"],
                                                  "properties": {"level": {"enum": ["resolvable", "api-compatible", "replayed", None]}}}]}}}},
        "disclaimer": {"type": "string"},
    }, "Output of 'samanta advise --format json'. No level means 'safe'; 'tested' is never set."),
    "fix-plan": _doc("fix-plan", ["schema_version", "id", "created", "summary", "fixes", "manual", "hashes", "applied"], {
        "schema_version": {"const": 1},
        "id": {"type": "string", "pattern": "^[0-9a-f]{12}$"},
        "fixes": {"type": "array", "items": {"type": "object", "required": ["id", "kind", "title", "explanation", "status", "files", "edits"],
                                             "properties": {"kind": {"enum": ["constraint", "rename"]}, "status": {"enum": ["proposed", "conflict"]}}}},
        "manual": {"type": "array", "items": {"type": "object", "required": ["subject", "reason"]}},
        "applied": {"const": False},
    }, "Output of 'samanta fix --format json' (also .samanta/fixes/<id>/plan.json). A plan never changes files by itself."),
    "upgrade": _doc("upgrade", ["schema_version", "distribution", "installed", "target", "verification_level", "risk", "stages", "summary", "findings",
                                "fix_plan", "disclaimer"], {
        **_REPORT,
        "verification_level": {"enum": ["resolvable", "api-compatible", "replayed", None]},
        "risk": {"anyOf": [{"type": "null"}, {"$ref": "#/$defs/risk_dependency"}]},
        "stages": {"type": "object"},
        "disclaimer": {"type": "string"},
    }, "Output of 'samanta upgrade --format json'."),
    "agent-risk": _doc("agent-risk", ["model", "policy"], {
        "project": {"type": "object"},
        "dependencies": {"type": "array"},
        "dependency": {"$ref": "#/$defs/risk_dependency"},
        "factor_findings": _BRIEFS, "unknown": _BRIEFS, "predictions": _BRIEFS,
        "evidence": {"$ref": "#/$defs/evidence_table"},
        **FRESHNESS,
    }, "The project's risk, or one dependency's with the findings behind every factor."),
    "agent-advice": _doc("agent-advice", ["policy", "python", "disclaimer", "advice"], {"notes": STRINGS, **FRESHNESS},
                         "ADVISOR's recommendations (a list), or one dependency's full advice (an object)."),
    "agent-security": _doc("agent-security", ["summary", "store", "packages", "findings", "limitations"], {
        "findings": _BRIEFS, "limitations": STRINGS, **FRESHNESS}, "Known vulnerabilities, brief, with exposure and remediation."),
    "agent-fixes": _doc("agent-fixes", ["id", "summary", "fixes", "manual", "apply"], {"apply": {"type": "string"}, **FRESHNESS},
                        "The saved fix plan in short; the diff is in .samanta/fixes/<id>/changes.patch."),
    "agent-changes": _doc("agent-changes", ["distribution", "from", "to", "summary", "total", "changes", "next_cursor"], {
        "total": {"type": "integer", "minimum": 0}, "next_cursor": NULLABLE_STRING, **FRESHNESS}, "A page of one upgrade's CHANGE-MAP."),
    "agent-regression": _doc("agent-regression", ["baseline", "candidate", "summary", "findings"], {"findings": _BRIEFS, **FRESHNESS},
                             "Behaviour regressions between two recordings."),
    "agent-ecosystem": _doc("agent-ecosystem", ["findings", "limitations"], {"findings": _BRIEFS, **FRESHNESS},
                            "Concentration, activity and target constraints."),
    "agent-predict": _doc("agent-predict", ["distribution", "from", "to", "disclaimer", "estimates"], {"estimates": _BRIEFS, **FRESHNESS},
                          "Estimates for one upgrade."),
    "agent-file": _doc("agent-file", ["file", "findings", "apis", "unresolved"], {"findings": _BRIEFS, **FRESHNESS},
                       "Everything known about one source file."),
})

KINDS = tuple(sorted(SCHEMAS))

_TYPES: dict[str, Any] = {
    "object": dict, "array": list, "string": str, "boolean": bool, "null": type(None),
    "integer": int, "number": (int, float),
}


def schema(kind: str) -> dict[str, Any]:
    try:
        return SCHEMAS[kind]
    except KeyError:
        raise KeyError(f"no schema for {kind!r}; known: {', '.join(KINDS)}") from None


def _is(value: Any, name: str) -> bool:
    if name in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, _TYPES[name])


def validate(instance: Any, schema_doc: dict[str, Any]) -> list[str]:
    """Problems with ``instance`` (empty when it conforms). Paths use ``/`` like JSON Pointer."""
    errors: list[str] = []
    _check(instance, schema_doc, schema_doc, "", errors)
    return errors


def _check(value: Any, node: dict[str, Any], root: dict[str, Any], path: str, errors: list[str]) -> None:
    if "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/$defs/"):
            raise ValueError(f"unsupported $ref {ref!r}")
        _check(value, root["$defs"][ref[len("#/$defs/"):]], root, path, errors)
        return
    where = path or "/"
    for option in node.get("allOf", []):
        _check(value, option, root, path, errors)
    if "anyOf" in node:
        if not any(not _collect(value, option, root, path) for option in node["anyOf"]):
            errors.append(f"{where}: matches none of the allowed forms")
        return
    if "const" in node and value != node["const"]:
        errors.append(f"{where}: expected {node['const']!r}, got {value!r}")
    if "enum" in node and value not in node["enum"]:
        errors.append(f"{where}: {value!r} is not one of {node['enum']}")
    if "type" in node:
        names = node["type"] if isinstance(node["type"], list) else [node["type"]]
        if not any(_is(value, n) for n in names):
            errors.append(f"{where}: expected {'/'.join(names)}, got {type(value).__name__}")
            return
    if "minimum" in node and isinstance(value, (int, float)) and not isinstance(value, bool) and value < node["minimum"]:
        errors.append(f"{where}: {value} is below the minimum {node['minimum']}")
    if "pattern" in node and isinstance(value, str) and not re.fullmatch(node["pattern"], value):
        errors.append(f"{where}: {value!r} does not match {node['pattern']!r}")
    if isinstance(value, dict):
        for key in node.get("required", []):
            if key not in value:
                errors.append(f"{where}: missing {key!r}")
        properties = node.get("properties", {})
        extra = node.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                _check(item, properties[key], root, f"{path}/{key}", errors)
            elif extra is False:
                errors.append(f"{where}: unexpected property {key!r}")
            elif isinstance(extra, dict):
                _check(item, extra, root, f"{path}/{key}", errors)
    if isinstance(value, list) and "items" in node:
        for index, item in enumerate(value):
            _check(item, node["items"], root, f"{path}/{index}", errors)


def _collect(value: Any, node: dict[str, Any], root: dict[str, Any], path: str) -> list[str]:
    errors: list[str] = []
    _check(value, node, root, path, errors)
    return errors


__all__ = ["KINDS", "SCHEMAS", "schema", "validate"]
