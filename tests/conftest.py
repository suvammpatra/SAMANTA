"""Shared fixtures.

``fakelib`` is a throwaway "third-party" package written to a temporary
directory outside the tests directory, so calls from the test files are
first-party and calls made inside fakelib are third-party internals.
"""

from __future__ import annotations

import importlib
import shutil
import sys
import textwrap
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

TESTS_DIR = Path(__file__).resolve().parent

FAKELIB_INIT = '''
from fakelib.core import (
    Greeter, add, apply_callback, async_double, count_up, fail, install_filter, login, mutate,
    quiet_deprecation, random_value, uses_add, warn_and_return,
)
from fakelib.shapes import Color, Point

VERSION = "1.0"
'''

FAKELIB_CORE = '''
import random
import warnings


def add(a, b):
    return a + b


def uses_add(a, b):
    return add(a, b) * 10


def fail(message):
    raise ValueError(message)


def warn_and_return(value):
    warnings.warn(f"deprecated: {value}", DeprecationWarning, stacklevel=2)
    return value


def apply_callback(callback, value):
    return callback(value)


def mutate(items):
    items.append("added")
    return len(items)


def login(user, password, *, token=None):
    return f"{user}:ok"


def quiet_deprecation():
    warnings.warn("quietly deprecated", DeprecationWarning, stacklevel=2)
    return 1


def install_filter():
    warnings.filterwarnings("ignore", message="installed-by-fakelib")
    return 1


def random_value():
    return random.random()


async def async_double(value):
    return value * 2


def count_up(limit):
    for index in range(limit):
        yield index


class Greeter:
    def __init__(self, name):
        self.name = name

    def greet(self, punctuation="!"):
        return f"Hello, {self.name}{punctuation}"

    @staticmethod
    def shout(text):
        return text.upper()

    @classmethod
    def default(cls):
        return cls("world")

    def _private(self):
        return "private"
'''

FAKELIB_SHAPES = '''
import enum
from typing import NamedTuple


class Color(enum.Enum):
    RED = "red"
    BLUE = "blue"


class Point(NamedTuple):
    x: int
    y: int
'''

FAKELIB_DIST_INFO = "Metadata-Version: 2.1\nName: fakelib\nVersion: 1.0.0\n"


def write_fakelib(root: Path, core_source: str = FAKELIB_CORE, version: str = "1.0.0") -> Path:
    package = root / "fakelib"
    package.mkdir(parents=True, exist_ok=True)
    # Rewriting a module in place can keep its size and land in the same
    # second as the first write; CPython validates .pyc files by (mtime in
    # whole seconds, size) and would then load the old bytecode. This made
    # the "upgrade" in test_full_workflow flaky on fast Linux runners.
    shutil.rmtree(package / "__pycache__", ignore_errors=True)
    (package / "__init__.py").write_text(textwrap.dedent(FAKELIB_INIT), encoding="utf-8")
    (package / "core.py").write_text(textwrap.dedent(core_source), encoding="utf-8")
    (package / "shapes.py").write_text(textwrap.dedent(FAKELIB_SHAPES), encoding="utf-8")
    dist_info = root / f"fakelib-{version}.dist-info"
    dist_info.mkdir(exist_ok=True)
    (dist_info / "METADATA").write_text(FAKELIB_DIST_INFO.replace("1.0.0", version), encoding="utf-8")
    (dist_info / "top_level.txt").write_text("fakelib\n", encoding="utf-8")
    return root


def forget_fakelib() -> None:
    for name in [n for n in sys.modules if n == "fakelib" or n.startswith("fakelib.")]:
        del sys.modules[name]
    importlib.invalidate_caches()
    from samanta.storage.metadata import clear_caches

    clear_caches()


@pytest.fixture
def fakelib_path(tmp_path_factory: pytest.TempPathFactory):
    root = write_fakelib(tmp_path_factory.mktemp("site"))
    sys.path.insert(0, str(root))
    forget_fakelib()
    yield root
    sys.path.remove(str(root))
    forget_fakelib()


@pytest.fixture
def make_recorder(fakelib_path):
    """Factory for recorders whose first-party code is this tests directory."""
    from samanta.core.recorder import Recorder

    created = []

    def factory(**options):
        options.setdefault("project_roots", [TESTS_DIR])
        recorder = Recorder(options.pop("packages", ["fakelib"]), **options)
        created.append(recorder)
        return recorder

    yield factory
    for recorder in created:
        if recorder.running:
            recorder.stop()


@pytest.fixture
def make_package(tmp_path_factory: pytest.TempPathFactory):
    """Write a throwaway third-party package: ``make_package("name", {"__init__.py": src, ...})``.

    The package lives outside the tests directory (so it counts as third-party),
    is importable for the duration of the test and is unloaded afterwards.
    """
    roots: list[str] = []
    names: list[str] = []

    def factory(name: str, files: dict[str, str]) -> Path:
        root = tmp_path_factory.mktemp(f"pkg-{name}")
        package = root / name
        package.mkdir()
        for relative, source in files.items():
            target = package / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(textwrap.dedent(source), encoding="utf-8")
        sys.path.insert(0, str(root))
        roots.append(str(root))
        names.append(name)
        importlib.invalidate_caches()
        return package

    yield factory
    for root in roots:
        if root in sys.path:
            sys.path.remove(root)
    for name in names:
        for module in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
            del sys.modules[module]
    importlib.invalidate_caches()


def unload(name: str) -> None:
    for module in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
        del sys.modules[module]
    importlib.invalidate_caches()
