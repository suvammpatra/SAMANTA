import json

import pytest

from samanta.core.comparator import compare_tapes, diff_encoded, diff_outcomes
from samanta.core.replay import CHANGED, MATCH, NONDETERMINISTIC, SKIPPED, replay_tape
from samanta.core.serializer import TAG
from samanta.storage.tape import load_tape

from conftest import FAKELIB_CORE, forget_fakelib, write_fakelib


def record_session(make_recorder, tmp_path):
    with make_recorder() as recorder:
        import fakelib

        fakelib.add(1, 2)
        fakelib.add("a", "b")
        with pytest.raises(ValueError):
            fakelib.fail("bad input")
        with pytest.warns(DeprecationWarning):
            fakelib.warn_and_return(3)
        greeter = fakelib.Greeter("Ada")
        greeter.greet()
        fakelib.Greeter.shout("x")
        fakelib.Greeter.default()
        fakelib.random_value()
    path = recorder.tape.save(tmp_path / "session.json")
    return load_tape(path)


def statuses(report):
    return {(r.target, r.status) for r in report.results}


def test_replay_against_same_version_matches(make_recorder, tmp_path):
    tape = record_session(make_recorder, tmp_path)
    report = replay_tape(tape, exclude=["*random_value"])
    assert statuses(report) == {
        ("fakelib.core:add", MATCH),
        ("fakelib.core:fail", MATCH),
        ("fakelib.core:warn_and_return", MATCH),
        ("fakelib.core:Greeter.__init__", MATCH),
        ("fakelib.core:Greeter.greet", MATCH),  # rebuilt from the recorded constructor call
        ("fakelib.core:Greeter.shout", MATCH),
        ("fakelib.core:Greeter.default", MATCH),
        ("fakelib.core:random_value", SKIPPED),
    }
    assert not report.has_differences
    assert report.package_changes == []


def test_replay_detects_nondeterminism(make_recorder, tmp_path):
    tape = record_session(make_recorder, tmp_path)
    report = replay_tape(tape, include=["*random_value"], check_determinism=True)
    result = [r for r in report.results if r.target == "fakelib.core:random_value"][0]
    assert result.status == NONDETERMINISTIC
    assert "two replays disagree" in result.reason


def test_replay_detects_behaviour_change_in_new_library_version(make_recorder, tmp_path, fakelib_path):
    tape = record_session(make_recorder, tmp_path)

    changed_core = (
        FAKELIB_CORE.replace("return a + b", "return b + a")  # strings now concatenate the other way
        .replace("raise ValueError(message)", "raise TypeError(message)")
        .replace('warnings.warn(f"deprecated: {value}", DeprecationWarning, stacklevel=2)\n', "")
        .replace("def shout(text):", "def yell(text):")
    )
    write_fakelib(fakelib_path, changed_core, version="2.0.0")
    for stale in fakelib_path.glob("fakelib-1.0.0.dist-info"):
        for item in stale.iterdir():
            item.unlink()
        stale.rmdir()
    forget_fakelib()

    report = replay_tape(tape, exclude=["*random_value"])
    by_id = {r.call_id: r for r in report.results}
    results = {(r.target, r.status) for r in report.results}
    assert ("fakelib.core:add", CHANGED) in results  # "a"+"b" -> "ba"
    assert ("fakelib.core:fail", CHANGED) in results
    assert ("fakelib.core:warn_and_return", CHANGED) in results
    assert ("fakelib.core:Greeter.shout", CHANGED) in results
    assert report.has_differences
    assert report.package_changes == [{"package": "fakelib", "baseline": "fakelib==1.0.0", "candidate": "fakelib==2.0.0"}]

    add_calls = [r for r in report.results if r.target == "fakelib.core:add"]
    assert [r.status for r in add_calls] == [MATCH, CHANGED]  # 1+2 still 3; "a"+"b" now "ba"
    assert add_calls[1].differences[0].path == "return"
    fail = next(r for r in report.results if r.target == "fakelib.core:fail")
    assert fail.differences[0].path == "exception.class"
    warn = next(r for r in report.results if r.target == "fakelib.core:warn_and_return")
    assert [d.path for d in warn.differences] == ["warnings"]
    shout = next(r for r in report.results if r.target == "fakelib.core:Greeter.shout")
    assert shout.differences[0].path == "target" and "unavailable" in shout.differences[0].actual
    assert by_id  # ids are preserved


