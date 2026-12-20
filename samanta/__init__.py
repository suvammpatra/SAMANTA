"""SAMANTA: Python dependency intelligence toolkit.

SAMANTA records how application code calls into third-party libraries, stores
those interactions as JSON "tapes", replays them against the currently
installed library versions and reports behavioural differences.

Public API (details: docs/api-reference.md)::

    import samanta

    with samanta.record(packages=["packaging"]) as recorder:
        ...  # run code that uses the packages
    tape = recorder.tape          # samanta.Tape
    tape.save("my.tape.json")

    report = samanta.replay(samanta.load_tape("my.tape.json"))
    comparison = samanta.compare(tape_a, tape_b)
    surface = samanta.analyze_surface(".")       # SURFACE: APIs the project uses
    floor = samanta.analyze_floor(".")           # FLOOR: are the minimum versions right?

PYTEST_DONT_REWRITE: SAMANTA's pytest plugin needs no assertion rewriting, and
under ``samanta record -- pytest`` this package is imported before pytest starts.
"""

__version__ = "0.2.0.dev0"

from typing import Any

# Imported on first use (PEP 562), so that ``samanta --version`` and commands
# that need only part of the package start quickly.
_LAZY = {
    "TapeComparison": ("samanta.core.comparator", "TapeComparison"),
    "compare": ("samanta.core.comparator", "compare_tapes"),
    "Recorder": ("samanta.core.recorder", "Recorder"),
    "record": ("samanta.core.recorder", "record"),
    "ReplayReport": ("samanta.core.replay", "ReplayReport"),
    "replay": ("samanta.core.replay", "replay_tape"),
    "Tape": ("samanta.storage.tape", "Tape"),
    "load_tape": ("samanta.storage.tape", "load_tape"),
    "analyze_surface": ("samanta.analyzers.api_surface", "analyze_surface"),
    "analyze_floor": ("samanta.analyzers.dependency_floor", "analyze_floor"),
}


def __getattr__(name: str) -> Any:
    try:
        module_name, attribute = _LAZY[name]
    except KeyError:
        raise AttributeError(f"module 'samanta' has no attribute {name!r}") from None
    import importlib

    value = getattr(importlib.import_module(module_name), attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY))


__all__ = [
    "__version__",
    "Recorder",
    "ReplayReport",
    "Tape",
    "TapeComparison",
    "analyze_floor",
    "analyze_surface",
    "compare",
    "load_tape",
    "record",
    "replay",
]
