"""Regression tests for defects found in the 0.1.0.dev0 audit (numbers refer to docs/audit-0.1.md)."""

from __future__ import annotations

import datetime as dt
import enum
import importlib
import json
import sys
import threading
import warnings

import pytest

from samanta.analyzers.dependency import analyze_project
from samanta.cli import main
from samanta.core import replay as replay_module
from samanta.core.comparator import compare_tapes
from samanta.core.instrumentation import WRAPPED_MARKER
from samanta.core.recorder import Recorder
from samanta.core.replay import CHANGED, ERROR, MATCH, SKIPPED, replay_tape
from samanta.core.serializer import TAG, Encoder, NotReconstructable, SerializerLimits, decode, describe_error
from samanta.storage.tape import Tape, TapeFormatError, load_tape, new_tape_path

from conftest import FAKELIB_CORE, TESTS_DIR, unload, write_fakelib


def recorder_for(*packages, **options):
    options.setdefault("project_roots", [TESTS_DIR])
    return Recorder(list(packages), **options)


def by_target(tape, target):
    return [call for call in tape.calls if call["target"] == target]


# -- 1: stale wrappers and wrappers copied into other modules ----------------------
def test_stale_wrapper_reference_records_into_the_current_recording(make_package):
    make_package("relib", {"__init__.py": "from relib.core import add\n", "core.py": "def add(a, b):\n    return a + b\n"})
    import relib

    with recorder_for("relib") as first:
        stale = relib.add  # a wrapper, kept by "user code" after the recording ends
        assert stale(1, 2) == 3
    assert len(first.tape.calls) == 1
    with recorder_for("relib") as second:
        assert stale(2, 3) == 5
    assert [call["target"] for call in second.tape.calls] == ["relib.core:add"]
    assert stale(3, 4) == 7  # outside any recording: still works, records nothing
    assert len(second.tape.calls) == 1


def test_wrappers_copied_into_lazily_imported_modules_are_restored(make_package):
    make_package(
        "relib",
        {"__init__.py": "", "core.py": "def add(a, b):\n    return a + b\n", "extra.py": "from relib.core import add\n"},
    )
    import relib.core

    original = relib.core.add
    with recorder_for("relib"):
        import relib.extra  # imported during recording: copies the wrapper

        assert WRAPPED_MARKER in vars(relib.extra.add)
    assert relib.core.add is original
    assert relib.extra.add is original, "the copied wrapper must be restored on uninstall"


# -- 2: hostile attributes must not break imports; failed start must roll back ---------
HOSTILE = '''
class Meta(type):
    def __setattr__(cls, name, value):
        raise RuntimeError("frozen class")


class Frozen(metaclass=Meta):
    def method(self):
        return 1


class Liar:
    @property
    def __class__(self):
        raise RuntimeError("no class for you")

    def __call__(self):
        return 2


liar = Liar()


def ok():
    return 3
'''


def test_instrumentation_survives_hostile_attributes(make_package):
    make_package("hostile", {"__init__.py": HOSTILE})
    with recorder_for("hostile") as recorder:
        import hostile

        assert hostile.ok() == 3
        assert hostile.Frozen().method() == 1
        assert hostile.liar() == 2
    assert [call["target"] for call in recorder.tape.calls if call["target"].endswith(":ok")] == ["hostile:ok"]
    skipped = {item["target"]: item["reason"] for item in recorder.tape.instrumentation["skipped"]}
    assert any("Frozen" in target for target in skipped), skipped


def test_failed_start_leaves_no_hooks_behind(make_package, monkeypatch):
    make_package("relib", {"__init__.py": "def add(a, b):\n    return a + b\n"})
    import relib

    original = relib.add
    finders_before = list(sys.meta_path)
    recorder = recorder_for("relib")

    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(recorder._instrumenter, "instrument_module", explode)
    with pytest.raises(RuntimeError, match="boom"):
        recorder.start()
    assert sys.meta_path == finders_before
    assert relib.add is original
    with recorder_for("relib") as again:  # the process-wide slot was released
        relib.add(1, 1)
    assert len(again.tape.calls) == 1


# -- 3: tapes must save values JSON cannot hold as UTF-8 text --------------------------
def test_huge_ints_and_lone_surrogates_survive_save_and_load(make_recorder, tmp_path):
    import fakelib

    with make_recorder() as recorder:
        fakelib.add(10**5000, 1)
        fakelib.add("\udcff", "x")  # e.g. an undecodable file name (surrogateescape)
    path = recorder.tape.save(tmp_path / "t.json")
    loaded = load_tape(path)
    huge, text = loaded.calls[0], loaded.calls[1]
    assert huge["outcome"]["value"][TAG] == "int"
    assert decode(huge["outcome"]["value"]) == 10**5000 + 1
    assert text["outcome"]["value"] == "\udcffx"
    report = replay_tape(loaded)
    assert [r.status for r in report.results] == [MATCH, MATCH]


