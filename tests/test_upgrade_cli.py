"""The upgrade-intelligence commands, the agent integration, the MCP server and REGRESSION end to end."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import upgrade_fixture as uf
from samanta.cli import main
from samanta.schemas import KINDS, schema, validate
from samanta.storage.tape import Tape

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network access in an offline test")

    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture
def env(tmp_path, make_dist, monkeypatch):
    paths = uf.build(tmp_path, make_dist)
    monkeypatch.chdir(paths["project"])
    paths["W"] = ["--find-links", str(paths["wheels"]), "--cache-dir", str(paths["cache"])]
    paths["A"] = ["--import-advisories", str(paths["advisories"])]
    return paths


def run_json(capsys, *argv):
    code = main([*argv, "--format", "json"])
    out = capsys.readouterr().out
    return code, json.loads(out)


def ok(kind, data):
    problems = validate(data, schema(kind))
    assert problems == [], problems[:5]


# ---------------------------------------------------------------------------
# Commands: JSON validates, text renders, exit codes follow --fail-on
# ---------------------------------------------------------------------------

def test_security_command(env, capsys):
    code, data = run_json(capsys, "security", "--offline", "--cache-dir", str(env["cache"]), *env["A"])
    assert code == 1 and data["summary"]["vulnerabilities"] == 1
    ok("security", data)
    assert main(["security", "--offline", "--cache-dir", str(env["cache"]), "--fail-on", "runtime-observed"]) == 0
    text = capsys.readouterr().out
    assert "PYSEC-2099-1" in text and "remediation: upgrade to >=2.0" in text and "not exploitability" in text


def test_security_import_errors_are_usage_errors(env, capsys):
    assert main(["security", "--offline", "--cache-dir", str(env["cache"]), "--import-advisories", str(env["project"] / "missing.json")]) == 2
    assert "advisories:" in capsys.readouterr().err


def test_changes_command(env, capsys):
    code, data = run_json(capsys, "changes", "toolkit", "--from", "1.0", "--to", "2.0", *env["W"])
    assert code == 0
    ok("change-map", data)
    assert data["files"] == {"app.py": ["toolkit.fetch", "toolkit.old_name"]}
    assert main(["changes", "toolkit", "--from", "1.0", "--to", "2.0", "--fail-on", "breaking", *env["W"]]) == 1
    capsys.readouterr()
    code, data = run_json(capsys, "changes", "toolkit", "--from", "1.0", "--to", "2.0", "--file", "other.py", *env["W"])
    assert data["changes"] == []
    assert main(["changes", "toolkit", "--to", "7.0", *env["W"]]) == 2


def test_ecosystem_command(env, capsys):
    code, data = run_json(capsys, "ecosystem", "--target", "toolkit==3.0", *env["W"])
    ok("ecosystem", data)
    assert code == 0 and any(f["code"] == "python-incompatible" for f in data["findings"])
    assert main(["ecosystem", "--target", "toolkit==3.0", "--fail-on", "blocked", *env["W"]]) == 1
    assert main(["ecosystem", "--target", "nonsense"]) == 2
    capsys.readouterr()
    assert main(["ecosystem", "--no-activity"]) == 0  # graph only: no release source needed


def test_predict_command(env, capsys):
    code, data = run_json(capsys, "predict", "toolkit", "--to", "2.0", "--history", "2", *env["W"])
    ok("predict", data)
    assert all(f["certainty"] == "estimate" for f in data["findings"])
    assert main(["predict", "toolkit", "--to", "2.0", "--history", "99", *env["W"]]) == 2


def test_risk_command_and_comparison(env, capsys, tmp_path):
    code, data = run_json(capsys, "risk", "toolkit", "--to", "2.0", "--offline", *env["W"], *env["A"])
    ok("risk", data)
    assert data["dependencies"][0]["band"] == "MEDIUM" and data["upgrade"]["to"] == "2.0"
    # Regression: the factors cited finding ids the document did not contain.
    present = {f["id"] for f in data["findings"]}
    dep = data["dependencies"][0]
    assert {i for f in dep["factors"] for i in f["findings"]} <= present and set(dep["current_vulnerabilities"]) <= present
    saved = tmp_path / "risk.json"
    saved.write_text(json.dumps(data), encoding="utf-8")
    code, again = run_json(capsys, "risk", "toolkit", "--to", "2.0", "--offline", "--policy", "strict", "--compare", str(saved), *env["W"], *env["A"])
    assert again["comparison"]["comparable"] is False  # another policy: the scores are not comparable
    assert main(["risk", "toolkit", "--to", "2.0", "--offline", "--fail-on", "medium", *env["W"], *env["A"]]) == 1
    assert main(["risk", "toolkit", "--policy", "nope", *env["W"]]) == 2
    assert main(["risk"]) == 2  # no saved agent state


def test_risk_policy_from_configuration(env, capsys):
    (env["project"] / "policy.json").write_text(json.dumps({"name": "team", "thresholds": {"medium": 5, "high": 10}}), encoding="utf-8")
    (env["project"] / "samanta.toml").write_text('[samanta]\npackages = ["toolkit"]\nrisk_policy = "policy.json"\n', encoding="utf-8")
    code, data = run_json(capsys, "risk", "toolkit", "--to", "2.0", "--offline", "--no-security", *env["W"])
    assert data["policy"]["name"] == "team" and data["dependencies"][0]["band"] == "HIGH"


def test_advise_command(env, capsys):
    code, data = run_json(capsys, "advise", "toolkit", "--offline", *env["W"], *env["A"])
    ok("advice", data)
    assert data["advice"][0]["recommended"]["version"] == "2.0"
    assert main(["advise", "--evaluate", "0", *env["W"]]) == 2


def test_fix_plan_apply_and_restore(env, capsys):
    original = (env["project"] / "app.py").read_bytes()
    code, data = run_json(capsys, "fix", "toolkit", "--to", "2.0", "--validate", *env["W"])
    ok("fix-plan", data)
    assert data["saved"] and data["summary"]["applicable"] == 2
    assert (env["project"] / "app.py").read_bytes() == original  # planning never edits
    plan_id = data["id"]
    # Not confirmed (stdin is not a terminal and no --yes): nothing changes.
    assert main(["fix", "--apply", plan_id]) == 2
    assert (env["project"] / "app.py").read_bytes() == original
    rename = next(f["id"] for f in data["fixes"] if f["kind"] == "rename")
    capsys.readouterr()
    assert main(["fix", "--apply", plan_id, "--only", rename, "--yes"]) == 0
    preview = capsys.readouterr().err
    assert "app.py" in preview and "pyproject.toml" not in preview  # Regression: --only showed every fix's diff
    assert b"new_name" in (env["project"] / "app.py").read_bytes()
    code, listing = run_json(capsys, "fix", "--list")
    assert any(p["id"] == plan_id and p["applied"] for p in listing["plans"])
    # Regression: --show and a second --apply recomputed the diff and failed with "the text to replace is not where ...".
    code, shown = run_json(capsys, "fix", "--show", plan_id)
    assert code == 0 and shown["applied"] is True and "+" in shown["diff"] and "new_name" in shown["diff"]
    assert main(["fix", "--show", plan_id]) == 0
    text = capsys.readouterr().out
    assert "is applied" in text and "Nothing was changed" not in text  # Regression: an applied plan said both
    assert main(["fix", "--apply", plan_id, "--yes"]) == 2
    assert "already applied" in capsys.readouterr().err
    assert main(["fix", "--restore", plan_id, "--yes"]) == 0
    assert (env["project"] / "app.py").read_bytes() == original
    assert main(["fix", "--show", plan_id]) == 0
    assert main(["fix", "--show", "../../etc"]) == 2
    assert main(["fix"]) == 2  # no action chosen
    capsys.readouterr()
    for misplaced in (["--list", "--only", "abc"], ["--list", "--force"], ["--show", plan_id, "--yes"], ["--restore", plan_id, "--validate"]):
        assert main(["fix", *misplaced]) == 2, misplaced  # Regression: silently ignored before
        assert "not used by this action" in capsys.readouterr().err


def test_upgrade_command(env, capsys):
    code, data = run_json(capsys, "upgrade", "toolkit", "--offline", "--changes", *env["W"], *env["A"])
    ok("upgrade", data)
    assert data["target"] == "2.0" and data["verification_level"] == "resolvable"
    assert (env["project"] / ".samanta" / "fixes" / data["fix_plan"]["id"] / "changes.patch").is_file()
    assert main(["upgrade", "toolkit", "--to", "2.0", "--offline", "--fail-on", "medium", *env["W"], *env["A"]]) == 1
    assert main(["upgrade", "toolkit", "--baseline", "x", *env["W"]]) == 2
    capsys.readouterr()
    text_code = main(["upgrade", "toolkit", "--to", "2.0", "--offline", "--no-fixes", *env["W"], *env["A"]])
    out = capsys.readouterr().out
    assert text_code == 0 and "Verification level: resolvable" in out and "AUTO-FIX" not in out


def test_every_new_command_has_help(capsys):
    for command in ("security", "changes", "regression", "ecosystem", "predict", "risk", "advise", "fix", "upgrade", "mcp"):
        with pytest.raises(SystemExit) as exit_info:
            main([command, "--help"])
        assert exit_info.value.code == 0
        assert "usage: samanta" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# The agent: one inspection, compact queries for every engine
# ---------------------------------------------------------------------------

@pytest.fixture
def inspected(env, capsys):
    code = main(["agent", "inspect", "--break", "toolkit@2.0", "--security", "--advise", "--changes", "--fixes", "--activity", "--offline",
                 *env["W"], *env["A"]])
    assert code == 0
    capsys.readouterr()
    return env


def agent(capsys, *argv):
    code = main(["agent", *argv])
    return code, json.loads(capsys.readouterr().out)


def test_agent_state_carries_every_engine(inspected, capsys):
    from samanta.agent import load_state

    state = load_state(inspected["project"])
    ok("agent-state", json.loads(json.dumps(state)))
    for key in ("security", "ecosystem", "changes", "predict", "advice", "fixes", "risk"):
        assert state[key] is not None, key
    engines = {r["engine"] for r in state["findings"]}
    assert {"break", "security", "ecosystem", "change-map", "predict", "advisor", "risk"} <= engines
    code, summary = agent(capsys, "summary")
    ok("agent-summary", summary)
    assert summary["engines"]["risk"]["band"] == "MEDIUM" and summary["engines"]["advice"] == {"toolkit": "2.0"}


@pytest.mark.parametrize(("argv", "kind"), [
    (("risk",), "agent-risk"), (("risk", "toolkit", "--evidence"), "agent-risk"), (("advice",), "agent-advice"),
    (("advice", "toolkit"), "agent-advice"), (("security",), "agent-security"), (("security", "--exposure", "api-referenced"), "agent-security"),
    (("fixes",), "agent-fixes"), (("changes", "toolkit", "--limit", "1"), "agent-changes"), (("ecosystem",), "agent-ecosystem"),
    (("ecosystem", "toolkit"), "agent-ecosystem"), (("predict", "toolkit"), "agent-predict"), (("file", "app.py"), "agent-file"),
    (("findings", "--engine", "security"), "agent-findings"),
])
def test_agent_queries_validate(inspected, capsys, argv, kind):
    code, data = agent(capsys, *argv)
    assert code == 0, data
    ok(kind, data)
    assert data["stale"] is False


def test_agent_risk_answers_why(inspected, capsys):
    code, data = agent(capsys, "risk", "toolkit", "--evidence")
    factor_ids = {i for f in data["dependency"]["factors"] for i in f["findings"]}
    assert {b["id"] for b in data["factor_findings"]} == factor_ids
    assert data["evidence"] and data["dependency"]["current_vulnerabilities"]
    assert data["dependency"]["score"] == sum(f["points"] for f in data["dependency"]["factors"])


def test_agent_changes_paginate(inspected, capsys):
    code, first = agent(capsys, "changes", "toolkit", "--limit", "1")
    assert first["total"] == 2 and len(first["changes"]) == 1 and first["next_cursor"]
    code, second = agent(capsys, "changes", "toolkit", "--limit", "1", "--cursor", first["next_cursor"])
    assert second["next_cursor"] is None and second["changes"][0]["api"] != first["changes"][0]["api"]
    code, error = agent(capsys, "changes", "toolkit", "--file", "app.py", "--cursor", first["next_cursor"])  # other filters: refused
    assert code == 2 and error["error"]["code"] == "stale-cursor"


@pytest.mark.parametrize(("argv", "error"), [
    (("predict", "nope"), "unknown-dependency"), (("file", "missing.py"), "unknown-file"), (("security", "--exposure", "bogus"), None),
    (("regression",), "not-run"), (("findings", "--engine", "astrology"), "invalid-argument"),
])
def test_agent_query_errors(inspected, capsys, argv, error):
    if error is None:
        with pytest.raises(SystemExit):
            main(["agent", *argv])
        return
    code, data = agent(capsys, *argv)
    assert code == 2 and data["error"]["code"] == error and data["kind"] == "error"
    ok("error", data)


def test_agent_reinspection_reuses_break_and_keeps_predictions(inspected, capsys):
    from samanta.agent import load_state

    # Reuse needs both versions explicit (an implicit FROM is the installed version, which can change);
    # the first run (toolkit@2.0, resolved to 1.1..2.0) is stored under its resolved versions.
    first = load_state(inspected["project"])
    assert main(["agent", "inspect", "--break", "toolkit@1.1..2.0", "--offline", *inspected["W"]]) == 0
    capsys.readouterr()
    second = load_state(inspected["project"])
    assert second["engines"]["break"][0]["reused"] is True
    predicted = lambda s: {r["id"] for r in s["findings"] if r["engine"] == "predict"}  # noqa: E731
    assert predicted(first) == predicted(second)


def test_risk_rescores_the_saved_state_under_another_policy(inspected, capsys):
    code, data = run_json(capsys, "risk", "--policy", "strict")
    assert code == 0 and data["policy"]["name"] == "strict" and data["source"].startswith("agent state")
    ok("risk", data)


# ---------------------------------------------------------------------------
# MCP
# ---------------------------------------------------------------------------

def _mcp(server, method, params=None, ident=1):
    return server.handle({"jsonrpc": "2.0", "id": ident, "method": method, **({"params": params} if params is not None else {})})


def test_mcp_protocol_in_process(inspected):
    from samanta.agent.mcp import McpServer

    server = McpServer(inspected["project"])
    init = _mcp(server, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
    assert init["result"]["protocolVersion"] == "2025-06-18" and init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = {t["name"]: t for t in _mcp(server, "tools/list")["result"]["tools"]}
    assert "samanta_inspect" not in tools and all(t["annotations"]["readOnlyHint"] for t in tools.values())
    summary = _mcp(server, "tools/call", {"name": "samanta_summary", "arguments": {}})["result"]
    assert summary["isError"] is False and summary["structuredContent"]["kind"] == "agent-summary"
    assert json.loads(summary["content"][0]["text"]) == summary["structuredContent"]
    risk = _mcp(server, "tools/call", {"name": "samanta_risk", "arguments": {"dependency": "toolkit"}})["result"]
    assert risk["structuredContent"]["dependency"]["band"] == "MEDIUM"


@pytest.mark.parametrize(("params", "expected"), [
    ({"name": "samanta_nope", "arguments": {}}, -32602),
    ({"name": "samanta_show", "arguments": []}, -32602),
])
def test_mcp_protocol_errors(inspected, params, expected):
    from samanta.agent.mcp import McpServer

    server = McpServer(inspected["project"])
    assert _mcp(server, "tools/call", params)["error"]["code"] == expected
    assert _mcp(server, "no/such/method")["error"]["code"] == -32601
    assert server.handle({"id": 1, "method": "ping"})["error"]["code"] == -32600
    assert server.handle([1, 2])["error"]["code"] == -32600


@pytest.mark.parametrize("arguments", [{}, {"id": 5}, {"id": "abcd", "extra": 1}])
def test_mcp_tool_argument_errors_are_tool_errors(inspected, arguments):
    from samanta.agent.mcp import McpServer

    result = _mcp(McpServer(inspected["project"]), "tools/call", {"name": "samanta_show", "arguments": arguments})["result"]
    assert result["isError"] is True and result["structuredContent"]["error"]["code"] == "invalid-argument"


def test_mcp_caps_response_size_and_reports_missing_state(inspected, tmp_path):
    from samanta.agent.mcp import McpServer

    small = McpServer(inspected["project"], max_bytes=200)
    result = _mcp(small, "tools/call", {"name": "samanta_findings", "arguments": {"limit": 50}})["result"]
    assert result["isError"] and result["structuredContent"]["error"]["code"] == "response-too-large"
    assert "page with cursor" in result["structuredContent"]["error"]["hint"]
    summary = _mcp(small, "tools/call", {"name": "samanta_summary", "arguments": {}})["result"]["structuredContent"]["error"]
    assert summary["code"] == "response-too-large" and "--max-bytes" in summary["hint"]  # no filter to suggest
    assert _mcp(small, "tools/list", [])["error"]["code"] == -32602  # Regression: params [] was treated as {}
    empty = tmp_path / "empty"
    empty.mkdir()
    missing = _mcp(McpServer(empty), "tools/call", {"name": "samanta_summary", "arguments": {}})["result"]
    assert missing["isError"] and missing["structuredContent"]["kind"] == "error"


def test_mcp_never_modifies_the_project(inspected):
    from samanta.agent.mcp import TOOLS, McpServer

    before = {p: p.read_bytes() for p in inspected["project"].rglob("*") if p.is_file()}
    server = McpServer(inspected["project"])
    for name in TOOLS:
        _mcp(server, "tools/call", {"name": name, "arguments": {}})
    after = {p: p.read_bytes() for p in inspected["project"].rglob("*") if p.is_file()}
    assert before == after


def test_mcp_stdio_subprocess(inspected):
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "samanta_findings", "arguments": {"min_severity": "high"}}},
    ]
    stdin = "\n".join(json.dumps(m) for m in messages) + "\n{not json\n"
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=os.pathsep.join(sys.path))
    result = subprocess.run([sys.executable, "-m", "samanta", "mcp", "--project", str(inspected["project"])], input=stdin, capture_output=True,
                            text=True, encoding="utf-8", timeout=60, env=env)
    assert result.returncode == 0, result.stderr
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert [r.get("id") for r in replies] == [1, 2, 3, None]  # the notification is not answered; the bad line is a parse error
    assert replies[0]["result"]["protocolVersion"] == "2024-11-05"
    page = replies[2]["result"]["structuredContent"]
    assert page["kind"] == "agent-findings" and all(f["severity"] == "high" for f in page["findings"])
    assert replies[3]["error"]["code"] == -32700


def test_mcp_survives_oversized_and_deeply_nested_messages(inspected, monkeypatch):
    # Regression: a whole line was read before the size check, and a deeply nested message raised
    # RecursionError past the parse-error handler, ending the session.
    import io

    from samanta.agent import mcp

    monkeypatch.setattr(mcp, "MAX_REQUEST_BYTES", 1000)
    ping = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"})
    nested = "[" * 200_000 + "]" * 200_000
    stdin = io.StringIO("x" * 5000 + "\n" + nested[:999] + "\n" + ping + "\n")
    reads = []
    original = stdin.readline
    stdin.readline = lambda size=-1: reads.append(size) or original(size)
    out = io.StringIO()
    mcp.McpServer(inspected["project"]).serve(stdin, out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r.get("id") for r in replies] == [None, None, 9]
    assert replies[0]["error"]["code"] == -32600 and replies[1]["error"]["code"] == -32700 and replies[2]["result"] == {}
    assert all(0 < size <= 1001 for size in reads)  # never an unbounded read
    deep = io.StringIO("[" * 100_000 + "]" * 100_000 + "\n")
    monkeypatch.setattr(mcp, "MAX_REQUEST_BYTES", 1024 * 1024)
    out = io.StringIO()
    mcp.McpServer(inspected["project"]).serve(deep, out)
    assert json.loads(out.getvalue())["error"]["code"] == -32700


def _serve_lines(project, text):
    import io

    from samanta.agent import mcp

    out = io.StringIO()
    mcp.McpServer(project).serve(io.StringIO(text), out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_mcp_nesting_limit_is_explicit(inspected):
    # Deep nesting is a parse error at a fixed depth, whatever the decoder could handle.
    from samanta.agent.mcp import MAX_NESTING_DEPTH

    def ping(ident, depth):  # the message object (1) + params (1) + nested arrays: `depth` levels in total
        arrays = depth - 2
        return f'{{"jsonrpc":"2.0","id":{ident},"method":"ping","params":{{"a":{"[" * arrays + "]" * arrays}}}}}'

    lines = [ping(1, MAX_NESTING_DEPTH), ping(2, MAX_NESTING_DEPTH + 1), "[" * 65 + "]" * 65, "[]",
             '[{"jsonrpc":"2.0","id":5,"method":"ping"}]', "[[", '{"jsonrpc":"2.0","id":7}', ping(8, 3)]
    replies = _serve_lines(inspected["project"], "\n".join(lines) + "\n")
    assert replies[0] == {"jsonrpc": "2.0", "id": 1, "result": {}}           # at the limit: handled
    assert replies[1]["id"] is None and replies[1]["error"]["code"] == -32700  # one level more: parse error
    assert "nested more than 64 levels" in replies[1]["error"]["message"]
    assert replies[2]["error"]["code"] == -32700                             # a deep array is not a batch
    assert [r["error"]["code"] for r in replies[3:5]] == [-32600, -32600]    # batches stay invalid requests
    assert replies[5]["error"]["code"] == -32700                             # malformed JSON
    assert replies[6]["id"] == 7 and replies[6]["error"]["code"] == -32600    # valid JSON, not a request
    assert replies[7] == {"jsonrpc": "2.0", "id": 8, "result": {}}           # the session continued


def test_mcp_deep_message_is_a_parse_error_when_the_decoder_succeeds(inspected):
    # Regression (CI, Python 3.14 on Ubuntu and macOS): from 3.14 the JSON decoder is limited by the C
    # stack, not the recursion limit, so with a large enough stack a 100,000-level array decoded and
    # was answered as a batch (-32600). A thread with a large stack reproduces that on any platform.
    import threading

    text = "[" * 100_000 + "]" * 100_000 + "\n" + '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
    result = {}
    previous = threading.stack_size(64 * 1024 * 1024)
    try:
        worker = threading.Thread(target=lambda: result.update(replies=_serve_lines(inspected["project"], text)))
        worker.start()
        worker.join()
    finally:
        threading.stack_size(previous)
    replies = result["replies"]
    assert replies[0]["id"] is None and replies[0]["error"]["code"] == -32700
    assert replies[1] == {"jsonrpc": "2.0", "id": 1, "result": {}}


def test_nesting_check_is_iterative():
    from samanta.agent.mcp import _nesting_exceeds

    deep: list = []
    for _ in range(200_000):  # built without recursion; deeper than any recursion limit
        deep = [deep]
    assert _nesting_exceeds(deep, 64)
    flat = {"a": [1, {"b": [2, 3]}], "c": "[[[[[[[[[[[["}
    assert not _nesting_exceeds(flat, 4) and _nesting_exceeds(flat, 3)
    assert not _nesting_exceeds("x", 0) and not _nesting_exceeds([], 1) and _nesting_exceeds([[]], 1)


def test_mcp_inspect_tool_only_when_allowed(inspected):
    from samanta.agent.mcp import McpServer

    allowed = McpServer(inspected["project"], allow_inspect=True)
    names = {t["name"] for t in _mcp(allowed, "tools/list")["result"]["tools"]}
    assert "samanta_inspect" in names
    result = _mcp(allowed, "tools/call", {"name": "samanta_inspect", "arguments": {"offline": True}})["result"]
    assert result["isError"] is False and result["structuredContent"]["kind"] == "agent-summary"
    assert _mcp(McpServer(inspected["project"]), "tools/call", {"name": "samanta_inspect", "arguments": {}})["error"]["code"] == -32602


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

def test_every_new_kind_has_a_schema():
    for kind in ("security", "change-map", "regression", "ecosystem", "predict", "risk", "advice", "fix-plan", "upgrade",
                 "agent-risk", "agent-advice", "agent-security", "agent-fixes", "agent-changes", "agent-regression",
                 "agent-ecosystem", "agent-predict", "agent-file"):
        assert kind in KINDS
        assert schema(kind)["properties"]["kind"] == {"const": kind}


# ---------------------------------------------------------------------------
# REGRESSION
# ---------------------------------------------------------------------------

def _call(i, target, outcome, warnings=()):
    return {"id": i, "parent_id": None, "target": target, "kind": "function", "args": [], "kwargs": {}, "outcome": outcome,
            "warnings": list(warnings)}


def _tape(version, calls, path):
    return Tape(metadata={"packages": {"toolkit": {"distributions": [{"distribution": "toolkit", "version": version}]}}, "limits": {}},
                calls=calls, path=Path(path))


def test_regression_maps_and_explains(env):
    from samanta.analyzers.breaking import analyze_break
    from samanta.upgrade.regression import analyze_regression

    ret = lambda v: {"status": "returned", "value": v}  # noqa: E731
    base = _tape("1.1", [_call(1, "toolkit:fetch", ret("a")), _call(2, "toolkit:old_name", ret(1)), _call(3, "toolkit:stable", ret(2))], "base.json")
    cand = _tape("2.0", [_call(1, "toolkit:fetch", ret("b")),
                         _call(2, "toolkit:old_name", {"status": "raised", "exception": {"class": "AttributeError", "message": "gone"}}),
                         _call(3, "toolkit:stable", ret(2))], "cand.json")
    breaking = analyze_break(env["project"], "toolkit", to_version="2.0", history=uf.history(env), remap=True)
    report = analyze_regression(env["project"], base, candidate=cand, breaks=[breaking])
    by = {(f.code, f.subject): f for f in report.findings}
    raised = by[("exception-changed", "toolkit.old_name")]
    assert raised.severity == "high" and raised.certainty == "confirmed"  # toolkit's version changed between the tapes
    assert raised.data["explanation"] == "explained"  # BREAK reported old_name removed
    returned = by[("return-changed", "toolkit.fetch")]
    assert returned.data["explanation"] == "explained"  # the default change of fetch
    assert report.matched == 1 and report.compared == 3
    ok("regression", report.to_dict())


def test_agent_regression_query_and_behaviour_risk(env):
    from samanta.agent import inspect_project, query

    ret = lambda v: {"status": "returned", "value": v}  # noqa: E731
    base = _tape("1.1", [_call(1, "toolkit:fetch", ret("a")), _call(2, "toolkit:stable", ret(2))], "base.json")
    cand = _tape("2.0", [_call(1, "toolkit:fetch", ret("b")), _call(2, "toolkit:stable", ret(2))], "cand.json")
    state = inspect_project(env["project"], tapes=[], regression=(base, cand), offline=True, find_links=env["wheels"], cache_dir=env["cache"])
    answer = query.regression(state)
    ok("agent-regression", answer)
    assert [(f["code"], f["subject"]) for f in answer["findings"]] == [("return-changed", "toolkit.fetch")]
    assert answer["package_changes"] and query.regression(state, "toolkit")["findings"] == answer["findings"]
    assert query.regression(state, "helperlib")["findings"] == []
    risk = query.risk(state, "toolkit")
    ok("agent-risk", risk)
    assert "behaviour" in risk["dependency"]["assessed"]
    assert any(f["rule"] == "regression:return-changed" for f in risk["dependency"]["factors"])


def test_regression_without_a_version_change_is_possible(env):
    from samanta.upgrade.regression import analyze_regression

    base = _tape("1.1", [_call(1, "toolkit:stable", {"status": "returned", "value": 1})], "a.json")
    cand = _tape("1.1", [_call(1, "toolkit:stable", {"status": "returned", "value": 2})], "b.json")
    (finding,) = analyze_regression(env["project"], base, candidate=cand).findings
    assert finding.certainty == "possible" and finding.data["explanation"] == "unexplained"
    with pytest.raises(ValueError):
        analyze_regression(env["project"], base)


def test_regression_on_the_version_drift_example(tmp_path):
    root = tmp_path / "version_drift"
    shutil.copytree(EXAMPLES / "version_drift", root, ignore=shutil.ignore_patterns(".samanta", "__pycache__"))
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("PYTEST_ADDOPTS", None)

    def samanta(version, *args):
        run_env = dict(env, PYTHONPATH=os.pathsep.join([str(root / version), *sys.path]))
        return subprocess.run([sys.executable, "-m", "samanta", *args], cwd=root, env=run_env, capture_output=True, text=True,
                              encoding="utf-8", timeout=180)

    assert samanta("v1", "record", "--tape", "drift-v1", "--", sys.executable, "app.py").returncode == 0
    assert samanta("v2", "record", "--tape", "drift-v2", "--", sys.executable, "app.py").returncode == 0
    result = samanta("v2", "regression", "drift-v1", "drift-v2", "--format", "json")
    assert result.returncode == 1, result.stderr
    data = json.loads(result.stdout)
    found = {(f["code"], f["subject"].rsplit(".", 1)[-1]): f for f in data["findings"]}
    assert found[("exception-changed", "parse_ratio")]["severity"] == "high"
    assert ("return-changed", "slugify") in found and ("warning-changed", "chunk") in found
    assert data["summary"]["calls_compared"] == 5 and data["summary"]["matched"] == 2
    assert all(f["certainty"] == "confirmed" for f in data["findings"])
    replay = samanta("v2", "regression", "drift-v1", "--replay", "--format", "json")
    assert replay.returncode == 1, replay.stderr
    assert {f["code"] for f in json.loads(replay.stdout)["findings"]} >= {"exception-changed", "return-changed"}
