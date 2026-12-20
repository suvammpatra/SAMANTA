"""The recording engine.

A :class:`Recorder` instruments the configured packages, turns every
first-party → third-party call into a JSON-safe call record, and produces a
:class:`~samanta.storage.tape.Tape` when stopped.

Only one recorder can be active per process because instrumentation patches
process-global module and class attributes.
"""

from __future__ import annotations

import datetime as dt
import inspect
import itertools
import os
import sys
import threading
import traceback
import types
import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from samanta.core import effects
from samanta.core.instrumentation import FrameClassifier, Instrumenter, suppressed
from samanta.core.outcome import CallResult, WarningCapture, WarningDisplay, encode_outcome, encode_warnings
from samanta.core.serializer import TAG, Encoder, NotReconstructable, SerializerLimits, describe_error, qualified_name, reconstruct_error
from samanta.storage.metadata import environment_metadata, package_versions
from samanta.storage.tape import Tape

_ACTIVE: Recorder | None = None
_ACTIVE_LOCK = threading.Lock()

_MISSING = object()

DEFAULT_MAX_CALLS = 100_000

# Lazy one-shot iterators: their contents are produced only when consumed, so
# the recorded "return value" says nothing comparable about the library's behaviour.
_LAZY_RESULT_TYPES = (types.GeneratorType, types.AsyncGeneratorType, types.CoroutineType)


@dataclass(slots=True)
class CallToken:
    """Per-call state passed from :meth:`Recorder.before` to :meth:`Recorder.after`."""

    record: dict[str, Any] | None
    kind: str
    receiver: Any
    capture_warnings: bool
    is_async: bool
    monitor: effects.EffectMonitor | None = None


@dataclass(slots=True)
class _Origin:
    call_id: int
    ref: Any  # weakref.ref, or None for objects that cannot be weakly referenced
    kind: type


class RecordingError(RuntimeError):
    """Raised for invalid recorder usage (e.g. starting two recorders at once)."""


def active_recorder() -> Recorder | None:
    return _ACTIVE


def validate_packages(packages: Iterable[str]) -> list[str]:
    """Check that package names are importable top-level names SAMANTA may instrument."""
    result: list[str] = []
    for name in packages:
        if not isinstance(name, str) or not name:
            raise RecordingError(f"invalid package name: {name!r}")
        if not all(part.isidentifier() for part in name.split(".")):
            raise RecordingError(f"{name!r} is not an importable module name (use the import name, e.g. 'yaml' not 'PyYAML')")
        top = name.split(".")[0]
        if top == "samanta":
            raise RecordingError("SAMANTA cannot record itself")
        if top in sys.stdlib_module_names:
            raise RecordingError(f"{name!r} is part of the standard library; SAMANTA records third-party packages only")
        if name not in result:
            result.append(name)
    if not result:
        raise RecordingError("no packages to record: configure 'packages' in samanta.toml or pass --package")
    return result


