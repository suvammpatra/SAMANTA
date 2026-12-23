"""End-to-end tests: run ``python -m samanta`` in a subprocess against a temp project."""

import json
import os
import subprocess
import sys
import textwrap

import pytest

from conftest import FAKELIB_CORE, write_fakelib

APP = '''
import fakelib
from fakelib import Greeter

print("sum", fakelib.add(2, 3))
print("concat", fakelib.add("a", "b"))
print(Greeter("Ada").greet())
try:
    fakelib.fail("nope")
except ValueError as exc:
    print("caught", exc)
'''

TEST_FILE = '''
import fakelib


def test_add():
    assert fakelib.add(1, 1) == 2


def test_shout():
    assert fakelib.Greeter.shout("a") == "A"
'''


@pytest.fixture
def project(tmp_path):
    site = write_fakelib(tmp_path / "site")
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "demo-app"\ndependencies = ["fakelib>=1"]\n', encoding="utf-8")
    (root / "app.py").write_text(textwrap.dedent(APP), encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_app.py").write_text(textwrap.dedent(TEST_FILE), encoding="utf-8")
    return root, site


def run_cli(project_dir, site, *args):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(site), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTEST_ADDOPTS", None)
    return subprocess.run(
        [sys.executable, "-m", "samanta", *args],
        cwd=project_dir, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )


def test_full_workflow(project):
    root, site = project

    result = run_cli(root, site, "init")
    assert result.returncode == 0, result.stderr
    assert "Packages to record: fakelib" in result.stdout
    assert 'packages = ["fakelib"]' in (root / "samanta.toml").read_text(encoding="utf-8")
    assert (root / ".samanta" / "tapes").is_dir()

    result = run_cli(root, site, "init")
    assert result.returncode == 2 and "already exists" in result.stderr

    result = run_cli(root, site, "deps")
    assert result.returncode == 0 and "fakelib" in result.stdout and "1.0.0" in result.stdout
    deps = json.loads(run_cli(root, site, "deps", "--json").stdout)
    assert deps["dependencies"][0]["status"] == "ok"

    result = run_cli(root, site, "record", "--tape", "v1", "--", "python", "app.py")
    assert result.returncode == 0, result.stderr
    assert "sum 5" in result.stdout and "caught nope" in result.stdout
    assert "recorded 5 calls to fakelib" in result.stderr
    tape = json.loads((root / ".samanta" / "tapes" / "v1.json").read_text(encoding="utf-8"))
    assert [c["target"] for c in tape["calls"]] == [
        "fakelib.core:add", "fakelib.core:add", "fakelib.core:Greeter.__init__", "fakelib.core:Greeter.greet", "fakelib.core:fail",
    ]

    result = run_cli(root, site, "report")
    assert result.returncode == 0
    assert "Calls recorded: 5" in result.stdout and "fakelib: fakelib==1.0.0" in result.stdout

    result = run_cli(root, site, "tapes")
    assert "v1.json" in result.stdout and "5 calls" in result.stdout

    result = run_cli(root, site, "replay", "v1", "--json", "replay.json")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "5 matched, 0 changed" in result.stdout and "0 skipped" in result.stdout
    assert json.loads((root / "replay.json").read_text(encoding="utf-8"))["has_differences"] is False

    # Upgrade the library to a version that behaves differently.
    write_fakelib(site, FAKELIB_CORE.replace("return a + b", "return b + a"), version="2.0.0")
    for item in (site / "fakelib-1.0.0.dist-info").iterdir():
        item.unlink()
    (site / "fakelib-1.0.0.dist-info").rmdir()

    result = run_cli(root, site, "replay", "v1")
    assert result.returncode == 1
    assert "fakelib: fakelib==1.0.0 -> fakelib==2.0.0" in result.stdout
    assert "[CHANGED]" in result.stdout and 'return: expected "ab", got "ba"' in result.stdout

    result = run_cli(root, site, "record", "--tape", "v2", "--", "python", "app.py")
    assert result.returncode == 0 and "concat ba" in result.stdout

    result = run_cli(root, site, "compare", "v1", "v2", "--json", "cmp.json")
    assert result.returncode == 1
    assert "1 changed" in result.stdout
    assert json.loads((root / "cmp.json").read_text(encoding="utf-8"))["has_differences"] is True

    result = run_cli(root, site, "compare", "v2", "v2")
    assert result.returncode == 0 and "5 matched" in result.stdout


def test_record_pytest_session_labels_calls_with_test_ids(project):
    root, site = project
    (root / "samanta.toml").write_text('[samanta]\npackages = ["fakelib"]\n', encoding="utf-8")
    result = run_cli(root, site, "record", "--tape", "tests", "--", "pytest", "-q", "-p", "no:cacheprovider", "tests")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout
    tape = json.loads((root / ".samanta" / "tapes" / "tests.json").read_text(encoding="utf-8"))
    contexts = {c["target"]: c["context"] for c in tape["calls"]}
    assert contexts == {
        "fakelib.core:add": "tests/test_app.py::test_add",
        "fakelib.core:Greeter.shout": "tests/test_app.py::test_shout",
    }


def test_record_propagates_failing_exit_code_and_still_saves_tape(project):
    root, site = project
    (root / "samanta.toml").write_text('[samanta]\npackages = ["fakelib"]\n', encoding="utf-8")
    (root / "crash.py").write_text("import fakelib\nfakelib.add(1, 2)\nraise RuntimeError('crash')\n", encoding="utf-8")
    result = run_cli(root, site, "record", "--tape", "crash", "--", "python", "crash.py")
    assert result.returncode == 1
    assert "RuntimeError: crash" in result.stderr
    assert "recorded 1 calls" in result.stderr
    assert (root / ".samanta" / "tapes" / "crash.json").exists()


@pytest.mark.parametrize(
    "args, message",
    [
        (["record", "python", "app.py"], "missing '--'"),
        (["record", "--", "python", "app.py"], "no packages to record"),
        (["record", "-p", "fakelib", "--", "ls"], "only Python programs"),
        (["replay"], "no tapes found"),
        (["report", "nope"], "not found"),
    ],
)
def test_usage_errors_exit_with_code_2(project, args, message):
    root, site = project
    result = run_cli(root, site, *args)
    assert result.returncode == 2
    assert message in result.stderr


def test_invalid_config_is_reported(project):
    root, site = project
    (root / "samanta.toml").write_text("[samanta]\npakages = []\n", encoding="utf-8")
    result = run_cli(root, site, "record", "--", "python", "app.py")
    assert result.returncode == 2 and "unknown key 'pakages'" in result.stderr


def test_version_and_help(project):
    root, site = project
    from samanta import __version__

    result = run_cli(root, site, "--version")
    assert result.stdout.strip() == f"samanta {__version__}"
    result = run_cli(root, site)
    assert result.returncode == 2 and "record" in result.stdout


def test_help_description_matches_the_commands():
    """The top-level description names the 2.0 capabilities, and each one is a real command."""
    from samanta.cli import build_parser

    parser = build_parser()
    text = " ".join(parser.description.split())
    assert text.startswith("SAMANTA - dependency intelligence for Python projects and AI coding agents.")
    for phrase in ("behavioural compatibility", "dependency graph", "vulnerabilities", "upgrade risk",
                   "recommend versions", "reviewable fixes", "(agent, mcp)"):
        assert phrase in text
    commands = set(parser._subparsers._group_actions[0].choices)
    assert {"record", "replay", "compare", "surface", "floor", "break", "graph", "coverage", "security",
            "risk", "advise", "fix", "agent", "mcp"} <= commands


def test_rewriting_fakelib_never_serves_stale_bytecode(tmp_path):
    """Regression: CI flake on Linux (test_full_workflow exited 0 instead of 1).

    ``return a + b`` -> ``return b + a`` keeps the file size, and a fast runner
    rewrites it within the same second; CPython then trusts the old .pyc. Force
    that exact condition (same size, same mtime) and check the new code runs.
    """
    site = write_fakelib(tmp_path / "site")
    core = site / "fakelib" / "core.py"
    probe = [sys.executable, "-c", "import fakelib.core as c; print(c.add('a', 'b'))"]
    env = {**os.environ, "PYTHONPATH": str(site)}
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    first = subprocess.run(probe, env=env, capture_output=True, text=True, check=True)
    assert first.stdout.strip() == "ab"
    assert list((site / "fakelib" / "__pycache__").glob("core.*.pyc")), "the probe should have cached bytecode"
    stat = core.stat()

    write_fakelib(site, FAKELIB_CORE.replace("return a + b", "return b + a"), version="2.0.0")
    assert core.stat().st_size == stat.st_size
    os.utime(core, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    second = subprocess.run(probe, env=env, capture_output=True, text=True, check=True)
    assert second.stdout.strip() == "ba"
