"""COVERAGE: static/dynamic classification, metric definitions, BREAK and graph links."""

from __future__ import annotations

import json

import pytest

from samanta.cli import main
from samanta.storage.tape import Tape
from samanta.upgrade.coverage import (
    AFFECTED_UNOBSERVED,
    DYNAMIC_ONLY,
    STATIC_AND_DYNAMIC,
    STATIC_ONLY,
    UNRESOLVED,
    analyze_coverage,
)
from test_surface import DATAKIT, project  # tests/ is on sys.path (pytest rootdir conftest)

APP = """\
import datakit
from datakit import read_table

frame = read_table("x")
datakit.mean([1])
getattr(datakit, "dyn" + "amic")()
"""


@pytest.fixture
def datakit(make_dist):
    make_dist("datakit", "1.0", DATAKIT)


def tape(*targets: str) -> Tape:
    return Tape(
        metadata={"packages": {"datakit": {}}, "limits": {}},
        calls=[{"id": i, "target": t, "kind": "function", "args": [], "kwargs": {}, "outcome": {"type": "return", "value": None}}
               for i, t in enumerate(targets, 1)],
    )


def classes(report, dist="datakit"):
    return {a.api: a.classification for a in report.dependencies[dist].apis}


def test_classification(tmp_path, datakit):
    root = project(tmp_path, {"app.py": APP})
    report = analyze_coverage(root, tapes=[tape("datakit.frame:read_table", "datakit.frame:read_table", "datakit.frame:Frame.groupby")])
    found = classes(report)
    assert found["datakit.read_table"] == STATIC_AND_DYNAMIC
    assert found["datakit.mean"] == STATIC_ONLY
    assert found["datakit.frame.Frame.groupby"] == DYNAMIC_ONLY
    dep = report.dependencies["datakit"]
    assert [u["location"] for u in dep.unresolved] == ["app.py:6"]
    api = next(a for a in dep.apis if a.api == "datakit.read_table")
    assert (api.static_references, api.observed_calls) == (2, 2)  # import + call; two recorded calls


def test_metric_definitions(tmp_path, datakit):
    root = project(tmp_path, {"app.py": APP})
    report = analyze_coverage(root, tapes=[tape("datakit.frame:read_table", "datakit.frame:Frame.groupby")])
    m = report.dependencies["datakit"].metrics()
    static, dynamic, both = m["static_apis"], m["dynamic_apis"], m["both"]
    assert m["identified_apis"] == static + dynamic - both == len(report.dependencies["datakit"].apis)
    assert m["observed_share_of_static"] == round(both / static, 4)
    assert m["static_share_of_observed"] == round(both / dynamic, 4)
    assert 0 < m["resolution_rate"] < 1  # one unresolved getattr reference
    assert report.totals()["identified_apis"] == m["identified_apis"]


def test_no_tapes_means_no_denominator(tmp_path, datakit):
    root = project(tmp_path, {"app.py": "import datakit\ndatakit.mean([1])\n"})
    report = analyze_coverage(root)
    m = report.dependencies["datakit"].metrics()
    assert m["dynamic_apis"] == 0 and m["static_share_of_observed"] is None  # undefined, not 0% or 100%
    assert m["observed_share_of_static"] == 0.0
    assert set(classes(report).values()) == {STATIC_ONLY}
    assert any("no tapes" in note for note in report.notes)


def test_breaking_findings_split_observed_and_unobserved(tmp_path, datakit):
    root = project(tmp_path, {"app.py": APP})
    break_doc = {
        "kind": "break", "distribution": "datakit", "from": {"version": "1.0"}, "to": {"version": "2.0"},
        "findings": [
            {"id": "a" * 16, "code": "api-removed", "certainty": "confirmed", "severity": "high", "subject": "datakit.mean"},
            {"id": "b" * 16, "code": "signature-changed", "certainty": "possible", "severity": "medium", "subject": "datakit.read_table"},
            {"id": "c" * 16, "code": "api-added", "certainty": "confirmed", "severity": "info", "subject": "datakit.new"},
            {"id": "d" * 16, "code": "api-removed", "certainty": "confirmed", "severity": "high", "subject": "datakit.elsewhere"},
        ],
    }
    report = analyze_coverage(root, tapes=[tape("datakit.frame:read_table")], breaks=[break_doc])
    m = report.dependencies["datakit"].metrics()
    assert (m["affected_apis"], m["affected_observed"], m["affected_unobserved"]) == (2, 1, 1)
    assert report.breaks == [{"distribution": "datakit", "from": "1.0", "to": "2.0"}]
    [finding] = report.findings
    assert finding.code == AFFECTED_UNOBSERVED and finding.subject == "datakit.mean"
    assert [str(loc) for loc in finding.locations] == ["app.py:5"]
    assert any("dddddddddddddddd" in note for note in report.notes)  # no matching API: reported, not dropped
    with pytest.raises(ValueError):
        analyze_coverage(root, breaks=[{"kind": "graph"}])
    untaped = analyze_coverage(root, breaks=[break_doc])
    assert untaped.findings == []  # no tapes: no per-API "unobserved" findings, one note
    assert any("2 API(s) with breaking findings cannot be checked" in note for note in untaped.notes)