def test_replay_refuses_targets_outside_recorded_packages(make_recorder, tmp_path):
    tape = record_session(make_recorder, tmp_path)
    tape.calls[0]["target"] = "os:getcwd"
    report = replay_tape(tape, include=["os:*"])
    assert report.results[0].status == SKIPPED
    assert "outside the tape's recorded packages" in report.results[0].reason


def test_replay_report_is_json_serializable(make_recorder, tmp_path):
    tape = record_session(make_recorder, tmp_path)
    data = replay_tape(tape, exclude=["*random_value"]).to_dict()
    json.dumps(data, allow_nan=False)
    assert data["summary"][MATCH] == 8


def test_compare_identical_tapes(make_recorder, tmp_path):
    tape = record_session(make_recorder, tmp_path)
    comparison = compare_tapes(tape, tape)
    # random_value differs between runs only across tapes; within one tape everything pairs with itself
    assert comparison.matched == len(tape.calls)
    assert not comparison.has_differences


def test_compare_tapes_reports_changed_and_unmatched_calls(make_recorder, tmp_path):
    baseline = record_session(make_recorder, tmp_path)
    candidate = load_tape(baseline.path)
    add_call = next(c for c in candidate.calls if c["target"] == "fakelib.core:add")
    add_call["outcome"]["value"] = 4
    candidate.calls = [c for c in candidate.calls if c["target"] != "fakelib.core:Greeter.shout"]
    candidate.calls.append({**add_call, "id": 999, "args": [10, 10], "outcome": {"status": "returned", "value": 20}})

    comparison = compare_tapes(baseline, candidate)
    assert [c.target for c in comparison.changed] == ["fakelib.core:add"]
    assert comparison.changed[0].differences[0].describe() == "return: expected 3, got 4"
    assert [c["target"] for c in comparison.only_in_baseline] == ["fakelib.core:Greeter.shout"]
    assert [c["id"] for c in comparison.only_in_candidate] == [999]
    json.dumps(comparison.to_dict(), allow_nan=False)


def test_diff_ignores_addresses_and_private_state_unless_strict():
    a = {TAG: "object", "class": "m.C", "repr": "<C at 0x01>", "state": {"x": 1, "_cache": None}}
    b = {TAG: "object", "class": "m.C", "repr": "<C at 0xff>", "state": {"x": 1, "_cache": 5}}
    assert diff_encoded(a, b) == []
    assert [d.path for d in diff_encoded(a, b, strict=True)] == ["value.state._cache"]
    c = dict(b, state={"x": 2})
    assert [d.path for d in diff_encoded(a, c)] == ["value.state.x"]


def test_diff_distinguishes_bool_from_int_and_list_lengths():
    assert [d.path for d in diff_encoded(1, True)] == ["value"]
    assert [d.path for d in diff_encoded([1, 2], [1])] == ["value[1]"]


def test_diff_outcomes_status_change():
    returned = {"status": "returned", "value": 1}
    raised = {"status": "raised", "exception": {TAG: "exception", "class": "builtins.KeyError", "message": "'k'", "args": ["k"]}}
    differences = diff_outcomes(returned, [], raised, [])
    assert len(differences) == 1 and differences[0].path == "outcome"
    assert "KeyError" in differences[0].describe()


def test_diff_outcomes_skips_warning_comparison_when_not_captured():
    outcome = {"status": "returned", "value": 1}
    assert diff_outcomes(outcome, None, outcome, [{"category": "builtins.UserWarning", "message": "x"}]) == []
