"""SAMANTA: Python dependency intelligence toolkit.

SAMANTA records how application code calls into third-party libraries, stores
those interactions as JSON "tapes", replays them against the currently
installed library versions and reports behavioural differences.

Public API::

    import samanta

    with samanta.record(packages=["packaging"]) as recorder:
        ...  # run code that uses the packages
    tape = recorder.tape          # samanta.Tape
    tape.save("my.tape.json")

    report = samanta.replay(samanta.load_tape("my.tape.json"))
    comparison = samanta.compare(tape_a, tape_b)

PYTEST_DONT_REWRITE: SAMANTA's pytest plugin needs no assertion rewriting, and
under ``samanta record -- pytest`` this package is imported before pytest starts.
"""

__version__ = "0.1.0.dev0"

from samanta.core.comparator import TapeComparison, compare_tapes as compare
from samanta.core.recorder import Recorder, record
from samanta.core.replay import ReplayReport, replay_tape as replay
from samanta.storage.tape import Tape, load_tape

__all__ = [
    "__version__",
    "Recorder",
    "ReplayReport",
    "Tape",
    "TapeComparison",
    "compare",
    "load_tape",
    "record",
    "replay",
]
