"""Run every example (from a temporary copy) exactly as its README describes."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def run(cwd, *argv, pythonpath=None):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("PYTEST_ADDOPTS", None)
    if pythonpath:
        env["PYTHONPATH"] = str(pythonpath)
    return subprocess.run(list(argv), cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)


@pytest.fixture
def copy_example(tmp_path):
    def factory(name):
        source = EXAMPLES / name
        target = tmp_path / name
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns(".samanta", "__pycache__"))
        else:
            shutil.copy(source, target)
        return target

    return factory


def samanta(cwd, *args, pythonpath=None):
    return run(cwd, sys.executable, "-m", "samanta", *args, pythonpath=pythonpath)


def test_basic_recording_example(copy_example):
    root = copy_example("basic_recording")
    result = samanta(root, "record", "--tape", "baseline", "--", "python", "app.py")
    assert result.returncode == 0, result.stderr
    assert "'not-a-version': invalid" in result.stdout
    report = samanta(root, "report", "baseline")
    for target in ("packaging.version:parse", "packaging.utils:canonicalize_name", "packaging.specifiers:SpecifierSet.contains"):
        assert target in report.stdout
    replay = samanta(root, "replay", "baseline")
    assert replay.returncode == 0, replay.stdout
    assert "0 changed" in replay.stdout
    tape = json.loads((root / ".samanta" / "tapes" / "baseline.json").read_text(encoding="utf-8"))
    invalid = [c for c in tape["calls"] if c["target"] == "packaging.version:parse" and c["args"] == ["not-a-version"]]
    assert invalid[0]["outcome"]["exception"]["class"] == "packaging.version.InvalidVersion"


def test_programmatic_api_example(copy_example):
    script = copy_example("programmatic_api.py")
    result = run(script.parent, sys.executable, str(script))
    assert result.returncode == 0, result.stderr
    assert "recorded 2 calls" in result.stdout
    assert "replay #1: match" in result.stdout and "replay #2: match" in result.stdout
    assert "differences: False" in result.stdout


def test_pytest_recording_example(copy_example):
    root = copy_example("pytest_recording")
    result = samanta(root, "record", "--tape", "tests", "--", "pytest", "-q", "-p", "no:cacheprovider", "tests")
    assert result.returncode == 0, result.stdout + result.stderr
    tape = json.loads((root / ".samanta" / "tapes" / "tests.json").read_text(encoding="utf-8"))
    assert {c["context"] for c in tape["calls"]} == {
        "tests/test_versions.py::test_ordering",
        "tests/test_versions.py::test_specifier_bounds",
    }
    flag = run(root, sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--samanta-record", "--samanta-tape", "flag", "tests")
    assert flag.returncode == 0, flag.stdout
    assert (root / ".samanta" / "tapes" / "flag.json").exists()


def test_version_drift_example(copy_example):
    root = copy_example("version_drift")
    result = run(root, sys.executable, "run_demo.py")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "driftlib: driftlib==1.0.0 -> driftlib==2.0.0" in out
    assert "Summary: 2 matched, 3 changed, 0 nondeterministic, 0 skipped" in out
    assert "(replay exit code: 1)" in out and "(compare exit code: 1)" in out
    assert 'return: expected "hello,-world!", got "hello-world"' in out
    assert "DeprecationWarning: chunk() is deprecated" in out
    # The warning is displayed at the application's line, as plain Python would show it.
    assert "app.py:11: DeprecationWarning" in result.stderr


def test_dependency_intelligence_example(copy_example):
    root = copy_example("dependency_intelligence")
    result = run(root, sys.executable, "run_demo.py")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "Coverage: 83.3% of references to dependencies were resolved to a named API" in out
    assert "app.py:17  getattr(tinyhttp, name)  - getattr() with a non-constant name" in out
    assert "tinyhttp    >=1.0     1.0             2.0             TOO_LOW  83.3%" in out
    assert "(floor exit code: 1)" in out
    assert "no parameter named 'timeout'" in out
    assert "introduced in 2.0: missing in 1.1 ('post' is not defined on tinyhttp.client.Session" in out
    assert "introduced in 1.1: signature in 1.0" in out
