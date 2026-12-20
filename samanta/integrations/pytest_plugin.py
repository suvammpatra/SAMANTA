"""pytest integration.

Installed as a ``pytest11`` entry point, so it is loaded automatically when
SAMANTA is installed, but it does nothing unless asked:

* ``pytest --samanta-record`` records the test session into a tape (packages
  from samanta.toml / ``[tool.samanta]``, or ``--samanta-package``).
* Under ``samanta record -- pytest`` the plugin only labels each recorded call
  with the node id of the test that made it (the ``context`` field).

Recording via the pytest flag starts in ``pytest_configure``: modules imported
by ``conftest.py`` files before that point are instrumented too, but names they
bound with ``from lib import f`` before recording started are not observed. Use
``samanta record -- pytest`` to cover conftest imports as well.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from samanta.core import recorder as recorder_module

_RECORDER_KEY = pytest.StashKey[Any]()
_TAPE_KEY = pytest.StashKey[Any]()


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("samanta", "SAMANTA dependency recording")
    group.addoption("--samanta-record", action="store_true", default=False, help="record third-party calls made by the tests into a SAMANTA tape")
    group.addoption("--samanta-tape", default=None, metavar="NAME", help="tape file name (default: timestamped)")
    group.addoption("--samanta-package", action="append", default=[], metavar="NAME", help="import name to record (repeatable); overrides samanta.toml")


def pytest_configure(config: pytest.Config) -> None:
    if not config.getoption("samanta_record"):
        return
    from samanta.config import ConfigError, load_config
    from samanta.core.recorder import Recorder, RecordingError
    from samanta.storage.tape import new_tape_path

    if recorder_module.active_recorder() is not None:
        raise pytest.UsageError("a SAMANTA recording is already active (samanta record -- pytest records without --samanta-record)")
    try:
        settings = load_config(Path(config.rootpath))
        recorder = Recorder(
            config.getoption("samanta_package") or settings.packages,
            project_roots=settings.project_roots,
            limits=settings.limits,
            capture_warnings=settings.capture_warnings,
            capture_effects=settings.capture_effects,
            max_calls=settings.max_calls,
            command=["pytest", *config.invocation_params.args],
        )
        path = new_tape_path(settings.tape_dir, config.getoption("samanta_tape"))
    except (ConfigError, RecordingError, ValueError) as exc:
        raise pytest.UsageError(f"samanta: {exc}") from exc
    recorder.start()
    config.stash[_RECORDER_KEY] = (recorder, path)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> Any:
    active = recorder_module.active_recorder()
    if active is None:
        yield
        return
    previous = active.context
    active.context = item.nodeid
    try:
        yield
    finally:
        active.context = previous


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    stored = session.config.stash.get(_RECORDER_KEY, None)
    if stored is None:
        return
    recorder, path = stored
    del session.config.stash[_RECORDER_KEY]
    if recorder.running:
        tape = recorder.stop()
        tape.save(path)
        session.config.stash[_TAPE_KEY] = tape


def pytest_unconfigure(config: pytest.Config) -> None:
    # Safety net: never leave instrumentation installed if the session aborted early.
    stored = config.stash.get(_RECORDER_KEY, None)
    if stored is not None and stored[0].running:
        tape = stored[0].stop()
        tape.save(stored[1])


def pytest_terminal_summary(terminalreporter: Any, exitstatus: int, config: pytest.Config) -> None:
    tape = config.stash.get(_TAPE_KEY, None)
    if tape is None:
        return
    terminalreporter.write_sep("-", "SAMANTA")
    terminalreporter.write_line(f"recorded {len(tape.calls)} third-party calls -> {tape.path}")
    if tape.errors:
        terminalreporter.write_line(f"{len(tape.errors)} recording errors; run 'samanta report {tape.path}' for details")