# -- 4: replay must not resolve targets outside the recorded packages ------------------
EVLIB = '''
import os
from os.path import join
from evlib.inner import helper


class Thing:
    @classmethod
    def build(cls):
        return cls()
'''


def crafted_tape(packages, calls):
    return Tape(metadata={"packages": {name: {"distributions": []} for name in packages}}, calls=calls)


def crafted_call(call_id, target, kind="function", args=(), receiver=None):
    return {
        "id": call_id,
        "target": target,
        "kind": kind,
        "receiver": receiver,
        "args": list(args),
        "kwargs": {},
        "outcome": {"status": "returned", "value": None},
        "warnings": [],
        "effects": {},
        "replay": {"replayable": True, "reason": None},
    }


def test_replay_refuses_targets_reached_through_modules_or_defined_elsewhere(make_package, monkeypatch, tmp_path):
    make_package("evlib", {"__init__.py": EVLIB, "inner.py": "def helper():\n    return 1\n"})
    import evlib  # noqa: F401

    ran = []
    monkeypatch.setattr("os.getcwd", lambda: ran.append("getcwd") or str(tmp_path))
    tape = crafted_tape(
        ["evlib"],
        [
            crafted_call(1, "evlib:os.getcwd"),  # through an imported module
            crafted_call(2, "evlib:join", args=["a", "b"]),  # defined in os.path, merely imported
            crafted_call(3, "evlib:Thing.build", kind="classmethod", receiver={TAG: "module", "name": "os"}),
            crafted_call(4, "evlib:helper"),  # defined in a submodule of the package: allowed
        ],
    )
    report = replay_tape(tape)
    statuses = [(r.status, r.reason) for r in report.results]
    assert statuses[0][0] == SKIPPED and "refused" in statuses[0][1]
    assert statuses[1][0] == SKIPPED and "outside the recorded packages" in statuses[1][1]
    assert statuses[2][0] == SKIPPED and "cannot rebuild inputs" in statuses[2][1]
    assert report.results[3].status == CHANGED  # resolved and ran (returned 1, crafted tape says None)
    assert ran == []


# -- 5 and 6: malformed tapes and internal failures are reported, not crashes ------------
@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda call: call.update(args="oops"), "'args' has the wrong type"),
        (lambda call: call.update(id=True), "'id' has the wrong type"),
        (lambda call: call.update(replay=[1]), "'replay' must be an object"),
        (lambda call: call.update(warnings="x"), "'warnings' must be a list"),
    ],
)
def test_deep_tape_validation(tmp_path, mutate, message):
    call = crafted_call(1, "fakelib:add")
    mutate(call)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"format": "samanta-tape", "format_version": 1, "metadata": {}, "instrumentation": {}, "errors": [], "calls": [call]}))
    with pytest.raises(TapeFormatError, match=message):
        load_tape(path)


def test_unreadable_tape_files_raise_tape_format_errors(tmp_path):
    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe\x00garbage")
    with pytest.raises(TapeFormatError, match="not UTF-8"):
        load_tape(binary)
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 100_000 + "]" * 100_000)
    with pytest.raises(TapeFormatError):
        load_tape(deep)
    bad_limits = tmp_path / "limits.json"
    bad_limits.write_text(json.dumps({"format": "samanta-tape", "format_version": 1, "metadata": {"limits": {"redact_patterns": ["("]}},
                                      "instrumentation": {}, "errors": [], "calls": []}))
    with pytest.raises(TapeFormatError, match="invalid regular expression"):
        load_tape(bad_limits)


def test_internal_replay_failures_become_error_results(make_recorder, monkeypatch):
    import fakelib

    with make_recorder() as recorder:
        fakelib.add(1, 2)

    def broken(*args, **kwargs):
        raise RuntimeError("comparator bug")

    monkeypatch.setattr(replay_module, "diff_call", broken)
    report = replay_tape(recorder.tape)
    assert report.results[0].status == ERROR and "comparator bug" in report.results[0].reason
    assert report.has_differences


def test_unencodable_replay_outcome_becomes_error_result(make_recorder, monkeypatch):
    import fakelib

    with make_recorder() as recorder:
        fakelib.add(1, 2)

    def broken(*args, **kwargs):
        raise RuntimeError("encoder bug")

    monkeypatch.setattr(replay_module, "encode_outcome", broken)
    result = replay_tape(recorder.tape).results[0]
    assert result.status == ERROR and "could not be encoded" in result.reason