def test_graph_relation(tmp_path, datakit):
    from samanta.analyzers.graph import build_graph

    root = project(tmp_path, {"app.py": APP})
    assert analyze_coverage(root).dependencies["datakit"].relation is None
    report = analyze_coverage(root, graph=build_graph(root, use_lock=False))
    assert report.dependencies["datakit"].relation == "direct"
    (tmp_path / "x").mkdir()
    other = project(tmp_path / "x", {"app.py": APP}, dependencies=[])
    assert analyze_coverage(other, graph=build_graph(other, use_lock=False)).dependencies["datakit"].relation == "undeclared"


def test_cli(tmp_path, datakit, monkeypatch, capsys):
    root = project(tmp_path, {"app.py": APP})
    monkeypatch.chdir(root)
    tapes = root / ".samanta" / "tapes"
    tapes.mkdir(parents=True)
    tape("datakit.frame:read_table").save(tapes / "run.json")
    (tapes / "broken.json").write_text("{not json", encoding="utf-8")
    assert main(["coverage", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["kind"] == "coverage" and len(data["tapes"]) == 1
    assert any("broken.json was skipped" in note for note in data["notes"])
    assert data["dependencies"][0]["relation"] == "direct"
    assert main(["coverage", "--class", UNRESOLVED, "--format", "json"]) == 0
    dep = json.loads(capsys.readouterr().out)["dependencies"][0]
    assert dep["apis"] == [] and len(dep["unresolved"]) == 1
    assert main(["coverage", "--no-tapes"]) == 0
    assert "STATIC_ONLY" in capsys.readouterr().out
    report_file = root / "break.json"
    report_file.write_text(json.dumps({"kind": "break", "distribution": "datakit", "from": {"version": "1"}, "to": {"version": "2"},
                                       "findings": [{"id": "e" * 16, "code": "api-removed", "certainty": "confirmed",
                                                     "severity": "high", "subject": "datakit.mean"}]}), encoding="utf-8")
    assert main(["coverage", "--break-report", str(report_file), "--fail-on-unobserved-breaks"]) == 1
    assert "BREAKING: api-removed" in capsys.readouterr().out
    (root / "bad.json").write_text("[]", encoding="utf-8")
    assert main(["coverage", "--break-report", str(root / "bad.json")]) == 2
    assert main(["coverage", "-d", "nothing-here"]) == 2
    assert main(["coverage", "--no-tapes", "--tape", "run"]) == 2


def test_a_tape_given_twice_is_counted_once(tmp_path, datakit):
    root = project(tmp_path, {"app.py": APP})
    recording = tape("datakit.frame:read_table")
    saved = recording.save(tmp_path / "run.json")
    from samanta.storage.tape import load_tape

    report = analyze_coverage(root, tapes=[recording, recording, load_tape(saved), load_tape(saved)])
    api = next(a for a in report.dependencies["datakit"].apis if a.api == "datakit.read_table")
    assert api.observed_calls == 1  # saving gave the tape its path: all four are the same recording
    assert sum("given more than once" in note for note in report.notes) == 3
    other = tape("datakit.frame:read_table")  # a different recording of the same call is a second observation
    assert next(a for a in analyze_coverage(root, tapes=[recording, other]).dependencies["datakit"].apis
                if a.api == "datakit.read_table").observed_calls == 2


def test_incomplete_tapes_are_reported_as_lower_bounds(tmp_path, datakit):
    root = project(tmp_path, {"app.py": APP})
    partial = tape("datakit.frame:read_table")
    partial.metadata["dropped_calls"] = 7
    partial.calls[0]["outcome"] = {"status": "incomplete"}
    report = analyze_coverage(root, tapes=[partial])
    assert any("7 call(s) were not recorded" in note and "lower bounds" in note for note in report.notes)
    assert any("still running when recording stopped" in note for note in report.notes)
    assert classes(report)["datakit.read_table"] == STATIC_AND_DYNAMIC  # an unfinished call still ran


def test_every_classification_and_the_denominator_on_one_project(tmp_path, datakit):
    """The four classes come from disjoint evidence, and the denominator counts each API once."""
    root = project(tmp_path, {"app.py": APP})
    report = analyze_coverage(root, tapes=[tape("datakit.frame:read_table", "datakit.frame:Frame.groupby", "datakit.frame:Frame.groupby")])
    dep = report.dependencies["datakit"]
    by_class: dict[str, list[str]] = {}
    for api in dep.apis:
        by_class.setdefault(api.classification, []).append(api.api)
    assert set(by_class) == {STATIC_AND_DYNAMIC, STATIC_ONLY, DYNAMIC_ONLY}
    assert len(dep.unresolved) == 1  # UNRESOLVED is a reference without an API name, so it is not in the API denominator
    m = dep.metrics()
    assert m["identified_apis"] == len(dep.apis) == sum(len(v) for v in by_class.values())
    assert m["dynamic_apis"] == len(by_class[STATIC_AND_DYNAMIC]) + len(by_class[DYNAMIC_ONLY])  # APIs, not calls
    groupby = next(a for a in dep.apis if a.api == "datakit.frame.Frame.groupby")
    assert groupby.observed_calls == 2  # repeated calls of one API are counted, the API once
