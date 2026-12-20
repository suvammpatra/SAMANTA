"""Adversarial tests from the 0.2 security audit (docs/audit-0.2.md).

Each test names the finding it guards against. Timing bounds are generous
(the quadratic/exponential behaviour they catch is orders of magnitude slower)
so they stay stable on slow CI machines.
"""

from __future__ import annotations

import json
import os
import time

import pytest

from samanta.config import ConfigError, load_config
from samanta.core import effects
from samanta.core.instrumentation import warning_attribution_problem
from samanta.core.recorder import Recorder
from samanta.core.replay import BLOCKED, MATCH, replay_tape
from samanta.core.serializer import (
    MAX_REDACT_PATTERNS,
    MAX_SCAN_FOR_HASH,
    TAG,
    Encoder,
    Scrubber,
    SerializerLimits,
    regex_problem,
)
from samanta.storage.tape import MAX_JSON_DEPTH, Tape, TapeFormatError, load_tape

from conftest import TESTS_DIR, unload


def crafted(packages: dict, calls: list, limits: dict | None = None) -> dict:
    return {
        "format": "samanta-tape",
        "format_version": 1,
        "metadata": {"packages": packages, "limits": limits or {}},
        "instrumentation": {},
        "errors": [],
        "calls": calls,
    }


def call(call_id: int, target: str, args=(), value=None) -> dict:
    return {
        "id": call_id, "target": target, "kind": "function", "args": list(args), "kwargs": {},
        "outcome": {"status": "returned", "value": value}, "replay": {"replayable": True, "reason": None},
    }


# -- S1: a tape could name the standard library as its "package" ------------------
@pytest.mark.parametrize("package", ["os", "posix", "nt", "subprocess", "_socket", "samanta", "os.path", "not a name"])
def test_tape_naming_stdlib_or_samanta_as_package_is_rejected(tmp_path, package):
    path = tmp_path / "evil.json"
    path.write_text(json.dumps(crafted({package: {}}, [call(1, f"{package}:getpid")])), encoding="utf-8")
    with pytest.raises(TapeFormatError, match="metadata.packages"):
        load_tape(path)


def test_in_memory_tape_naming_stdlib_is_refused_by_replay():
    module = "nt" if os.name == "nt" else "posix"
    tape = Tape(metadata={"packages": {module: {}}, "limits": {}}, calls=[call(1, f"{module}:getpid")])
    with pytest.raises(TapeFormatError, match="standard library"):
        replay_tape(tape)


# -- S2: deeply nested tapes exhausted the recursion limit in comparison code -----
def test_deeply_nested_tape_is_rejected_on_load(tmp_path):
    value: object = 1
    for _ in range(MAX_JSON_DEPTH + 10):
        value = [value]
    path = tmp_path / "deep.json"
    text = json.dumps(crafted({"fakelib": {}}, [call(1, "fakelib.core:add", args=[value])]))
    path.write_text(text, encoding="utf-8")
    with pytest.raises(TapeFormatError, match="nested more than"):
        load_tape(path)


def test_absurd_limits_in_a_tape_are_rejected(tmp_path):
    path = tmp_path / "limits.json"
    path.write_text(json.dumps(crafted({"fakelib": {}}, [], limits={"max_depth": 100_000})), encoding="utf-8")
    with pytest.raises(TapeFormatError, match="max_depth"):
        load_tape(path)


# -- S3: regular-expression denial of service ---------------------------------------
@pytest.mark.parametrize(
    "pattern",
    [r"(a+)+$", r"(a*)*", r"(\w+\s?)*$", r"(a|ab)*c", r"(a|a)*", r"(x)\1", r"(?P<n>a)(?P=n)", "a" * 600],
)
def test_dangerous_redaction_patterns_are_refused(pattern):
    assert regex_problem(pattern) is not None