def test_cli_reports_internal_errors_with_exit_code_3(monkeypatch, capsys):
    from samanta import cli

    def broken(args):
        raise RuntimeError("unexpected")

    monkeypatch.setitem(cli._HANDLERS, "deps", broken)
    assert main(["deps"]) == 3
    assert "internal error" in capsys.readouterr().err


def test_cli_tapes_lists_unreadable_tapes(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "samanta.toml").write_text('[samanta]\npackages = ["fakelib"]\ntape_dir = "tapes"\n')
    (tmp_path / "tapes").mkdir()
    (tmp_path / "tapes" / "bad.json").write_bytes(b"\xff\xfe")
    assert main(["tapes"]) == 0
    assert "bad.json  (unreadable" in capsys.readouterr().out


# -- 7: memory addresses inside exception messages are not behaviour changes ------------
def test_exception_messages_with_addresses_replay_as_match(make_package):
    make_package("addrlib", {"__init__.py": "def fail():\n    raise ValueError(f'bad object {object()!r}')\n"})
    import addrlib

    with recorder_for("addrlib") as recorder:
        with pytest.raises(ValueError):
            addrlib.fail()
    assert replay_tape(recorder.tape).results[0].status == MATCH


def test_compare_ignores_addresses_in_exception_messages(make_package):
    make_package("addrlib", {"__init__.py": "def fail():\n    raise ValueError(f'bad object {object()!r}')\n"})
    import addrlib

    tapes = []
    for _ in range(2):
        with recorder_for("addrlib") as recorder:
            with pytest.raises(ValueError):
                addrlib.fail()
        tapes.append(recorder.tape)
    assert not compare_tapes(*tapes).has_differences


# -- 8: warnings from other threads are not attributed to the recorded call -------------
def test_warnings_from_other_threads_are_not_attributed(make_package):
    make_package(
        "waitlib",
        {"__init__.py": "def wait(started, finished):\n    started.set()\n    finished.wait(10)\n    return 'done'\n"},
    )
    import waitlib

    started, finished = threading.Event(), threading.Event()

    def other_thread():
        started.wait(10)
        warnings.warn("from another thread", UserWarning, stacklevel=1)
        finished.set()

    helper = threading.Thread(target=other_thread)
    with warnings.catch_warnings(record=True) as shown:
        warnings.simplefilter("always")
        with recorder_for("waitlib") as recorder:
            helper.start()
            assert waitlib.wait(started, finished) == "done"
            helper.join(10)
    assert recorder.tape.calls[0]["warnings"] == []
    assert [str(w.message) for w in shown] == ["from another thread"], "the warning must still be shown"


# -- 9: redaction of auth tuples; quantities are not secrets ------------------------------
def test_auth_tuples_are_redacted_and_quantities_are_not():
    encoder = Encoder(SerializerLimits())
    assert encoder.encode({"auth": ("bob", "SECRET3")}) == {"auth": {TAG: "redacted"}}
    assert encoder.is_sensitive_key("X-Auth-Token")
    assert not encoder.is_sensitive_key("author")
    for quantity in ("max_tokens", "num_tokens", "token_count", "min_password_length"):
        assert not encoder.is_sensitive_key(quantity), quantity


def test_unnamed_positional_arguments_are_flagged(make_package):
    make_package("varlib", {"__init__.py": "def send(user, *parts):\n    return len(parts)\n"})
    import varlib

    with recorder_for("varlib") as recorder:
        varlib.send("bob", "a", "b")
    assert recorder.tape.calls[0]["positional_redaction"] is False


# -- 10: modules reloaded during a recording stay instrumented ----------------------------
def test_reloaded_modules_stay_instrumented(make_recorder):
    import fakelib.core

    with make_recorder() as recorder:
        fakelib.core.add(1, 1)
        importlib.reload(fakelib.core)
        fakelib.core.add(2, 2)
    assert [call["args"] for call in by_target(recorder.tape, "fakelib.core:add")] == [[1, 1], [2, 2]]


# -- 11: error reporting must not fail on hostile exceptions --------------------------------
class Unprintable(Exception):
    def __str__(self):
        raise RuntimeError("no str")


def test_error_reporting_survives_unprintable_exceptions(make_recorder):
    assert describe_error(Unprintable()) == "Unprintable: <str() failed: RuntimeError>"
    recorder = make_recorder()
    recorder._report_error("x:y", "test", Unprintable())
    assert recorder.errors[0]["error"].startswith("Unprintable")


# -- 12: large sets are summarised without sorting every element ---------------------------
def test_large_sets_are_summarised():
    encoded = Encoder(SerializerLimits(max_items=5)).encode(set(range(200_000)))
    assert encoded["items_omitted"] is True and encoded["length"] == 200_000 and encoded["items"] == []


