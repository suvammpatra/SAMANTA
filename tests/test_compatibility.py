"""Backward compatibility of the tape format (stable since 1.0: format version 1).

``fixtures/tape-0.1.0.dev0.json`` was recorded by SAMANTA 0.1.0.dev0 (commit
418ca04) running examples/basic_recording/app.py against packaging 26.4. Only
the absolute paths in it were replaced with neutral ones. Every later release
must keep loading, reporting, replaying and comparing it.
"""

from __future__ import annotations

import json
import shutil
from importlib.metadata import version
from pathlib import Path

from samanta.cli import main
from samanta.core.comparator import compare_tapes
from samanta.core.replay import ERROR, MATCH, SKIPPED, replay_tape
from samanta.reporting import recording_report
from samanta.storage.tape import load_tape

FIXTURE = Path(__file__).parent / "fixtures" / "tape-0.1.0.dev0.json"


def test_tape_from_0_1_loads_and_reports():
    tape = load_tape(FIXTURE)
    assert tape.metadata["environment"]["samanta_version"] == "0.1.0.dev0"
    assert len(tape.calls) == 11
    text = recording_report(tape)
    assert "packaging" in text


def test_tape_from_0_1_replays():
    report = replay_tape(load_tape(FIXTURE))
    statuses = {result.status for result in report.results}
    assert ERROR not in statuses, [r.reason for r in report.results if r.status == ERROR]
    assert SKIPPED not in statuses, [r.reason for r in report.results if r.status == SKIPPED]
    assert len(report.results) == 11
    if version("packaging") == "26.4":  # the recorded version: behaviour must be identical
        assert statuses == {MATCH}
        assert not report.has_differences


def test_tape_from_0_1_compares_with_itself_and_through_the_cli(tmp_path, monkeypatch, capsys):
    tape = load_tape(FIXTURE)
    assert not compare_tapes(tape, tape).has_differences
    copy = tmp_path / "old.json"
    shutil.copy(FIXTURE, copy)
    monkeypatch.chdir(tmp_path)
    assert main(["report", str(copy), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "recording"
    assert main(["compare", str(copy), str(copy)]) == 0
