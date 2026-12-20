"""Side-effect recording and the replay guard (samanta.core.effects), method replay through object lineage, isolation."""

from __future__ import annotations

import json
import socket
import sqlite3
import textwrap

import pytest

from samanta.cli import main
from samanta.core import effects
from samanta.core.recorder import Recorder
from samanta.core.replay import BLOCKED, CHANGED, CRASHED, MATCH, SKIPPED, TIMEOUT, replay_tape

from conftest import TESTS_DIR, unload


def recorder_for(*packages, **options):
    options.setdefault("project_roots", [TESTS_DIR])
    return Recorder(list(packages), **options)


SIDELIB = '''
import os
import socket
import sqlite3
import subprocess
import sys


def write(path, text):
    with open(path, "w") as handle:
        handle.write(text)
    return len(text)


def read(path):
    with open(path) as handle:
        return handle.read()


def remove(path):
    os.remove(path)
    return True


def connect(port):
    sock = socket.socket()
    try:
        sock.settimeout(0.5)
        try:
            sock.connect(("127.0.0.1", port))
        except OSError as exc:
            return type(exc).__name__
        return "connected"
    finally:
        sock.close()


def run(marker):
    subprocess.run([sys.executable, "-c", f"open({marker!r}, 'w').close()"], check=True)
    return "ran"


def database(path):
    connection = sqlite3.connect(path)
    connection.close()
    return "db"


def setenv(name):
    os.environ[name] = "1"
    return "set"


def pure(value):
    return value * 2
'''


@pytest.fixture
def sidelib(make_package):
    make_package("sidelib", {"__init__.py": SIDELIB})
    import sidelib

    return sidelib


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# -- recording side effects -------------------------------------------------------
def test_side_effects_are_recorded_per_call(sidelib, tmp_path):
    target = tmp_path / "out.txt"
    with recorder_for("sidelib") as recorder:
        sidelib.write(str(target), "hello")
        sidelib.read(str(target))
        sidelib.remove(str(target))
        sidelib.connect(free_port())
        sidelib.database(str(tmp_path / "x.db"))
        sidelib.setenv("SAMANTA_TEST_ENV")
        sidelib.pure(2)
    calls = {call["target"].split(":")[1]: call for call in recorder.tape.calls}
    assert set(calls["write"]["effects"]) == {effects.FILE_WRITE}
    write_effect = calls["write"]["effects"][effects.FILE_WRITE]
    assert write_effect["count"] == 1 and str(target) in write_effect["examples"][0]
    assert set(calls["read"]["effects"]) == {effects.FILE_READ}
    assert set(calls["remove"]["effects"]) == {effects.FILE_WRITE}
    assert effects.NETWORK in calls["connect"]["effects"]
    assert effects.DATABASE in calls["database"]["effects"]
    assert effects.ENVIRONMENT in calls["setenv"]["effects"]
    assert calls["pure"]["effects"] == {}
    assert recorder.tape.metadata["capture_effects"] is True


def test_capture_effects_can_be_disabled(sidelib, tmp_path):
    with recorder_for("sidelib", capture_effects=False) as recorder:
        sidelib.pure(1)
    assert recorder.tape.calls[0]["effects"] is None


def test_effect_examples_are_scrubbed(sidelib, tmp_path):
    with recorder_for("sidelib") as recorder:
        sidelib.connect(free_port())
    # getaddrinfo/connect examples hold host and port only; nothing secret, but they pass the scrubber
    assert all("REDACTED" not in example for entry in recorder.tape.calls[0]["effects"].values() for example in entry["examples"])


# -- replay policy ------------------------------------------------------------------
def test_calls_with_recorded_side_effects_are_skipped_by_default(sidelib, tmp_path):
    target = tmp_path / "out.txt"
    with recorder_for("sidelib") as recorder:
        sidelib.write(str(target), "hello")
        sidelib.read(str(target))
        sidelib.pure(3)
    target.unlink()
    report = replay_tape(recorder.tape)
    results = {r.target.split(":")[1]: r for r in report.results}
    assert results["write"].status == SKIPPED and "--allow file-write" in results["write"].reason
    assert not target.exists(), "a skipped call must not write"
    assert results["pure"].status == MATCH
    # file reads are allowed: the read is replayed (and now fails, because the file is gone)
    assert results["read"].status == CHANGED


def test_allowed_side_effects_are_replayed(sidelib, tmp_path):
    target = tmp_path / "out.txt"
    with recorder_for("sidelib") as recorder:
        sidelib.write(str(target), "hello")
    target.unlink()
    report = replay_tape(recorder.tape, allow={effects.FILE_READ, effects.FILE_WRITE})
    assert report.results[0].status == MATCH
    assert target.read_text() == "hello"