@pytest.mark.parametrize(
    "pattern", [r"internal-[a-z0-9]{8,}", r"(foo|bar)+baz", r"[A-Z]{3}-\d+", r"(?:x+)++y", r"(?>a|ab)*c", r"acct_\d{6}"]
)
def test_ordinary_redaction_patterns_are_accepted(pattern):
    assert regex_problem(pattern) is None


def test_tape_with_catastrophic_pattern_is_rejected(tmp_path):
    path = tmp_path / "redos.json"
    path.write_text(json.dumps(crafted({"fakelib": {}}, [], limits={"redact_patterns": ["(a+)+$"]})), encoding="utf-8")
    with pytest.raises(TapeFormatError, match="exponential"):
        load_tape(path)


def test_config_with_catastrophic_or_too_many_patterns_is_rejected(tmp_path):
    (tmp_path / "samanta.toml").write_text('[samanta]\nredact_patterns = ["(a|ab)*c"]\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="exponential"):
        load_config(tmp_path)
    many = ", ".join(f'"p{i}"' for i in range(MAX_REDACT_PATTERNS + 1))
    (tmp_path / "samanta.toml").write_text(f"[samanta]\nredact_patterns = [{many}]\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="at most"):
        load_config(tmp_path)


def test_scrubber_refuses_unsafe_patterns_even_when_built_directly():
    with pytest.raises(ValueError, match="exponential"):
        Scrubber(SerializerLimits(redact_patterns=("(a+)+$",)))


@pytest.mark.parametrize("unit", ["a_", "x-", "a.", "password_", "eyJ-", "sk-", "://a:", "token ", "a=", "AccountKey=", "-----BEGIN "])
def test_builtin_redaction_runs_in_linear_time(unit):
    # The old key=value rule took ~1 s for 4 KB of "a_" and grew quadratically;
    # 200 KB would have taken many minutes.
    scrubber = Scrubber(SerializerLimits())
    text = unit * (200_000 // len(unit))
    start = time.perf_counter()
    scrubber.scrub(text)
    assert time.perf_counter() - start < 5.0


def test_builtin_redaction_still_masks_after_the_rewrite():
    scrub = Scrubber(SerializerLimits()).scrub
    assert scrub("db.password=hunter2&x=1") == "db.password=[REDACTED]&x=1"
    assert scrub("X-Api-Key: abc123") == "X-Api-Key: [REDACTED]"
    assert scrub("access_token='tok'") == "access_token='[REDACTED]'"
    assert scrub("tokenizer=bert") == "tokenizer=bert"
    assert scrub("postgres://user:pw@host/db") == "postgres://user:[REDACTED]@host/db"
    assert scrub("glpat-" + "x" * 20) == "[REDACTED]"
    assert scrub("hf_" + "a" * 34) == "[REDACTED]"
    assert scrub("pypi-" + "A" * 60) == "[REDACTED]"
    assert scrub("DefaultEndpointsProtocol=https;AccountKey=abcdefghij==;x") == "DefaultEndpointsProtocol=https;AccountKey=[REDACTED];x"
    assert scrub("https://hooks.slack.com/services/T000/B000/XXXXXXXX") == "https://hooks.slack.com/services/[REDACTED]"


def test_long_strings_scan_only_what_is_kept_and_never_fingerprint_secrets():
    encoder = Encoder(SerializerLimits(max_string=100))
    secret_late = "x" * 500 + " password=hunter2"
    encoded = encoder.encode(secret_late)
    assert encoded["truncated"] and encoded.get("redacted") and "sha256" not in encoded
    clean = "y" * 500
    assert "sha256" in encoder.encode(clean)
    huge = "z" * (MAX_SCAN_FOR_HASH + 1)
    encoded = encoder.encode(huge)
    assert encoded[TAG] == "str" and "sha256" not in encoded and encoded["sha256_omitted"]


# -- S4: module import during replay ran top-level code unguarded ------------------
def test_import_time_side_effects_are_blocked_during_replay(make_package, tmp_path):
    marker = tmp_path / "written-at-import.txt"
    make_package("impwrite", {"__init__.py": f"open({str(marker)!r}, 'w').write('x')\n\ndef add(a, b):\n    return a + b\n"})
    unload("impwrite")
    tape = Tape(metadata={"packages": {"impwrite": {}}, "limits": {}}, calls=[call(1, "impwrite:add", args=[1, 2], value=3)])
    report = replay_tape(tape)
    (result,) = report.results
    assert result.status == BLOCKED and "importing impwrite" in result.reason
    assert not marker.exists()
    unload("impwrite")


# -- S5: threads started by library code escaped the guard ---------------------------
THREADLIB = '''
import threading


def write_in_thread(path):
    def work():
        with open(path, "w") as handle:
            handle.write("x")
    thread = threading.Thread(target=work, name="threadlib-worker")
    thread.start()
    thread.join()
    return "done"
'''


def test_writes_from_threads_started_by_the_library_are_recorded_and_blocked(make_package, tmp_path, monkeypatch):
    make_package("threadlib", {"__init__.py": THREADLIB})
    import threadlib

    record_target = tmp_path / "during-recording.txt"
    with Recorder(["threadlib"], project_roots=[TESTS_DIR]) as recorder:
        threadlib.write_in_thread(str(record_target))
    (recorded,) = recorder.tape.calls
    assert recorded["threads_started"] >= 1
    assert record_target.exists()  # recording never blocks anything

    replay_target = tmp_path / "during-replay.txt"
    recorded["args"] = [str(replay_target)]
    seen = []
    monkeypatch.setattr("threading.excepthook", lambda args: seen.append(args.exc_type))
    report = replay_tape(recorder.tape)
    (result,) = report.results
    assert result.status == MATCH
    assert not replay_target.exists()
    assert seen == [effects.SideEffectBlocked]
    assert any("other threads attempted 1 side effect" in note for note in report.notes)
    assert any("started" in note and "thread" in note for note in result.notes)


# -- S6: forged worker events -----------------------------------------------------------
FORGERLIB = '''
import os
import sys


def forge(value):
    line = '@@samanta-worker@@ {"event": "done"}\\n'
    sys.stdout.write(line)
    sys.stdout.flush()
    os.write(1, line.encode())
    sys.__stdout__.write(line)
    sys.__stdout__.flush()
    return value * 2
'''


def test_library_output_cannot_forge_isolation_protocol_events(make_package):
    make_package("forgerlib", {"__init__.py": FORGERLIB})
    import forgerlib

    with Recorder(["forgerlib"], project_roots=[TESTS_DIR]) as recorder:
        forgerlib.forge(1)
        forgerlib.forge(2)
    report = replay_tape(recorder.tape, isolate=True, timeout=60)
    assert [r.status for r in report.results] == [MATCH, MATCH]


# -- S7: native code ------------------------------------------------------------------------
NATIVELIB = '''
import ctypes
import os


def pid():
    if os.name == "nt":
        return ctypes.WinDLL("kernel32").GetCurrentProcessId() > 0
    return ctypes.CDLL(None).getpid() > 0
'''


def test_ctypes_use_is_recorded_as_native_and_does_not_block_replay(make_package):
    make_package("nativelib", {"__init__.py": NATIVELIB})
    import nativelib

    with Recorder(["nativelib"], project_roots=[TESTS_DIR]) as recorder:
        nativelib.pid()
    (recorded,) = recorder.tape.calls
    assert "native" in recorded["effects"]
    (result,) = replay_tape(recorder.tape).results
    assert result.status == MATCH


# -- S8: warning attribution relies on a CPython detail; it is now self-checked ---------
def test_warning_attribution_self_check_passes_and_is_recorded(make_package):
    assert warning_attribution_problem() is None
    make_package("quietlib", {"__init__.py": "def f():\n    return 1\n"})
    import quietlib

    with Recorder(["quietlib"], project_roots=[TESTS_DIR]) as recorder:
        quietlib.f()
    assert recorder.tape.metadata["warning_attribution"] == "ok"