class Recorder:
    """Record calls from project code into the given third-party packages.

    Parameters
    ----------
    packages:
        Import names of the packages to instrument (``"requests"``, ``"yaml"``).
    project_roots:
        Directories containing first-party code. Calls are recorded only when
        their immediate caller lives under one of these (and outside
        site-packages / the standard library). Defaults to the current directory.
    limits:
        Serialization bounds; see :class:`SerializerLimits`.
    capture_warnings:
        Record warnings raised during each call (they are still shown normally).
    capture_effects:
        Observe each call's side effects (file writes, network, subprocesses,
        databases, environment changes) through audit hooks; replay uses them
        to decide what is safe to re-execute.
    max_calls:
        Stop recording new calls after this many (memory bound); the tape
        reports how many were dropped.
    command:
        Optional description of what was run, stored in the tape metadata.
    """

    def __init__(
        self,
        packages: Iterable[str],
        *,
        project_roots: Iterable[str | os.PathLike[str]] | None = None,
        limits: SerializerLimits | None = None,
        capture_warnings: bool = True,
        capture_effects: bool = True,
        max_calls: int = DEFAULT_MAX_CALLS,
        command: list[str] | None = None,
    ) -> None:
        if isinstance(max_calls, bool) or not isinstance(max_calls, int) or max_calls < 1:
            raise ValueError(f"max_calls must be a positive integer, got {max_calls!r}")
        self.packages = validate_packages(packages)
        roots = list(project_roots) if project_roots is not None else [Path.cwd()]
        self.project_roots = [Path(root).resolve() for root in roots]
        self.limits = limits or SerializerLimits()
        self.encoder = Encoder(self.limits, origin_of=self._origin_of)
        self.capture_warnings = capture_warnings
        self.capture_effects = capture_effects
        self.max_calls = max_calls
        self.dropped_calls = 0
        self.command = redact_command(command, self.encoder) if command is not None else None
        self.context: str | None = None
        self.tape: Tape | None = None
        self.calls: list[dict[str, Any]] = []
        self.errors: list[dict[str, Any]] = []
        self._in_flight: dict[int, dict[str, Any]] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._stack = threading.local()
        self._signatures: dict[str, list[str] | None] = {}
        self._origins: dict[int, _Origin] = {}
        self._replayable_producers: set[int] = set()
        self._warning_display = WarningDisplay(on_error=lambda exc: self._report_error("<warnings>", "display-warning", exc))
        self._started_at: dt.datetime | None = None
        self._classifier = FrameClassifier(self.project_roots)
        self._instrumenter = Instrumenter(self.packages, self, self._classifier)

    # -- lifecycle ------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._instrumenter.active

    def start(self) -> Recorder:
        global _ACTIVE
        with _ACTIVE_LOCK:
            if _ACTIVE is not None:
                raise RecordingError("another SAMANTA recording is already active in this process")
            if self.tape is not None:
                raise RecordingError("this recorder has already produced a tape; create a new Recorder")
            _ACTIVE = self
        self._started_at = dt.datetime.now(dt.UTC)
        try:
            self._instrumenter.install()
        except BaseException:
            with _ACTIVE_LOCK:
                _ACTIVE = None
            raise
        return self

    def stop(self) -> Tape:
        global _ACTIVE
        if not self.running:
            raise RecordingError("recorder is not running")
        problems = self._instrumenter.uninstall()
        finished_at = dt.datetime.now(dt.UTC)
        with _ACTIVE_LOCK:
            if _ACTIVE is self:
                _ACTIVE = None
        with self._lock:
            calls = list(self.calls)
            for record in self._in_flight.values():
                incomplete = dict(record)
                incomplete["outcome"] = {"status": "incomplete"}
                incomplete["warnings"] = None
                calls.append(incomplete)
            self._in_flight.clear()
        calls.sort(key=lambda call: call["id"])
        for problem in problems:
            self.errors.append({"phase": "uninstall", "error": problem})
        metadata = {
            "created_at": (self._started_at or finished_at).isoformat(),
            "finished_at": finished_at.isoformat(),
            "command": self.command,
            "project_roots": [str(root) for root in self.project_roots],
            "packages": package_versions(self.packages),
            "environment": environment_metadata(),
            "limits": self.limits.to_dict(),
            "capture_warnings": self.capture_warnings,
            "capture_effects": self.capture_effects,
            "max_calls": self.max_calls,
            "dropped_calls": self.dropped_calls,
        }
        instrumentation = {
            "modules": sorted(self._instrumenter.instrumented_modules),
            "wrapped_count": len(self._instrumenter.wrapped_targets),
            "skipped": [{"target": target, "reason": reason} for target, reason in sorted(self._instrumenter.skipped.items())],
        }
        self.tape = Tape(metadata=metadata, calls=calls, instrumentation=instrumentation, errors=list(self.errors))
        return self.tape

    def __enter__(self) -> Recorder:
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        if self.running:
            self.stop()

    # -- call handling (called from instrumentation wrappers) ---------------------
    def before(self, original: Any, target: str, kind: str, owner: type | None, args: tuple[Any, ...], kwargs: dict[str, Any], caller: types.FrameType) -> CallToken:
        record: dict[str, Any] | None = None
        with self._lock:
            over_limit = len(self.calls) + len(self._in_flight) >= self.max_calls
            if over_limit:
                self.dropped_calls += 1
        if not over_limit:
            with suppressed():
                try:
                    record = self._describe_call(original, target, kind, owner, args, kwargs, caller)
                except Exception as exc:  # a SAMANTA bug must not break the user's program; it is reported in the tape
                    self._report_error(target, "encode-arguments", exc)
                    record = None
        is_async = inspect.iscoroutinefunction(original)
        monitor = None
        if record is not None:
            with self._lock:
                self._in_flight[record["id"]] = record
            if not is_async:
                self._push(record)
                if self.capture_effects:
                    # Async calls interleave with other tasks in the same thread, so their
                    # effects cannot be attributed; they are recorded as unknown (null).
                    monitor = effects.EffectMonitor()
                    effects.push(monitor)
        receiver = args[0] if kind in ("constructor", "method") and args else None
        return CallToken(record, kind, receiver, self.capture_warnings and not is_async, is_async, monitor)

    def after(self, token: CallToken, value: Any, error: BaseException | None, capture: WarningCapture | None, duration: float) -> None:
        if token.monitor is not None:
            effects.pop(token.monitor)
        captured = capture.captured if capture is not None else None
        record = token.record
        if record is not None:
            if not token.is_async:
                self._pop(record)
            result = CallResult(value, error, captured, duration)
            with suppressed():
                try:
                    produced = token.receiver if token.kind == "constructor" else value
                    if token.kind == "constructor" and token.receiver is not None:
                        outcome = encode_outcome(result, self.encoder, value=token.receiver, use_value=True)
                    else:
                        outcome = encode_outcome(result, self.encoder)
                    record["outcome"] = outcome
                    record["warnings"] = encode_warnings(captured, self.encoder)
                    record["effects"] = self._effects(token.monitor)
                    if token.kind == "method" and token.receiver is not None:
                        record["receiver_after"] = self.encoder.encode(token.receiver)
                    record["duration_ms"] = round(duration * 1000, 4)
                    if outcome["status"] == "returned":
                        if token.kind != "constructor" and isinstance(value, _LAZY_RESULT_TYPES) and record["replay"]["replayable"]:
                            record["replay"] = {
                                "replayable": False,
                                "reason": f"returned a lazy {type(value).__name__}; its contents were not consumed or recorded",
                            }
                        self._register_origin(produced, record, outcome)
                except Exception as exc:
                    self._report_error(record["target"], "encode-outcome", exc)
                    record["outcome"] = {"status": "unrecorded", "reason": f"outcome could not be encoded: {exc!r}"}
                    record["warnings"] = None
            with self._lock:
                self._in_flight.pop(record["id"], None)
                self.calls.append(record)
        self._warning_display.show(captured)
        if capture is not None and capture.foreign:
            # Raised by other threads while this call was captured: not this call's
            # warnings, but the user must still see them.
            self._warning_display.show(capture.foreign)

    def _effects(self, monitor: effects.EffectMonitor | None) -> dict[str, Any] | None:
        if monitor is None:
            return None
        summary = effects.summarize(monitor)
        for entry in summary.values():
            entry["examples"] = [self.encoder.scrub(example) for example in entry["examples"]]
        return summary

    # -- object origins (for replaying calls on objects) ------------------------
    def _register_origin(self, obj: Any, record: dict[str, Any], outcome: dict[str, Any]) -> None:
        value = outcome.get("value")
        if not (isinstance(value, dict) and value.get(TAG) == "object") or self._origin_of(obj) is not None:
            return  # only library objects SAMANTA summarises, and only their first producer
        if record["replay"]["replayable"]:
            self._replayable_producers.add(record["id"])
        key = id(obj)
        try:
            ref: Any = weakref.ref(obj, lambda dead, key=key: self._forget_origin(key, dead))
        except TypeError:
            ref = None  # not weak-referenceable: identity is confirmed by state comparison at replay
        with self._lock:
            self._origins[key] = _Origin(record["id"], ref, type(obj))

    def _forget_origin(self, key: int, dead_ref: Any) -> None:
        with self._lock:
            entry = self._origins.get(key)
            if entry is not None and entry.ref is dead_ref:
                del self._origins[key]

    def _origin_of(self, obj: Any) -> int | None:
        entry = self._origins.get(id(obj))
        if entry is None or type(obj) is not entry.kind:
            return None
        if entry.ref is not None and entry.ref() is not obj:
            return None
        return entry.call_id

    def _producer_check(self, call_id: Any, summary: dict[str, Any]) -> Any:
        if call_id in self._replayable_producers:
            return summary  # stands in for the object that replay will rebuild
        raise NotReconstructable(f"object was produced by call #{call_id}, which is not replayable")

    def _describe_call(self, original: Any, target: str, kind: str, owner: type | None, args: tuple[Any, ...], kwargs: dict[str, Any], caller: types.FrameType) -> dict[str, Any]:
        encoder = self.encoder
        receiver: Any = _MISSING
        positional = args
        if kind in ("method", "classmethod", "constructor") and args:
            receiver, positional = args[0], args[1:]
        names = self._positional_names(original, target, kind)

        encoded_args = []
        for index, value in enumerate(positional):
            name = names[index] if names is not None and index < len(names) else None
            encoded_args.append(encoder.redacted() if name and encoder.is_sensitive_key(name) else encoder.encode(value))
        encoded_kwargs = {
            key: encoder.redacted() if encoder.is_sensitive_key(key) else encoder.encode(value) for key, value in kwargs.items()
        }

        if receiver is _MISSING:
            encoded_receiver = None
        elif kind == "constructor":
            encoded_receiver = {"$type": "instance-under-construction", "class": qualified_name(type(receiver))}
        else:
            encoded_receiver = encoder.encode(receiver)

        stack = getattr(self._stack, "ids", None)
        record: dict[str, Any] = {
            "id": next(self._ids),
            "parent_id": stack[-1] if stack else None,
            "target": target,
            "kind": kind,
            "context": self.context,
            "thread": threading.current_thread().name,
            "caller": {
                "file": self._display_path(caller.f_code.co_filename),
                "line": caller.f_lineno,
                "function": caller.f_code.co_name,
            },
            "receiver": encoded_receiver,
            "args": encoded_args,
            "kwargs": encoded_kwargs,
        }
        if positional and (names is None or len(positional) > len(names)):
            # Some positional values (C functions without a signature, or *args)
            # have no parameter name, so name-based redaction could not apply to them.
            record["positional_redaction"] = False
        replayable, reason = _replayability(original, target, kind, owner, receiver, record, self._producer_check)
        record["replay"] = {"replayable": replayable, "reason": reason}
        return record

    def _positional_names(self, original: Any, target: str, kind: str) -> list[str] | None:
        if target in self._signatures:
            return self._signatures[target]
        try:
            parameters = list(inspect.signature(original).parameters.values())
        except (TypeError, ValueError):
            names = None  # many C functions have no introspectable signature
        else:
            if kind in ("method", "classmethod", "constructor") and parameters:
                parameters = parameters[1:]
            names = []
            for parameter in parameters:
                if parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD):
                    names.append(parameter.name)
                elif parameter.kind is parameter.VAR_POSITIONAL:
                    break
        self._signatures[target] = names
        return names

    def _display_path(self, filename: str) -> str:
        path = Path(filename)
        for root in self.project_roots:
            try:
                return path.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
        return path.as_posix()

    def _push(self, record: dict[str, Any] | None) -> None:
        if record is None:
            return
        stack = getattr(self._stack, "ids", None)
        if stack is None:
            stack = self._stack.ids = []
        stack.append(record["id"])

    def _pop(self, record: dict[str, Any] | None) -> None:
        if record is None:
            return
        stack = self._stack.ids
        if stack and stack[-1] == record["id"]:
            stack.pop()

    def _report_error(self, target: str, phase: str, exc: BaseException) -> None:
        # Must never raise: it runs inside the user's program, often while handling
        # another failure. The exception's own __str__ may be broken.
        try:
            trace = "".join(traceback.format_exception(exc))
        except Exception as format_error:
            trace = f"<traceback unavailable: {describe_error(format_error)}>"
        entry = {"target": target, "phase": phase, "error": describe_error(exc), "traceback": self.encoder.scrub(trace)}
        with self._lock:
            self.errors.append(entry)