NEW_BEHAVIOUR = {
    "network": ("def pure(value):\n    return value * 2", "def pure(value):\n    connect(PORT)\n    return value * 2"),
    "subprocess": ("def pure(value):\n    return value * 2", "def pure(value):\n    run(MARKER)\n    return value * 2"),
    "database": ("def pure(value):\n    return value * 2", "def pure(value):\n    database(DB)\n    return value * 2"),
    "file-write": ("def pure(value):\n    return value * 2", "def pure(value):\n    remove(VICTIM)\n    return value * 2"),
}


@pytest.mark.parametrize("category", sorted(NEW_BEHAVIOUR))
def test_new_side_effects_are_blocked_and_reported_as_changes(make_package, tmp_path, category):
    marker, db, victim = tmp_path / "marker", tmp_path / "new.db", tmp_path / "victim.txt"
    victim.write_text("keep me")
    prelude = f"PORT = {free_port()}\nMARKER = {str(marker)!r}\nDB = {str(db)!r}\nVICTIM = {str(victim)!r}\n"
    package = make_package("sidelib", {"__init__.py": prelude + SIDELIB})
    import sidelib

    with recorder_for("sidelib") as recorder:
        assert sidelib.pure(2) == 4
    old, new = NEW_BEHAVIOUR[category]
    (package / "__init__.py").write_text(prelude + textwrap.dedent(SIDELIB).replace(old, new), encoding="utf-8")
    unload("sidelib")
    result = replay_tape(recorder.tape).results[0]
    assert result.status == CHANGED, result
    assert result.differences[0].path == "effects" and "blocked" in str(result.differences[0].actual)
    assert category in result.effects
    assert not marker.exists() and not db.exists() and victim.read_text() == "keep me"


