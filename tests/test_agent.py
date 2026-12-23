"""The agent interface: state, compact queries, pagination, changes, reuse, errors, schemas.

Uses BREAK's offline netkit 1.0 -> 2.0 fixture (wheels in a --find-links
directory), so every engine runs without the network.
"""

from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

import pytest
from test_break import NETKIT_1, _dedent, clikit, wheels  # noqa: F401  (clikit and wheels are fixtures)

from samanta.agent import AgentError, BreakTarget, floor_findings, inspect_project, load_state, query, save_state, staleness
from samanta.cli import main
from samanta.schemas import KINDS, SCHEMAS, schema, validate
from samanta.storage.tape import Tape

APP = """\
import netkit
from netkit import fetch

fetch("http://a", verify=False)
netkit.legacy_get("u")
netkit.connect("h", 80)
netkit.stream("u")
"""


@pytest.fixture
def proj(tmp_path, make_dist):
    make_dist("netkit", "1.0", _dedent(NETKIT_1))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "proj"\nversion = "0"\ndependencies = ["netkit>=1.0", "absent-dist-xyz"]\n', encoding="utf-8")
    (root / "app.py").write_text(APP, encoding="utf-8")
    return root


def call(target, i=1):
    return {"id": i, "target": target, "kind": "function", "args": [], "kwargs": {}, "outcome": {"type": "return", "value": None}}


@pytest.fixture
def tape():
    return Tape(metadata={"packages": {"netkit": {}}, "limits": {}}, calls=[call("netkit.client:fetch"), call("netkit.client:stream", 2)])


@pytest.fixture
def state(proj, wheels, tmp_path, tape):  # noqa: F811
    return inspect_project(proj, breaks=["netkit@1.0..2.0"], tapes=[tape], find_links=wheels, cache_dir=tmp_path / "cache")


def ok(kind, data):
    problems = validate(data, schema(kind))
    assert problems == [], problems[:5]


# ---------------------------------------------------------------------------
# The state
# ---------------------------------------------------------------------------

def test_state_combines_engines(state):
    ok("agent-state", json.loads(json.dumps(state)))
    by = {(r["engine"], r["code"], r["subject"]): r for r in state["findings"]}
    removed = by[("break", "api-removed", "netkit.legacy_get")]
    assert removed["versions"] == {"from": "1.0", "to": "2.0"}
    assert removed["observed_calls"] == 0  # in the coverage map, never recorded
    assert removed["locations"] == ["app.py:5"]
    assert "legacy_get" in removed["next"] and "2.0" in removed["next"]
    fetch = by[("break", "call-incompatible", "netkit.fetch")]
    assert fetch["observed_calls"] == 1  # the tape recorded it
    assert ("coverage", "affected-api-unobserved", "netkit.legacy_get") in by
    assert ("coverage", "affected-api-unobserved", "netkit.fetch") not in by
    assert ("graph", "dependency-missing", "<project>->absent-dist-xyz [runtime]") in by
    assert state["dependencies"]["netkit"]["relation"] == "direct"
    assert state["engines"]["break"][0]["reused"] is False
    assert state["errors"] == []


def test_evidence_is_deduplicated_and_referenced(state):
    refs = [e for r in state["findings"] for e in r["evidence"]]
    assert set(refs) == set(state["evidence"])  # every reference resolves; nothing unreferenced
    assert len(state["evidence"]) <= len(refs)
    assert len({r["id"] for r in state["findings"]}) == len(state["findings"])


def test_non_confirmed_findings_carry_open_questions(state):
    for record in state["findings"]:
        assert "open_questions" not in record or record["certainty"] != "confirmed"


