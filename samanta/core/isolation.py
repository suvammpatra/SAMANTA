"""Process-isolated replay (``samanta replay --isolate``).

Replay executes library code. A call that crashes the interpreter (a segfault
in a C extension, ``os._exit``), hangs, or corrupts global state would take
SAMANTA down with it or poison later calls. With isolation the calls run in a
child Python process (the same interpreter and ``sys.path``):

* the parent waits at most ``timeout`` seconds for each call; a call that runs
  longer is reported as ``timeout`` and the child is killed;
* a child that dies mid-call is reported as ``crashed`` (with its exit code and
  the end of its stderr);
* in both cases a fresh child continues with the next call. Objects that
  earlier calls produced are lost with the old child, so calls on them are
  skipped with an explicit reason.

Isolation protects SAMANTA's own process and report from misbehaving calls.
It is **not** a security sandbox: the child has the same user, file system,
network and environment as the parent (side effects are still policed by the
audit-hook guard in :mod:`samanta.core.effects`).

Protocol: the parent sends a JSON job on the child's stdin. The child moves
its original stdout to a private channel, points file descriptor 1 at stderr
(so whatever the library prints cannot corrupt the channel) and writes one
JSON line per event: ``start`` before each call and ``result`` after it. Each
line carries a random per-worker token, so output that reaches the channel
by accident is never taken for an event; malformed events stop the replay
with an error instead of being trusted. (Code running in the child could
still find and write to the channel on purpose: isolation is not a sandbox.)
"""

from __future__ import annotations

import collections
import json
import os
import queue
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import IO, Any

from samanta.core.replay import CRASHED, TIMEOUT, ReplayedCall, ReplayOptions, ReplayReport, ReplaySession, new_report
from samanta.core.serializer import describe_error
from samanta.storage.tape import Tape, load_tape


MARKER = "@@samanta-worker@@"
STARTUP_TIMEOUT = 120.0  # seconds for the child to start and load the tape
STDERR_TAIL_LINES = 20


class IsolationError(RuntimeError):
    """The replay worker could not be started or broke the protocol."""


def replay_isolated(tape: Tape, options: ReplayOptions, timeout: float | None = None) -> ReplayReport:
    """Replay ``tape`` in child processes; see the module docstring."""
    if timeout is not None and timeout <= 0:
        raise ValueError("timeout must be a positive number of seconds")
    report = new_report(tape, options, isolated=True)
    total = len(tape.calls)
    with tempfile.TemporaryDirectory(prefix="samanta-replay-") as scratch:
        tape_path = Path(scratch) / "tape.json"
        # A private copy: the child never reads a file that may change meanwhile.
        Tape(tape.metadata, tape.calls, tape.instrumentation, tape.errors).save(tape_path)
        restarts = 0
        index = 0
        while index < total:
            worker = _Worker(tape_path, options, index)
            try:
                index = worker.run(report, tape.calls, timeout)
            finally:
                worker.close()
            if index < total:
                restarts += 1
        if restarts:
            report.notes.append(f"the replay worker was restarted {restarts} time(s) after a crash or timeout")
    return report