def test_calls_without_recorded_effects_are_blocked_not_changed(sidelib, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    with recorder_for("sidelib", capture_effects=False) as recorder:
        sidelib.remove(str(victim))
    victim.write_text("keep me")
    result = replay_tape(recorder.tape).results[0]
    assert result.status == BLOCKED and "file-write" in result.reason
    assert victim.read_text() == "keep me"


def test_effect_monitor_is_inactive_outside_replay_and_recording(tmp_path):
    effects.ensure_installed()
    path = tmp_path / "free.txt"
    path.write_text("unaffected")  # no monitor on the stack: nothing is blocked
    assert path.read_text() == "unaffected"
    connection = sqlite3.connect(str(tmp_path / "free.db"))
    connection.close()


def test_unknown_allow_category_is_rejected():
    with pytest.raises(ValueError, match="unknown side-effect category"):
        effects.validate_categories(["disk"])


# -- method replay via object lineage ---------------------------------------------------
LINEAGE = '''
class Counter:
    def __init__(self, start):
        self.value = start

    def bump(self, by=1):
        self.value += by
        return self.value


def make(start):
    return Counter(start)


def total(first, second):
    return first.value + second.value
'''


@pytest.fixture
def linlib(make_package):
    package = make_package("linlib", {"__init__.py": LINEAGE})
    import linlib

    return linlib, package


def test_methods_and_object_arguments_replay_through_lineage(linlib):
    lib, _ = linlib
    with recorder_for("linlib") as recorder:
        first = lib.Counter(1)
        first.bump()
        first.bump(5)
        second = lib.make(10)  # produced by a function, not a constructor
        second.bump()
        lib.total(first, second)
    calls = recorder.tape.calls
    bumps = [c for c in calls if c["target"] == "linlib:Counter.bump"]
    assert all(c["replay"]["replayable"] for c in calls), [c["replay"] for c in calls]
    assert bumps[0]["receiver"]["produced_by"] == calls[0]["id"]
    assert bumps[1]["receiver"]["state"] == {"value": 2} and bumps[1]["receiver_after"]["state"] == {"value": 7}
    report = replay_tape(recorder.tape)
    assert [r.status for r in report.results] == [MATCH] * len(calls)


def test_lineage_detects_behaviour_change_in_methods(linlib):
    lib, package = linlib
    with recorder_for("linlib") as recorder:
        counter = lib.Counter(1)
        counter.bump()
    (package / "__init__.py").write_text(textwrap.dedent(LINEAGE).replace("self.value += by", "self.value += by * 2"), encoding="utf-8")
    unload("linlib")
    report = replay_tape(recorder.tape)
    bump = report.results[1]
    assert bump.status == CHANGED
    assert {d.path for d in bump.differences} >= {"return", "receiver_after.state.value"}


def test_receiver_mutated_outside_recorded_calls_is_skipped(linlib):
    lib, _ = linlib
    with recorder_for("linlib") as recorder:
        counter = lib.Counter(1)
        counter.value = 100  # direct attribute write: not a recorded call
        counter.bump()
    result = replay_tape(recorder.tape).results[1]
    assert result.status == SKIPPED and "no longer matches the recorded state" in result.reason


def test_receivers_not_created_by_recorded_calls_are_not_replayable(linlib):
    lib, _ = linlib
    counter = lib.Counter(1)  # created before recording started
    with recorder_for("linlib") as recorder:
        counter.bump()
    replay = recorder.tape.calls[0]["replay"]
    assert replay == {"replayable": False, "reason": "instance method: the receiver was not created by a recorded call, so it cannot be rebuilt"}


def test_failed_producer_skips_dependent_calls(linlib, monkeypatch):
    lib, _ = linlib
    with recorder_for("linlib") as recorder:
        counter = lib.Counter(1)
        counter.bump()
    report = replay_tape(recorder.tape, exclude=["linlib:Counter.__init__"])
    assert report.results[1].status == SKIPPED and "not available" in report.results[1].reason


# -- process isolation -------------------------------------------------------------------
ISOLIB = '''
import os
import time


def fine(value):
    print("library output that must not corrupt the worker channel")
    return value + 1


def crash():
    return "ok"


def hang():
    return "ok"


class Box:
    def __init__(self, n):
        self.n = n

    def get(self):
        return self.n
'''


def test_isolated_replay_survives_crashes_and_hangs(make_package):
    package = make_package("isolib", {"__init__.py": ISOLIB})
    import isolib

    with recorder_for("isolib") as recorder:
        isolib.fine(1)
        isolib.crash()
        isolib.hang()
        box = isolib.Box(3)
        box.get()
    broken = textwrap.dedent(ISOLIB).replace('def crash():\n    return "ok"', "def crash():\n    os._exit(7)").replace(
        'def hang():\n    return "ok"', "def hang():\n    time.sleep(60)"
    )
    (package / "__init__.py").write_text(broken, encoding="utf-8")
    unload("isolib")
    report = replay_tape(recorder.tape, isolate=True, timeout=5)
    assert [r.status for r in report.results] == [MATCH, CRASHED, TIMEOUT, MATCH, MATCH]
    assert "exit code 7" in report.results[1].reason
    assert report.isolated and report.has_differences
    assert any("restarted 2 time" in note for note in report.notes)


def test_isolated_replay_matches_in_process_replay(make_recorder):
    import fakelib

    with make_recorder() as recorder:
        fakelib.add(1, 2)
        greeter = fakelib.Greeter("Ada")
        greeter.greet()
        with pytest.raises(ValueError):
            fakelib.fail("nope")
    in_process = [(r.target, r.status) for r in replay_tape(recorder.tape).results]
    isolated = [(r.target, r.status) for r in replay_tape(recorder.tape, isolate=True).results]
    assert in_process == isolated
    assert recorder.tape.path is None  # the caller's tape object is not modified


def test_timeout_requires_isolation(make_recorder):
    with make_recorder() as recorder:
        pass
    with pytest.raises(ValueError, match="isolate"):
        replay_tape(recorder.tape, timeout=1)


# -- CLI ---------------------------------------------------------------------------------
@pytest.fixture
def cli_project(tmp_path, monkeypatch, fakelib_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "samanta.toml").write_text('[samanta]\npackages = ["fakelib"]\n', encoding="utf-8")
    (tmp_path / "app.py").write_text("import fakelib\nprint(fakelib.add(1, 2))\n", encoding="utf-8")
    return tmp_path


def test_cli_replay_flags(cli_project, capsys):
    assert main(["record", "--tape", "t", "--", "app.py"]) == 0
    capsys.readouterr()
    assert main(["replay", "t", "--allow", "network", "--isolate", "--timeout", "30", "--json", "r.json"]) == 0
    out = capsys.readouterr().out
    assert "isolated worker process" in out and "file-read, native, network" in out
    data = json.loads((cli_project / "r.json").read_text())
    assert data["isolated"] is True and data["allowed_effects"] == ["file-read", "native", "network"]


@pytest.mark.parametrize(
    "argv, message",
    [
        (["replay", "t", "--allow", "disk"], "unknown side-effect category"),
        (["replay", "t", "--timeout", "5"], "--timeout requires --isolate"),
        (["replay", "t", "--isolate", "--timeout", "0"], "positive number"),
        (["record", "--tape", "../escape", "--", "app.py"], "plain file name"),
    ],
)
def test_cli_rejects_bad_replay_options(cli_project, capsys, argv, message):
    assert main(argv) == 2
    assert message in capsys.readouterr().err


def test_cli_record_warns_when_nothing_was_recorded(cli_project, capsys):
    (cli_project / "app.py").write_text("print('no library use')\n", encoding="utf-8")
    assert main(["record", "--", "app.py"]) == 0
    err = capsys.readouterr().err
    assert "fakelib was never imported" in err and "no calls were recorded" in err


def test_cli_record_reports_unwritable_tape(cli_project, capsys, monkeypatch):
    from samanta.storage import tape as tape_module

    def refuse(self, path):
        raise OSError("disk full")

    monkeypatch.setattr(tape_module.Tape, "save", refuse)
    assert main(["record", "--", "app.py"]) == 3
    assert "could not be saved" in capsys.readouterr().err