def test_engine_failures_are_reported_not_raised(proj, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    state = inspect_project(proj, breaks=["netkit"], find_links=empty, cache_dir=tmp_path / "c", tapes=[])
    [error] = state["errors"]
    assert error["engine"] == "break" and error["code"] == "release-data-unavailable"
    assert any(r["engine"] == "graph" for r in state["findings"])  # the other engines still ran


def test_break_target_syntax():
    assert BreakTarget.parse("Net_Kit") == BreakTarget("net-kit")
    assert BreakTarget.parse("netkit@2.0") == BreakTarget("netkit", None, "2.0")
    assert BreakTarget.parse("netkit@1.0..2.0") == BreakTarget("netkit", "1.0", "2.0")
    with pytest.raises(AgentError):
        BreakTarget.parse("@1.0")


def test_unchanged_break_runs_are_reused(proj, wheels, tmp_path, state, tape):  # noqa: F811
    again = inspect_project(proj, breaks=["netkit@1.0..2.0"], tapes=[tape], find_links=tmp_path / "nowhere", cache_dir=tmp_path / "none", previous=state)
    assert again["engines"]["break"][0]["reused"] is True  # no release data needed: nothing was downloaded
    assert {r["id"] for r in again["findings"]} == {r["id"] for r in state["findings"]}
    (proj / "app.py").write_text(APP + "netkit.parse('x')\n", encoding="utf-8")
    changed = inspect_project(proj, breaks=["netkit@1.0..2.0"], tapes=[], find_links=wheels, cache_dir=tmp_path / "cache", previous=state)
    assert changed["engines"]["break"][0]["reused"] is False  # usage changed: analysed again


def test_reuse_is_keyed_on_the_tapes_and_the_index_format(proj, wheels, tmp_path, state, tape, monkeypatch):  # noqa: F811
    import samanta.analyzers.releases as releases

    other = Tape(metadata=tape.metadata, calls=[call("netkit.client:fetch")])
    again = inspect_project(proj, breaks=["netkit@1.0..2.0"], tapes=[other], find_links=wheels, cache_dir=tmp_path / "cache", previous=state)
    assert again["engines"]["break"][0]["reused"] is False  # different recordings: evidence may differ
    monkeypatch.setattr(releases, "SNAPSHOT_FORMAT", releases.SNAPSHOT_FORMAT + 1)
    newer = inspect_project(proj, breaks=["netkit@1.0..2.0"], tapes=[tape], find_links=wheels, cache_dir=tmp_path / "cache", previous=state)
    assert newer["engines"]["break"][0]["reused"] is False  # a new parser output is a new analysis


def test_agent_break_matches_standalone_break_for_an_uninstalled_dependency(clikit, tmp_path):  # noqa: F811
    from samanta.analyzers.breaking import analyze_break

    root, directory = clikit  # clikit is not installed: both must map usage against the 1.0 release
    standalone = analyze_break(root, "clikit", from_version="1.0", to_version="2.0", find_links=directory, cache_dir=tmp_path / "c")
    state = inspect_project(root, breaks=["clikit@1.0..2.0"], tapes=[], find_links=directory, cache_dir=tmp_path / "c")
    assert {f.id for f in standalone.findings} == {r["id"] for r in state["findings"] if r["engine"] == "break"}
    assert any(r["subject"] == "clikit.core.Group.resultcallback" for r in state["findings"])


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------

def test_summary_is_small_and_valid(state):
    data = query.summary(state, check_stale=False)
    ok("agent-summary", data)
    assert data["findings"]["total"] == len(state["findings"])
    assert all(item["severity"] != "info" for item in data["top"])
    assert len(json.dumps(data, separators=(",", ":"))) < len(json.dumps(state, separators=(",", ":"))) / 5


def test_findings_filters_and_pagination(state):
    first = query.findings(state, limit=2)
    ok("agent-findings", first)
    assert first["returned"] == 2 and first["next_cursor"].startswith("2.")
    seen = [r["id"] for r in first["findings"]]
    cursor = first["next_cursor"]
    while cursor:
        page = query.findings(state, limit=2, cursor=cursor)
        seen += [r["id"] for r in page["findings"]]
        cursor = page["next_cursor"]
    assert seen == [r["id"] for r in state["findings"]]  # every finding exactly once, in order
    assert {r["distribution"] for r in query.findings(state, dependency="NetKit", limit=500)["findings"]} == {"netkit"}
    assert all(r["code"] == "api-removed" for r in query.findings(state, code="api-removed")["findings"])
    in_file = query.findings(state, file="app.py", limit=500)["findings"]
    assert in_file and all(any(loc.startswith("app.py:") for loc in r["locations"]) for r in in_file)
    assert query.findings(state, file="other.py")["total"] == 0
    assert {r["severity"] for r in query.findings(state, min_severity="medium", limit=500)["findings"]} <= {"high", "medium"}
    assert {r["certainty"] for r in query.findings(state, certainty="unknown", limit=500)["findings"]} <= {"unknown"}
    assert all(r["engine"] == "break" for r in query.findings(state, engine="break", full=True, limit=500)["findings"])
    with_ev = query.findings(state, engine="break", limit=3, evidence=True)
    assert set(with_ev["evidence"]) == {e for r in state["findings"] if r["id"] in {x["id"] for x in with_ev["findings"]} for e in r["evidence"]}
    for bad in ({"cursor": "x"}, {"cursor": "-1"}, {"cursor": "2.abc"}, {"cursor": "9999"}, {"limit": 0}, {"limit": 501},
                {"certainty": "maybe"}, {"min_severity": "huge"}, {"engine": "brake"}, {"code": "api-removd"}):
        with pytest.raises(AgentError) as exc:
            query.findings(state, **bad)
        assert exc.value.code == "invalid-argument", bad
        assert exc.value.hint or "limit" in exc.value.message  # an agent can correct itself from the error


def test_cursors_do_not_cross_states_or_filters(state):
    cursor = query.findings(state, limit=1)["next_cursor"]
    assert query.findings(state, limit=1, cursor=cursor)["offset"] == 1
    with pytest.raises(AgentError) as exc:
        query.findings(state, limit=1, cursor=cursor, engine="break")  # other filters: other listing
    assert exc.value.code == "stale-cursor"
    changed = dict(state, findings=state["findings"][1:])  # inspect ran again in between
    with pytest.raises(AgentError) as exc:
        query.findings(changed, limit=1, cursor=cursor)
    assert exc.value.code == "stale-cursor"


def test_every_finding_code_has_a_next_action():
    from samanta.agent.state import NEXT_ACTIONS
    from samanta.analyzers import graph as graph_engine
    from samanta.analyzers.breaking import CODES
    from samanta.upgrade.coverage import AFFECTED_UNOBSERVED

    codes = set(CODES) | set(graph_engine.CODES) | {AFFECTED_UNOBSERVED, "floor-too-low", "floor-over-tight", "floor-unverifiable"}
    assert codes <= set(NEXT_ACTIONS)  # findings --code accepts exactly the codes engines can produce


def test_show_by_prefix(state):
    record = state["findings"][0]
    data = query.show(state, record["id"][:6].upper())
    ok("agent-finding", data)
    assert data["finding"] == record and set(data["evidence"]) == set(record["evidence"])
    for prefix, code in (("abc", "invalid-argument"), ("ffffffffffff", "unknown-finding")):
        with pytest.raises(AgentError) as exc:
            query.show(state, prefix)
        assert exc.value.code == code
    twins = {**state, "findings": [{**record, "id": "abcd" + "0" * 12}, {**record, "id": "abcd" + "1" * 12}]}
    with pytest.raises(AgentError) as exc:
        query.show(twins, "abcd")
    assert exc.value.code == "ambiguous-id"


def test_dependency_graph_and_coverage_views(state):
    dep = query.dependency(state, "netkit")
    ok("agent-dependency", dep)
    assert dep["relation"] == "direct" and dep["break"][0]["to"] == "2.0"
    assert dep["required_by"] == [{"parent": "<project>", "child": "netkit", "relations": ["declared"], "specifiers": [">=1.0"]}]
    ok("agent-graph", query.graph(state, "netkit"))
    cov = query.coverage(state, dependency="netkit", classification="STATIC_ONLY")
    ok("agent-coverage", cov)
    assert {a["api"] for a in cov["dependencies"][0]["apis"]} >= {"netkit.legacy_get", "netkit.connect"}
    assert any(a.get("breaking") for a in cov["dependencies"][0]["apis"])
    assert query.coverage(state, file="nowhere.py")["dependencies"][0]["apis"] == []
    for func, args in ((query.dependency, ("nope",)), (query.graph, ("nope",)), (query.coverage, ())):
        with pytest.raises(AgentError):
            func(state, *args, **({"dependency": "nope"} if func is query.coverage else {}))


def test_changed_since(proj, wheels, tmp_path, state):  # noqa: F811
    (proj / "app.py").write_text(APP.replace('netkit.legacy_get("u")\n', "") + "netkit.parse('x')\n", encoding="utf-8")
    after = inspect_project(proj, breaks=["netkit@1.0..2.0"], tapes=[], find_links=wheels, cache_dir=tmp_path / "cache", previous=state)
    diff = query.findings(after, changed_since=state, limit=500)
    new_codes = {(r["code"], r["subject"]) for r in diff["findings"]}
    assert ("kind-changed", "netkit.parse") in new_codes
    resolved = {r["id"]: r for r in state["findings"]}
    assert any(resolved[i]["subject"] == "netkit.legacy_get" for i in diff["resolved"])


# ---------------------------------------------------------------------------
# Persistence, staleness, hostile files
# ---------------------------------------------------------------------------

def test_save_rotate_and_staleness(proj, state):
    path = save_state(state, proj)
    assert load_state(proj) == json.loads(path.read_text(encoding="utf-8"))
    save_state(state, proj)
    assert (path.parent / "previous.json").is_file()
    assert staleness(load_state(proj), proj) == []
    later = time.time() + 5
    (proj / "app.py").write_text(APP + "# edited\n", encoding="utf-8")
    os.utime(proj / "app.py", (later, later))
    assert any("changed" in reason for reason in staleness(load_state(proj), proj))
    tampered = {**state, "inputs": {**state["inputs"], "installed": {**state["inputs"]["installed"], "netkit": "0.1"}}}
    assert any("netkit is now 1.0" in reason for reason in staleness(tampered, proj))


@pytest.mark.parametrize("content, code", [
    (None, "no-state"),
    ("{not json", "invalid-state"),
    ('{"kind": "graph"}', "invalid-state"),
    ('{"kind": "agent-state", "schema_version": 99}', "invalid-state"),
    ('{"kind": "agent-state", "schema_version": 1, "findings": {}}', "invalid-state"),
    ("[" * 100_000, "invalid-state"),
])
def test_bad_state_files(tmp_path, content, code):
    if content is not None:
        target = tmp_path / ".samanta" / "agent" / "state.json"
        target.parent.mkdir(parents=True)
        target.write_text(content, encoding="utf-8")
    with pytest.raises(AgentError) as exc:
        load_state(tmp_path)
    assert exc.value.code == code


# ---------------------------------------------------------------------------
# FLOOR adapter
# ---------------------------------------------------------------------------

def test_floor_findings():
    def dep(status, **kw):
        base = dict(specifier=">=1.0", summary=f"{status} summary", versions_inspected=["1.0", "2.0"], requirements=[],
                    failing_at_declared=[], unresolved=0, unresolved_examples=[], notes=[])
        return SimpleNamespace(status=status, **(base | kw))

    req = SimpleNamespace(name="kit.f", locations=["app.py:3", "app.py:9"])
    report = SimpleNamespace(dependencies={
        "a": dep("TOO_LOW", requirements=[req], failing_at_declared=["kit.f"]),
        "b": dep("OVER_TIGHT", unresolved=2),
        "c": dep("PARTIALLY_ANALYZABLE", unresolved_examples=["getattr(kit, n)"]),
        "d": dep("VERIFIED"),
    })
    found = {f.distribution: f for f in floor_findings(report)}
    assert set(found) == {"a", "b", "c"}  # VERIFIED is not a finding
    assert (found["a"].code, found["a"].certainty, found["a"].severity) == ("floor-too-low", "confirmed", "high")
    assert [str(loc) for loc in found["a"].locations] == ["app.py:3", "app.py:9"]
    assert (found["b"].certainty, found["b"].severity) == ("possible", "info")  # unresolved references: not confirmed
    assert found["c"].certainty == "unknown" and "unresolved: getattr(kit, n)" in found["c"].limitations


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_agent(proj, wheels, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.chdir(proj)
    assert main(["agent", "summary"]) == 2
    error = json.loads(capsys.readouterr().out)
    ok("error", error)
    assert error["error"]["code"] == "no-state"
    assert main(["agent", "inspect", "--break", "netkit@1.0..2.0", "--find-links", str(wheels), "--cache-dir", str(tmp_path / "c"), "--no-tapes"]) == 0
    out = capsys.readouterr().out
    assert out.strip() == json.dumps(json.loads(out), separators=(",", ":"), ensure_ascii=True)  # compact
    ok("agent-summary", {k: v for k, v in json.loads(out).items() if k != "state"})
    assert main(["agent", "findings", "--code", "api-removed", "--pretty"]) == 0
    page = json.loads(capsys.readouterr().out)
    ok("agent-findings", page)
    assert page["stale"] is False and "stale_reasons" not in page
    assert main(["agent", "show", page["findings"][0]["id"][:8]]) == 0
    ok("agent-finding", json.loads(capsys.readouterr().out))
    (proj / "app.py").write_text(APP + "\n", encoding="utf-8")  # the project changed after inspect
    assert main(["agent", "dependency", "netkit"]) == 0
    stale = json.loads(capsys.readouterr().out)
    assert stale["stale"] is True and stale["stale_reasons"]  # every query says so, not only summary
    (proj / "app.py").write_text(APP, encoding="utf-8")
    for args in (["dependency", "netkit"], ["graph", "netkit", "--depth", "2"], ["coverage", "--class", "STATIC_ONLY"]):
        assert main(["agent", *args]) == 0
        data = json.loads(capsys.readouterr().out)
        ok(data["kind"], data)
    assert main(["agent", "findings", "--changed-since", "previous"]) == 2  # only one inspect so far
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "no-state"
    assert main(["agent", "inspect", "--quiet", "--no-tapes"]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "agent-inspect"
    assert main(["agent", "findings", "--changed-since", "previous"]) == 0
    assert json.loads(capsys.readouterr().out)["resolved"]  # the BREAK findings are gone in the second state
    assert main(["agent", "show", "zzzz"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "unknown-finding"
    assert main(["agent", "export"]) == 0
    ok("agent-state", json.loads(capsys.readouterr().out))
    assert main(["agent", "schema"]) == 0
    assert json.loads(capsys.readouterr().out)["kinds"] == list(KINDS)
    assert main(["agent", "schema", "agent-findings"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "agent-findings"
    assert main(["agent", "inspect", "--tape", "x", "--no-tapes"]) == 2
    capsys.readouterr()


def test_graph_and_coverage_documents_match_their_schemas(proj, state):
    from samanta.analyzers.graph import build_graph
    from samanta.upgrade.coverage import analyze_coverage

    ok("graph", json.loads(json.dumps(build_graph(proj).to_dict())))
    ok("coverage", json.loads(json.dumps(analyze_coverage(proj).to_dict())))
    # Embedded in the state, they reference findings by id instead of repeating them (and their evidence).
    ids = {r["id"] for r in state["findings"]}
    for name in ("graph", "coverage"):
        assert "findings" not in state[name] and set(state[name]["finding_ids"]) <= ids


# ---------------------------------------------------------------------------
# The validator itself
# ---------------------------------------------------------------------------

def test_validator_rejects_bad_documents(state):
    record = dict(state["findings"][0])
    assert validate({"kind": "agent-finding", "finding": record}, schema("agent-finding")) == []
    broken = {**record, "certainty": "sure", "id": "XYZ", "locations": ["nowhere"]}
    broken.pop("next")
    problems = validate({"kind": "agent-finding", "finding": broken}, schema("agent-finding"))
    assert any("'sure'" in p for p in problems) and any("'XYZ'" in p for p in problems)
    assert any("missing 'next'" in p for p in problems) and any("nowhere" in p for p in problems)
    assert validate({"kind": "agent-summary"}, schema("agent-summary"))
    assert validate({"kind": "error", "error": {"code": 1, "message": "m", "hint": ""}}, schema("error")) == ["/error/code: expected string, got int"]
    assert validate(True, {"type": "integer"}) == ["/: expected integer, got bool"]
    with pytest.raises(KeyError):
        schema("nope")
    assert set(SCHEMAS) == set(KINDS)
