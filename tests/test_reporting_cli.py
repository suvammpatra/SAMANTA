"""Per-test replay (--context), JUnit XML, --format json and report contexts (0.2), via the in-process CLI."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest

from samanta.cli import main
from samanta.core.recorder import Recorder

from conftest import TESTS_DIR, rewrite_module, unload

CTXLIB = '''
class Counter:
    def __init__(self, start):
        self.value = start

    def bump(self):
        self.value += 1
        return self.value


def add(a, b):
    return a + b


def skip_me(path):
    with open(path, "w") as handle:
        handle.write("x")
'''

TEST_A = "tests/test_a.py::test_makes_counter"
TEST_B = "tests/test_b.py::test_bumps_shared_counter"
TEST_P = "tests/test_p.py::test_param[1-2]"


@pytest.fixture
def ctxproject(make_package, tmp_path, monkeypatch):
    package = make_package("ctxlib", {"__init__.py": CTXLIB})
    import ctxlib

    recorder = Recorder(["ctxlib"], project_roots=[TESTS_DIR])
    with recorder:
        recorder.context = TEST_A
        ctxlib.add(1, 2)
        shared = ctxlib.Counter(1)  # e.g. a module-scoped fixture created during test A
        recorder.context = TEST_B
        shared.bump()
        recorder.context = TEST_P
        ctxlib.add(3, 4)
        ctxlib.skip_me(str(tmp_path / "written.txt"))
        recorder.context = None
    recorder.tape.save(tmp_path / ".samanta" / "tapes" / "ctx.json")
    (tmp_path / "samanta.toml").write_text('[samanta]\npackages = ["ctxlib"]\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path, package


def run(capsys, *args):
    code = main(list(args))
    out, err = capsys.readouterr()
    return code, out, err


def test_replay_context_selects_one_test_and_the_producers_it_needs(ctxproject, capsys):
    code, out, _ = run(capsys, "replay", "ctx", "--context", TEST_B, "--format", "json")
    assert code == 0
    report = json.loads(out)
    assert [(r["target"], r["context"], r["status"]) for r in report["results"]] == [
        ("ctxlib:Counter.__init__", TEST_A, "match"),
        ("ctxlib:Counter.bump", TEST_B, "match"),
    ]
    assert report["notes"][:2] == [
        "--context selected 1 of 5 calls",
        "1 call(s) from other contexts were replayed too: they create objects the selected calls use",
    ]


def test_context_matches_exact_ids_with_brackets_and_globs(ctxproject, capsys):
    code, out, _ = run(capsys, "replay", "ctx", "--context", TEST_P, "--format", "json")
    assert code == 0 and [r["target"] for r in json.loads(out)["results"]] == ["ctxlib:add", "ctxlib:skip_me"]
    code, out, _ = run(capsys, "replay", "ctx", "--context", "tests/test_a.py::*", "--format", "json")
    assert [r["target"] for r in json.loads(out)["results"]] == ["ctxlib:add", "ctxlib:Counter.__init__"]


def test_context_without_matches_is_a_usage_error_listing_contexts(ctxproject, capsys):
    code, _, err = run(capsys, "replay", "ctx", "--context", "tests/nope.py::test_x")
    assert code == 2
    assert "no recorded calls match --context" in err and TEST_A in err


def test_context_selection_works_with_isolation(ctxproject, capsys):
    code, out, _ = run(capsys, "replay", "ctx", "--context", TEST_B, "--isolate", "--timeout", "60", "--format", "json")
    assert code == 0
    report = json.loads(out)
    assert report["isolated"] and [r["status"] for r in report["results"]] == ["match", "match"]


def test_report_lists_and_filters_contexts(ctxproject, capsys):
    code, out, _ = run(capsys, "report", "ctx", "--list-contexts")
    assert code == 0
    assert out.split("\n")[:3] == [f"     2  {TEST_A}", f"     1  {TEST_B}", f"     2  {TEST_P}"]
    code, out, _ = run(capsys, "report", "ctx", "--list-contexts", "--format", "json")
    assert json.loads(out)["contexts"][1] == {"context": TEST_B, "calls": 1}
    code, out, _ = run(capsys, "report", "ctx", "--context", TEST_P, "--format", "json")
    summary = json.loads(out)
    assert summary["kind"] == "recording" and summary["calls"] == 2
    assert summary["side_effects"] == {"file-write": 1}
    assert summary["targets"]["ctxlib:skip_me"]["replayable"] == 1


def test_format_json_prints_only_json_even_with_extra_outputs(ctxproject, capsys, tmp_path):
    code, out, err = run(capsys, "replay", "ctx", "--format", "json", "--json", "copy.json", "--junit", "j.xml")
    assert code == 0
    report = json.loads(out)  # nothing but the document on stdout
    assert report["kind"] == "replay" and report["samanta_version"]
    assert json.loads((tmp_path / "copy.json").read_text(encoding="utf-8")) == report
    assert "JSON report written to copy.json" in err and "JUnit report written to j.xml" in err


def test_junit_report_has_one_suite_per_test_and_maps_statuses(ctxproject, capsys, tmp_path):
    root, _ = ctxproject
    code, _, _ = run(capsys, "replay", "ctx", "--junit", "replay.xml")
    assert code == 0
    tree = ET.parse(root / "replay.xml").getroot()
    assert tree.tag == "testsuites" and tree.get("tests") == "5"
    suites = {suite.get("name"): suite for suite in tree.findall("testsuite")}
    assert set(suites) == {TEST_A, TEST_B, TEST_P}
    skipped = suites[TEST_P].findall("testcase/skipped")
    assert len(skipped) == 1 and "file-write" in skipped[0].get("message")
    assert tree.get("skipped") == "1"


def test_junit_marks_changed_calls_as_failures(ctxproject, capsys):
    root, package = ctxproject
    rewrite_module(package / "__init__.py", CTXLIB.replace("self.value += 1", "self.value += 2"))
    unload("ctxlib")
    code, _, _ = run(capsys, "replay", "ctx", "--junit", "replay.xml")
    assert code == 1
    tree = ET.parse(root / "replay.xml").getroot()
    failures = tree.findall(".//testcase/failure")
    assert len(failures) == 1 and failures[0].get("type") == "changed"
    assert "return: expected 2, got 3" in failures[0].get("message")
    assert tree.get("failures") == "1"


def test_compare_supports_junit_and_json(ctxproject, capsys):
    root, _ = ctxproject
    code, out, _ = run(capsys, "compare", "ctx", "ctx", "--format", "json", "--junit", "cmp.xml")
    assert code == 0 and json.loads(out)["kind"] == "comparison"
    tree = ET.parse(root / "cmp.xml").getroot()
    assert tree.get("failures") == "0" and tree.find(".//testcase").get("name") == "5 calls matched"


def test_deps_format_json(ctxproject, capsys):
    code, out, _ = run(capsys, "deps", "--format", "json")
    assert code == 0 and "dependencies" in json.loads(out)


def test_every_json_document_names_its_kind_and_version(tmp_path, monkeypatch, capsys):
    import json

    from samanta import __version__
    from samanta.cli import main

    (tmp_path / "pyproject.toml").write_text('[project]\nname = "p"\nversion = "0"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for command, kind in ((["deps"], "dependencies"), (["surface"], "surface")):
        assert main([*command, "--format", "json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert (data["kind"], data["samanta_version"]) == (kind, __version__)