class _Worker:
    def __init__(self, tape_path: Path, options: ReplayOptions, start: int) -> None:
        self.marker = f"{MARKER}{secrets.token_hex(16)} "
        job = {"tape": str(tape_path), "options": options.to_dict(), "start": start, "sys_path": _import_path(), "marker": self.marker}
        try:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "samanta.core.isolation"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=os.getcwd(),
            )
        except OSError as exc:
            raise IsolationError(f"could not start the replay worker: {describe_error(exc)}") from exc
        self.start = start
        self.events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.stderr_tail: collections.deque[str] = collections.deque(maxlen=STDERR_TAIL_LINES)
        self.readers = [
            threading.Thread(target=self._read_events, args=(self.process.stdout,), daemon=True),
            threading.Thread(target=self._read_stderr, args=(self.process.stderr,), daemon=True),
        ]
        for reader in self.readers:
            reader.start()
        assert self.process.stdin is not None
        try:
            self.process.stdin.write(json.dumps(job).encode("utf-8"))
            self.process.stdin.close()
        except OSError:
            pass  # the child died at once: reported when its events stop

    def run(self, report: ReplayReport, tape_calls: list[dict[str, Any]], timeout: float | None) -> int:
        """Collect results into ``report``; return the index of the next call still to replay."""
        current: int | None = None
        deadline = time.monotonic() + STARTUP_TIMEOUT
        next_index = self.start
        while True:
            wait = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                event = self.events.get(timeout=wait)
            except queue.Empty:
                if current is None:
                    raise IsolationError(f"the replay worker did not start within {STARTUP_TIMEOUT:.0f}s{self._stderr_note()}") from None
                self.process.kill()
                report.results.append(self._failure(tape_calls, current, TIMEOUT, f"did not finish within {timeout:g}s; the worker was stopped"))
                return current + 1
            if event is None:  # the child's stdout closed: it exited
                code = self.process.wait()
                if current is None:
                    if next_index >= len(tape_calls):
                        return next_index
                    raise IsolationError(f"the replay worker exited with code {code} before replaying{self._stderr_note()}")
                report.results.append(
                    self._failure(tape_calls, current, CRASHED, f"the replay worker died during this call (exit code {code}){self._stderr_note()}")
                )
                return current + 1
            kind = event.get("event") if isinstance(event, dict) else None
            if kind == "start":
                if event.get("index") != next_index or current is not None:
                    raise IsolationError(f"the replay worker sent an out-of-order event: {str(event)[:200]}")
                current = next_index
                deadline = None if timeout is None else time.monotonic() + timeout
            elif kind == "result":
                if current is None or event.get("index") != current:
                    raise IsolationError(f"the replay worker sent an out-of-order event: {str(event)[:200]}")
                try:
                    report.results.append(ReplayedCall.from_dict(event["result"]))
                except (KeyError, TypeError, ValueError) as exc:
                    raise IsolationError(f"the replay worker sent a malformed result: {describe_error(exc)}") from exc
                current = None
                next_index += 1
                deadline = time.monotonic() + STARTUP_TIMEOUT
            elif kind == "done":
                self.process.wait()
                return next_index
            elif kind == "notes":
                report.notes.extend(str(note) for note in event.get("notes") or [])
            elif kind == "fatal":
                raise IsolationError(f"the replay worker failed: {event.get('error')}")
            else:
                raise IsolationError(f"the replay worker sent an unknown event: {str(event)[:200]}")

    def _failure(self, calls: list[dict[str, Any]], index: int, status: str, reason: str) -> ReplayedCall:
        call = calls[index]
        return ReplayedCall(call.get("id"), call.get("target"), status, reason)

    def _stderr_note(self) -> str:
        for reader in self.readers[1:]:
            reader.join(timeout=2)
        tail = "".join(self.stderr_tail).strip()
        return f"; worker stderr ends with:\n{tail}" if tail else ""

    def _read_events(self, stream: IO[bytes]) -> None:
        for raw in stream:
            line = raw.decode("utf-8", "replace")
            if line.startswith(self.marker):
                try:
                    self.events.put(json.loads(line[len(self.marker):]))
                except json.JSONDecodeError:
                    self.events.put({"event": "fatal", "error": f"unreadable worker message: {line[:200]!r}"})
        self.events.put(None)

    def _read_stderr(self, stream: IO[bytes]) -> None:
        for raw in stream:
            self.stderr_tail.append(raw.decode("utf-8", "replace"))

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        for reader in self.readers:
            reader.join(timeout=5)
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                stream.close()


def _import_path() -> list[str]:
    entries = []
    for entry in sys.path:
        entries.append(os.path.abspath(entry) if entry else os.getcwd())
    return entries


# -- child side -----------------------------------------------------------------
def _worker_main() -> int:
    channel = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)  # library output to fd 1 now goes to stderr, never into the channel
    sys.stdout = sys.stderr

    marker = MARKER + " "

    def emit(event: dict[str, Any]) -> None:
        channel.write(marker + json.dumps(event, ensure_ascii=True) + "\n")
        channel.flush()

    try:
        job = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        marker = str(job["marker"])
        for entry in reversed(job["sys_path"]):
            if entry not in sys.path:
                sys.path.insert(0, entry)
        tape = load_tape(job["tape"])
        session = ReplaySession(tape, ReplayOptions.from_dict(job["options"]))
        start = int(job["start"])
    except Exception as exc:
        emit({"event": "fatal", "error": describe_error(exc)})
        return 2
    notes: list[str] = []
    with session.guarded(notes):
        for index in range(start, len(tape.calls)):
            emit({"event": "start", "index": index})
            result = session.replay_call(tape.calls[index])
            emit({"event": "result", "index": index, "result": result.to_dict()})
    if notes:
        emit({"event": "notes", "notes": notes})
    emit({"event": "done"})
    channel.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(_worker_main())
