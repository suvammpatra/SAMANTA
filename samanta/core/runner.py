"""Run a Python command in-process so the active recorder can observe it.

Supported command forms (everything else is rejected explicitly):

* ``python script.py [args...]``  (``python``, ``python3``, ``python3.X``, ``py``
  or the path of the running interpreter)
* ``python -m module [args...]``
* ``script.py [args...]``
* ``<console-script> [args...]`` for any installed ``console_scripts`` entry
  point, e.g. ``pytest``.

The command runs inside the interpreter that runs SAMANTA, which must be the
environment where the project and its dependencies are installed.
"""

from __future__ import annotations

import os
import re
import runpy
import sys
import traceback
from collections.abc import Callable
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any

_PYTHON_NAME = re.compile(r"^(python(\d+(\.\d+)?)?|py)(\.exe)?$", re.IGNORECASE)


class UnsupportedCommand(ValueError):
    """The command cannot be run in-process."""


def plan(argv: list[str]) -> tuple[str, Callable[[], Any], list[str], str | None]:
    """Decide how to run ``argv``: returns (description, entry callable, new sys.argv, sys.path[0])."""
    if not argv:
        raise UnsupportedCommand("no command given; usage: samanta record -- <command> [args...]")
    program, rest = argv[0], argv[1:]
    if _is_python(program):
        if not rest:
            raise UnsupportedCommand("an interactive interpreter cannot be recorded; give a script or -m module")
        if rest[0] == "-m":
            if len(rest) < 2:
                raise UnsupportedCommand("python -m needs a module name")
            module = rest[1]
            return (f"module {module}", lambda: runpy.run_module(module, run_name="__main__", alter_sys=True), [module, *rest[2:]], os.getcwd())
        if rest[0].startswith("-"):
            raise UnsupportedCommand(f"python option {rest[0]!r} is not supported; use 'python script.py' or 'python -m module'")
        return _script(rest[0], rest[1:])
    if program.endswith(".py"):
        return _script(program, rest)
    entry = _console_script(program)
    if entry is None:
        raise UnsupportedCommand(
            f"{program!r} is neither a Python script nor a console script installed in this environment "
            f"({sys.executable}); only Python programs can be recorded"
        )
    return (f"console script {program} ({entry.value})", lambda: entry.load()(), [program, *rest], None)


def _script(path: str, args: list[str]) -> tuple[str, Callable[[], Any], list[str], str | None]:
    script = Path(path)
    if not script.is_file():
        raise UnsupportedCommand(f"script not found: {path}")
    resolved = str(script.resolve())
    return (f"script {path}", lambda: runpy.run_path(resolved, run_name="__main__"), [path, *args], str(script.resolve().parent))


def _is_python(program: str) -> bool:
    if _PYTHON_NAME.match(Path(program).name):
        return True
    try:
        return Path(program).resolve() == Path(sys.executable).resolve()
    except OSError:
        return False


def _console_script(name: str) -> importlib_metadata.EntryPoint | None:
    matches = importlib_metadata.entry_points(group="console_scripts", name=name)
    for entry in matches:
        return entry
    return None


def run(argv: list[str]) -> int:
    """Run the command and return its exit code (exceptions become exit code 1)."""
    _, entry, new_argv, path0 = plan(argv)
    saved_argv = sys.argv[:]
    saved_path = sys.path[:]
    sys.argv = new_argv
    if path0 is not None:
        sys.path.insert(0, path0)
    try:
        entry_result = entry()
    except SystemExit as exc:
        return _exit_code(exc.code)
    except KeyboardInterrupt:
        traceback.print_exc()
        return 130
    except Exception:  # the recorded program crashed: report like Python does, keep the tape
        traceback.print_exc()
        return 1
    finally:
        sys.argv = saved_argv
        sys.path[:] = saved_path
    # Console-script entry points (e.g. pytest's) return their exit code.
    return entry_result if isinstance(entry_result, int) and not isinstance(entry_result, bool) else 0


def _exit_code(code: Any) -> int:
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    print(code, file=sys.stderr)
    return 1