# -- 13: Ctrl+C during replay stops the replay -------------------------------------------
def test_keyboard_interrupt_during_replay_propagates(make_recorder, tmp_path, fakelib_path):
    import fakelib

    with make_recorder() as recorder:
        fakelib.add(1, 2)
    write_fakelib(fakelib_path, FAKELIB_CORE.replace("def add(a, b):\n    return a + b", "def add(a, b):\n    raise KeyboardInterrupt"))
    unload("fakelib")
    with pytest.raises(KeyboardInterrupt):
        replay_tape(recorder.tape)


# -- 14 and 15: decoding never imports or calls arbitrary objects; lossless values ------------
def test_decode_does_not_trigger_module_getattr(make_package):
    make_package("lazymod", {"__init__.py": "TRIGGERED = []\ndef __getattr__(name):\n    TRIGGERED.append(name)\n    raise AttributeError(name)\n"})
    import lazymod

    with pytest.raises(NotReconstructable):
        decode({TAG: "ref", "module": "lazymod", "qualname": "anything"})
    with pytest.raises(NotReconstructable):
        decode({TAG: "enum", "class": "lazymod:anything", "value": 1})
    assert lazymod.TRIGGERED == []


def test_enum_decoding_requires_an_enum_class(fakelib_path):
    import fakelib  # noqa: F401

    with pytest.raises(NotReconstructable):
        decode({TAG: "enum", "class": "fakelib.core:Greeter", "name": "x", "value": "x"})


class Perm(enum.Flag):
    R = 1
    W = 2


def test_datetime_fold_tzinfo_and_composite_flags_round_trip():
    encoder = Encoder(SerializerLimits())
    folded = dt.datetime(2024, 11, 3, 1, 30, fold=1)
    assert decode(encoder.encode(folded)).fold == 1
    aware = dt.datetime(2024, 1, 1, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
    assert decode(encoder.encode(aware)) == aware
    assert decode(encoder.encode(Perm.R | Perm.W)) == Perm.R | Perm.W


# -- 16: malformed project files are reported, not crashes ---------------------------------
def test_dependency_analyzer_reports_malformed_pyproject(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project\nname = "x"')
    report = analyze_project(tmp_path)
    assert report.unparsed and "invalid TOML" in report.unparsed[0].reason
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = "requests"\n[dependency-groups]\ndev = "pytest"\n')
    report = analyze_project(tmp_path)
    assert report.dependencies == []
    reasons = " | ".join(item.reason for item in report.unparsed)
    assert "must be an array of strings" in reasons and "must be an array" in reasons


# -- 17: tape names cannot escape the tape directory -------------------------------------
@pytest.mark.parametrize("name", ["C:evil", "../x", "a/b", ".hidden", "-rf", "a b", ""])
def test_unsafe_tape_names_are_rejected(tmp_path, name):
    if name == "":
        assert new_tape_path(tmp_path, name).parent == tmp_path  # empty means "timestamped"
        return
    with pytest.raises(ValueError, match="plain file name"):
        new_tape_path(tmp_path, name)


def test_safe_tape_names_are_accepted(tmp_path):
    assert new_tape_path(tmp_path, "v1.2_release-candidate") == tmp_path / "v1.2_release-candidate.json"


# -- 18: record --help prints help ------------------------------------------------------
def test_record_help(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["record", "--help"])
    assert exit_info.value.code == 0
    assert "samanta record" in capsys.readouterr().out


# -- extra: lazy results, memory bound ----------------------------------------------------
def test_functions_returning_generators_record_their_items(make_package):
    # 0.1 marked these "not replayable (lazy generator)"; since 0.2 the items are recorded and replayed.
    make_package("genlib", {"__init__.py": "def numbers(n):\n    return (i for i in range(n))\n\ndef later():\n    async def coro():\n        return 1\n    return coro()\n"})
    import genlib

    with recorder_for("genlib") as recorder:
        list(genlib.numbers(3))
        pending = genlib.later()
        pending.close()
    numbers, later = recorder.tape.calls
    assert numbers["replay"]["replayable"] is True and numbers["stream"]["items"] == [0, 1, 2]
    # A coroutine returned by a plain function is still awaited elsewhere: not attributable.
    assert later["replay"]["replayable"] is False and "lazy coroutine" in later["replay"]["reason"]


def test_max_calls_bounds_the_recording(make_recorder):
    import fakelib

    with make_recorder(max_calls=3) as recorder:
        for value in range(10):
            fakelib.add(value, 1)
    tape = recorder.tape
    assert len(tape.calls) == 3
    assert tape.metadata["dropped_calls"] == 7 and tape.metadata["max_calls"] == 3


def test_max_calls_must_be_positive(fakelib_path):
    with pytest.raises(ValueError, match="max_calls"):
        Recorder(["fakelib"], max_calls=0)
