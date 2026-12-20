import sys

import pytest

from samanta.core import runner


def test_runs_script_with_arguments(tmp_path, capsys):
    script = tmp_path / "prog.py"
    script.write_text("import sys\nprint('args', sys.argv[1:])\nprint('name', __name__)\n", encoding="utf-8")
    saved_argv = sys.argv[:]
    assert runner.run(["python", str(script), "a", "b"]) == 0
    out = capsys.readouterr().out
    assert "args ['a', 'b']" in out and "name __main__" in out
    assert sys.argv == saved_argv


def test_script_directory_is_importable(tmp_path):
    (tmp_path / "helper_mod_for_runner_test.py").write_text("VALUE = 41\n", encoding="utf-8")
    script = tmp_path / "prog.py"
    script.write_text("import helper_mod_for_runner_test as h\nraise SystemExit(h.VALUE + 1)\n", encoding="utf-8")
    try:
        assert runner.run([str(script)]) == 42
    finally:
        sys.modules.pop("helper_mod_for_runner_test", None)


@pytest.mark.parametrize("code, expected", [("raise SystemExit(3)", 3), ("raise SystemExit()", 0), ("raise SystemExit('msg')", 1), ("1/0", 1)])
def test_exit_codes(tmp_path, code, expected):
    script = tmp_path / "prog.py"
    script.write_text(code + "\n", encoding="utf-8")
    assert runner.run(["python", str(script)]) == expected


def test_runs_module(capsys):
    assert runner.run(["python", "-m", "json.tool", "--help"]) == 0
    assert "usage" in capsys.readouterr().out.lower()


def test_runs_console_script(capsys):
    assert runner.run(["pytest", "--version"]) == 0


@pytest.mark.parametrize(
    "argv, message",
    [
        ([], "no command"),
        (["python"], "interactive"),
        (["python", "-c", "print(1)"], "not supported"),
        (["python", "-m"], "needs a module"),
        (["python", "missing_script_xyz.py"], "script not found"),
        (["definitely-not-a-command-xyz"], "only Python programs"),
    ],
)
def test_unsupported_commands_are_rejected(argv, message):
    with pytest.raises(runner.UnsupportedCommand, match=message):
        runner.plan(argv)


def test_running_interpreter_path_counts_as_python(tmp_path):
    script = tmp_path / "prog.py"
    script.write_text("pass\n", encoding="utf-8")
    assert runner.plan([sys.executable, str(script)])[0].startswith("script")