def _replayability(
    original: Any, target: str, kind: str, owner: type | None, receiver: Any, record: dict[str, Any], resolve: Any
) -> tuple[bool, str | None]:
    if kind == "method":
        produced_by = (record.get("receiver") or {}).get("produced_by")
        if produced_by is None:
            return False, "instance method: the receiver was not created by a recorded call, so it cannot be rebuilt"
        reason = reconstruct_error(record["receiver"], resolve)
        if reason:
            return False, f"instance method: {reason}"
    if "<" in target:
        return False, "target is not addressable by name (defined inside a function)"
    if inspect.iscoroutinefunction(original):
        return False, "async calls are recorded but not replayed in this release"
    if inspect.isgeneratorfunction(original) or inspect.isasyncgenfunction(original):
        return False, "generator results are not consumed or recorded"
    if kind == "constructor" and owner is not None and type(receiver) is not owner:
        return False, f"constructor ran for subclass {qualified_name(type(receiver))}, not {qualified_name(owner)}"
    if kind == "classmethod":
        reason = reconstruct_error(record["receiver"], resolve)
        if reason:
            return False, f"class receiver: {reason}"
    for index, value in enumerate(record["args"]):
        reason = reconstruct_error(value, resolve)
        if reason:
            return False, f"argument {index}: {reason}"
    for key, value in record["kwargs"].items():
        reason = reconstruct_error(value, resolve)
        if reason:
            return False, f"argument {key!r}: {reason}"
    return True, None


def redact_command(argv: list[str], encoder: Encoder) -> list[str]:
    """Redact secrets from a recorded command line (``--token X``, ``--password=X``, URLs, tokens)."""
    result: list[str] = []
    redact_next = False
    for arg in argv:
        if redact_next:
            result.append("[REDACTED]")
            redact_next = False
            continue
        if arg.startswith("-") and "=" not in arg and encoder.is_sensitive_key(arg.lstrip("-")):
            redact_next = True
            result.append(arg)
            continue
        if arg.startswith("-") and "=" in arg:
            name, _, _ = arg.partition("=")
            if encoder.is_sensitive_key(name.lstrip("-")):
                result.append(f"{name}=[REDACTED]")
                continue
        result.append(encoder.scrub(arg))
    return result


def record(packages: Iterable[str], **options: Any) -> Recorder:
    """Create a :class:`Recorder`; use it as a context manager to record a block::

        with samanta.record(["packaging"]) as recorder:
            run_my_code()
        recorder.tape.save("run.json")
    """
    return Recorder(packages, **options)
