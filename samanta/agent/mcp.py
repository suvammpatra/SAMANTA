"""A Model Context Protocol (MCP) server over stdio for the agent queries. Standard library only.

Transport: newline-delimited JSON-RPC 2.0 on stdin/stdout (the MCP stdio
transport); logs go to stderr. Methods: ``initialize``, ``ping``,
``tools/list``, ``tools/call`` and the ``notifications/*`` the client sends.

Every tool is a read-only query over the saved agent state
(``.samanta/agent/state.json``), the same functions as ``samanta agent``.
The one tool that runs the engines, ``samanta_inspect``, is offered only
when the server is started with ``allow_inspect=True`` (``samanta mcp
--allow-inspect``); it writes only the agent state and, unless
``offline``, reads release data and advisories from the network. No tool
modifies project files, installs anything or applies fixes.

Responses are capped (``max_bytes``, default 64 KiB): a larger answer is an
error telling the client to filter or paginate, never a truncated document.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from samanta.agent import query
from samanta.agent.state import AgentError, load_state, staleness

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_MAX_BYTES = 64 * 1024
MAX_REQUEST_BYTES = 1024 * 1024
# Arrays and objects nested deeper than this are a parse error. MCP messages are a few levels deep.
# The limit is explicit because the decoder's own limit varies: before 3.14 it is the recursion
# limit; from 3.14 it is the C stack, so the same message can decode on one platform or build and
# fail on another.
MAX_NESTING_DEPTH = 64

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603

_STR = {"type": "string"}
_DIST = {"type": "string", "description": "distribution name, e.g. requests"}


def _schema(properties: dict[str, Any] | None = None, required: tuple[str, ...] = ()) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        out["required"] = list(required)
    return out


#: name -> (description, input schema, handler(state, arguments, project_dir)).
TOOLS: dict[str, tuple[str, dict[str, Any], Callable[..., Any]]] = {
    "samanta_summary": (
        "Counts, the top findings, engine results and errors of the saved analysis, and whether it is stale. Start here (a few KB at most: counts and the top five findings).",
        _schema(), lambda s, a, p: query.summary(s)),
    "samanta_findings": (
        "A page of brief findings, filtered. Use next_cursor for the next page; samanta_show for one finding's evidence.",
        _schema({"dependency": _DIST, "file": {"type": "string", "description": "project-relative path"}, "engine": {"type": "string", "enum": list(query.ENGINES)},
                 "code": _STR, "certainty": {"type": "string", "enum": ["confirmed", "possible", "unknown", "estimate"]},
                 "min_severity": {"type": "string", "enum": ["info", "low", "medium", "high"]},
                 "limit": {"type": "integer", "minimum": 1, "maximum": query.MAX_LIMIT}, "cursor": _STR, "evidence": {"type": "boolean"}}),
        lambda s, a, p: query.findings(s, **a)),
    "samanta_show": (
        "One finding (id or a unique prefix of 4+ characters) with its full record and evidence.",
        _schema({"id": _STR, "evidence": {"type": "boolean"}}, ("id",)), lambda s, a, p: query.show(s, a["id"], evidence=a.get("evidence", True))),
    "samanta_dependency": (
        "One distribution: how it is required, its coverage, BREAK and FLOOR results and its findings.",
        _schema({"name": _DIST}, ("name",)), lambda s, a, p: query.dependency(s, a["name"])),
    "samanta_graph": (
        "The dependency-graph neighbourhood of one distribution (requires / required by, paths from the project).",
        _schema({"name": _DIST, "depth": {"type": "integer", "minimum": 0, "maximum": 10}}, ("name",)),
        lambda s, a, p: query.graph(s, a["name"], depth=a.get("depth", 1))),
    "samanta_coverage": (
        "Dependency API coverage: which used APIs were observed at runtime, per dependency, class or file.",
        _schema({"dependency": _DIST, "classification": {"type": "string", "enum": ["STATIC_AND_DYNAMIC", "STATIC_ONLY", "DYNAMIC_ONLY", "UNRESOLVED"]},
                 "file": _STR}),
        lambda s, a, p: query.coverage(s, **a)),
    "samanta_risk": (
        "Upgrade risk: the project's band, or one dependency's score with every factor and the findings behind it (the 'why').",
        _schema({"dependency": _DIST, "evidence": {"type": "boolean"}}), lambda s, a, p: query.risk(s, a.get("dependency"), evidence=a.get("evidence", False))),
    "samanta_advice": (
        "ADVISOR's recommended versions, or one dependency's recommendation, alternatives and rejected candidates with reasons.",
        _schema({"dependency": _DIST}), lambda s, a, p: query.advice(s, a.get("dependency"))),
    "samanta_security": (
        "Known vulnerabilities of installed dependencies with exposure (version-affected, imported, api-referenced, runtime-observed) and fixed versions.",
        _schema({"dependency": _DIST, "exposure": {"type": "string", "enum": ["version-affected", "imported", "api-referenced", "runtime-observed"]}}),
        lambda s, a, p: query.security(s, a.get("dependency"), exposure=a.get("exposure"))),
    "samanta_fixes": (
        "The saved AUTO-FIX plan: fixes (titles, status), manual items, and how to review and apply it (a person applies it, not this tool).",
        _schema(), lambda s, a, p: query.fixes(s)),
    "samanta_changes": (
        "CHANGE-MAP for one upgrade: API and metadata changes touching the project's usage, paginated, optionally for one file.",
        _schema({"dependency": _DIST, "file": _STR, "limit": {"type": "integer", "minimum": 1, "maximum": query.MAX_LIMIT}, "cursor": _STR}, ("dependency",)),
        lambda s, a, p: query.changes(s, a["dependency"], file=a.get("file"), limit=a.get("limit", query.DEFAULT_LIMIT), cursor=a.get("cursor"))),
    "samanta_regression": (
        "Behaviour regressions between two recordings, by dependency, explained or not by API changes.",
        _schema({"dependency": _DIST}), lambda s, a, p: query.regression(s, a.get("dependency"))),
    "samanta_ecosystem": (
        "Dependency concentration, shared dependencies, release activity and the constraints around upgrade targets.",
        _schema({"dependency": _DIST}), lambda s, a, p: query.ecosystem(s, a.get("dependency"))),
    "samanta_predict": (
        "Labelled estimates (never facts) for one upgrade: migration effort, unassessed usage, unverified behaviour.",
        _schema({"dependency": _DIST}, ("dependency",)), lambda s, a, p: query.predict(s, a["dependency"])),
    "samanta_file": (
        "Everything known about one source file: its findings, the dependency APIs it uses and its unresolved references.",
        _schema({"path": {"type": "string", "description": "project-relative path with '/' separators"}}, ("path",)),
        lambda s, a, p: query.file(s, a["path"])),
}

INSPECT_TOOL = (
    "Run the analysis and save the agent state (writes only .samanta/agent/). Reads release data and advisories from the network unless offline. Slow.",
    _schema({"breaks": {"type": "array", "items": _STR, "description": "BREAK targets: DIST, DIST@TO or DIST@FROM..TO"},
             "security": {"type": "boolean"}, "advise": {"type": "boolean"}, "offline": {"type": "boolean"}}),
)


class McpServer:
    """One session. :meth:`handle` takes one decoded message and returns the response (None for notifications)."""

    def __init__(self, project_dir: str | Path, *, allow_inspect: bool = False, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.allow_inspect = allow_inspect
        self.max_bytes = max_bytes
        self.initialized = False

    # -- protocol -------------------------------------------------------------

    def handle(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return _error(message.get("id") if isinstance(message, dict) else None, INVALID_REQUEST, "not a JSON-RPC 2.0 request")
        method, ident = message["method"], message.get("id")
        params = message.get("params", {})
        if params is None:
            params = {}
        if "id" not in message:  # a notification: never answered
            return None
        if not isinstance(params, dict):
            return _error(ident, INVALID_PARAMS, "params must be an object")
        if method == "initialize":
            self.initialized = True
            requested = params.get("protocolVersion")
            return _result(ident, {
                "protocolVersion": requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "samanta", "version": _version()},
                "instructions": "Read-only dependency intelligence for this project. Call samanta_summary first; "
                                "drill down with samanta_findings / samanta_show. Findings carry certainty: confirmed, possible, unknown, estimate.",
            })
        if method == "ping":
            return _result(ident, {})
        if method == "tools/list":
            return _result(ident, {"tools": self._tool_list()})
        if method == "tools/call":
            return self._call(ident, params)
        return _error(ident, METHOD_NOT_FOUND, f"unknown method {method!r}")

    def _tool_list(self) -> list[dict[str, Any]]:
        tools = [{"name": name, "description": desc, "inputSchema": schema, "annotations": {"readOnlyHint": True, "openWorldHint": False}}
                 for name, (desc, schema, _) in TOOLS.items()]
        if self.allow_inspect:
            tools.append({"name": "samanta_inspect", "description": INSPECT_TOOL[0], "inputSchema": INSPECT_TOOL[1],
                          "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True}})
        return tools

    def _call(self, ident: Any, params: dict[str, Any]) -> dict[str, Any]:
        name, arguments = params.get("name"), params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _error(ident, INVALID_PARAMS, "arguments must be an object")
        if name == "samanta_inspect" and self.allow_inspect:
            schema, handler = INSPECT_TOOL[1], None
        elif name in TOOLS:
            _, schema, handler = TOOLS[name]
        else:
            return _error(ident, INVALID_PARAMS, f"unknown tool {name!r}")
        problem = _check_arguments(arguments, schema)
        if problem:
            return _tool_result(ident, {"kind": "error", "error": {"code": "invalid-argument", "message": problem, "hint": ""}}, error=True)
        try:
            if handler is None:
                data = self._inspect(arguments)
            else:
                state = load_state(self.project_dir)
                data = handler(state, arguments, self.project_dir)
                if name != "samanta_summary":
                    reasons = staleness(state)
                    data = data | {"stale": bool(reasons), **({"stale_reasons": reasons} if reasons else {})}
        except AgentError as exc:
            return _tool_result(ident, exc.to_dict(), error=True)
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=True)
        if len(text) > self.max_bytes:
            return _tool_result(ident, {"kind": "error", "error": {
                "code": "response-too-large", "message": f"the answer is {len(text)} bytes, over the {self.max_bytes}-byte limit",
                "hint": ("filter (dependency, file, engine, code, min_severity) or lower limit and page with cursor"
                         if any(k in schema.get("properties", {}) for k in ("limit", "dependency", "file"))
                         else "this tool takes no filter: restart the server with a larger --max-bytes")}}, error=True)
        return _tool_result(ident, data, text=text)

    def _inspect(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from samanta.agent.state import inspect_project, save_state

        try:
            previous = load_state(self.project_dir)
        except AgentError:
            previous = None
        state = inspect_project(self.project_dir, breaks=arguments.get("breaks", []), security=bool(arguments.get("security")),
                                advise=bool(arguments.get("advise")), offline=bool(arguments.get("offline")), previous=previous)
        path = save_state(state, self.project_dir)
        return query.summary(state, check_stale=False) | {"state": str(path)}

    # -- stdio loop -------------------------------------------------------------

    def serve(self, stdin: IO[str], stdout: IO[str], log: IO[str] | None = None) -> None:
        """Read newline-delimited JSON-RPC from ``stdin`` until EOF; write one line per response.

        A line is read at most ``MAX_REQUEST_BYTES`` characters at a time, so an
        oversized message is answered with an error and skipped without being
        held in memory.
        """
        while True:
            line = stdin.readline(MAX_REQUEST_BYTES + 1)
            if not line:
                break
            oversized = len(line.rstrip("\r\n")) > MAX_REQUEST_BYTES
            if oversized and not line.endswith("\n"):
                while (rest := stdin.readline(MAX_REQUEST_BYTES)) and not rest.endswith("\n"):
                    pass  # discard the remainder of the oversized line
            if not oversized and not line.strip():
                continue
            if oversized:
                response: Any = _error(None, INVALID_REQUEST, f"message longer than {MAX_REQUEST_BYTES} characters")
            else:
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError) as exc:
                    response = _error(None, PARSE_ERROR, f"invalid JSON: {exc.__class__.__name__}: {exc}"[:300])
                else:
                    if _nesting_exceeds(message, MAX_NESTING_DEPTH):
                        response = _error(None, PARSE_ERROR, f"invalid JSON: nested more than {MAX_NESTING_DEPTH} levels deep")
                    elif isinstance(message, list):
                        response = _error(None, INVALID_REQUEST, "batches are not supported")
                    else:
                        try:
                            response = self.handle(message)
                        except Exception as exc:  # noqa: BLE001 - one bad request must not end the session; reported, not hidden
                            if log is not None:
                                print(f"samanta mcp: internal error: {exc!r}", file=log)
                            response = _error(message.get("id") if isinstance(message, dict) else None, INTERNAL_ERROR, f"internal error: {exc}")
            if response is not None:
                stdout.write(json.dumps(response, separators=(",", ":"), ensure_ascii=True) + "\n")
                stdout.flush()


def _nesting_exceeds(value: Any, limit: int) -> bool:
    """Whether arrays and objects in ``value`` nest more than ``limit`` levels (the outermost is level 1).

    Iterative, so a value that the decoder managed to build however deep cannot exhaust the stack here.
    """
    pending = [(value, 1)]
    while pending:
        item, depth = pending.pop()
        if isinstance(item, dict):
            children: Any = item.values()
        elif isinstance(item, list):
            children = item
        else:
            continue
        if depth > limit:
            return True
        pending.extend((child, depth + 1) for child in children)
    return False


def _check_arguments(arguments: dict[str, Any], schema: dict[str, Any]) -> str | None:
    """A small validator for the flat schemas above (types, enums, ranges, required, no unknown keys)."""
    props = schema["properties"]
    for key in schema.get("required", []):
        if key not in arguments:
            return f"missing argument {key!r}"
    for key, value in arguments.items():
        spec = props.get(key)
        if spec is None:
            return f"unknown argument {key!r} (known: {', '.join(props) or 'none'})"
        kind = spec["type"]
        ok = {"string": isinstance(value, str), "boolean": isinstance(value, bool),
              "integer": isinstance(value, int) and not isinstance(value, bool),
              "array": isinstance(value, list) and all(isinstance(v, str) for v in value)}[kind]
        if not ok:
            return f"argument {key!r} must be {kind}"
        if "enum" in spec and value not in spec["enum"]:
            return f"argument {key!r} must be one of: {', '.join(spec['enum'])}"
        if kind == "integer" and not spec.get("minimum", value) <= value <= spec.get("maximum", value):
            return f"argument {key!r} must be between {spec.get('minimum')} and {spec.get('maximum')}"
    return None


def _version() -> str:
    from samanta import __version__

    return __version__


def _result(ident: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def _error(ident: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


def _tool_result(ident: Any, data: dict[str, Any], *, error: bool = False, text: str | None = None) -> dict[str, Any]:
    text = text if text is not None else json.dumps(data, separators=(",", ":"), ensure_ascii=True)
    return _result(ident, {"content": [{"type": "text", "text": text}], "structuredContent": data, "isError": error})


def serve_stdio(project_dir: str | Path, *, allow_inspect: bool = False, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
    server = McpServer(project_dir, allow_inspect=allow_inspect, max_bytes=max_bytes)
    stdin = open(sys.stdin.fileno(), encoding="utf-8", newline="\n", closefd=False)  # noqa: SIM115 - wraps the process's stdin
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", newline="\n", closefd=False)  # noqa: SIM115
    server.serve(stdin, stdout, sys.stderr)


__all__ = ["DEFAULT_MAX_BYTES", "TOOLS", "McpServer", "serve_stdio"]
