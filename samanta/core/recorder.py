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
import threading
import traceback
import types
import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from samanta.core import effects
from samanta.core.instrumentation import (
    FrameClassifier,
    Instrumenter,
    proxy_async_generator,
    proxy_generator,
    suppressed,
    warning_attribution_problem,
)
from samanta.core.outcome import CallResult, WarningCapture, WarningDisplay, encode_outcome, encode_warnings
from samanta.core.serializer import TAG, Encoder, NotReconstructable, SerializerLimits, describe_error, object_state, qualified_name, reconstruct_error
from samanta.storage.metadata import environment_metadata, package_versions
from samanta.storage.tape import Tape, package_name_problem

_ACTIVE: Recorder | None = None
_ACTIVE_LOCK = threading.Lock()

_MISSING = object()

DEFAULT_MAX_CALLS = 100_000

# A coroutine returned by a plain (non-async) function: awaited later, elsewhere,
# so its outcome cannot be attributed to the call. Generators are recorded as streams.
_LAZY_RESULT_TYPES = (types.CoroutineType,)


@dataclass(slots=True)
class CallToken:
    """Per-call state passed from :meth:`Recorder.before` to :meth:`Recorder.after`."""

    record: dict[str, Any] | None
    kind: str
    receiver: Any
    capture_warnings: bool
    is_async: bool
    monitor: effects.EffectMonitor | None = None
    threads_before: frozenset[threading.Thread] | None = None


@dataclass(slots=True)
class _Origin:
    call_id: int
    ref: Any  # weakref.ref, or None for objects that cannot be weakly referenced
    kind: type
    path: tuple[tuple[str, Any], ...] = ()  # where the object sits inside the call's result


class RecordingError(RuntimeError):
    """Raised for invalid recorder usage (e.g. starting two recorders at once)."""


def active_recorder() -> Recorder | None:
    return _ACTIVE


def validate_packages(packages: Iterable[str]) -> list[str]:
    """Check that package names are importable top-level names SAMANTA may instrument."""
    result: list[str] = []
    for name in packages:
        problem = package_name_problem(name)
        if problem:
            raise RecordingError(problem)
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
        self._streams: list[_Stream] = []
        self._warning_display = WarningDisplay(on_error=lambda exc: self._report_error("<warnings>", "display-warning", exc))
        self._started_at: dt.datetime | None = None
        self._attribution_problem: str | None = None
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
        self._attribution_problem = warning_attribution_problem() if self.capture_warnings else None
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
            for stream in self._streams:
                stream.freeze()
            self._streams.clear()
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
            "warning_attribution": self._attribution_problem or "ok",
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
        if is_async and record is not None:
            record["async"] = True
        monitor = None
        threads_before = None
        if record is not None:
            with self._lock:
                self._in_flight[record["id"]] = record
            if not is_async:
                self._push(record)
                if self.capture_effects:
                    # Async calls interleave with other tasks in the same thread, so their
                    # effects cannot be attributed; they are recorded as unknown (null).
                    monitor = effects.EffectMonitor()
                    threads_before = frozenset(threading.enumerate())
                    effects.push(monitor)
        receiver = args[0] if kind in ("constructor", "method") and args else None
        return CallToken(record, kind, receiver, self.capture_warnings and not is_async, is_async, monitor, threads_before)

    def after(self, token: CallToken, value: Any, error: BaseException | None, capture: WarningCapture | None, duration: float) -> Any:
        """Finish a call record. Returns what the caller receives: ``value``, or a recording proxy for generators."""
        if token.monitor is not None:
            effects.pop(token.monitor)
        captured = capture.captured if capture is not None else None
        record = token.record
        result_value = value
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
                    started = _threads_started(token)
                    if started:
                        # Effects in those threads were not attributed to this call.
                        record["threads_started"] = started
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
                        if token.kind != "constructor" and type(value) in (types.GeneratorType, types.AsyncGeneratorType):
                            result_value = self._stream(record, value)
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
        return result_value

    def _stream(self, record: dict[str, Any], generator: Any) -> Any:
        """Wrap a returned generator so its items and ending are recorded into ``record["stream"]``."""
        is_async = type(generator) is types.AsyncGeneratorType
        record["stream"] = {"kind": "async-generator" if is_async else "generator", "items": [], "count": 0, "end": None}
        if is_async:
            # Async iteration interleaves with other tasks in this thread: its side
            # effects cannot be attributed, so they are unknown for the whole call.
            record["effects"] = None
        stream = _Stream(self, record, track_effects=self.capture_effects and not is_async)
        with self._lock:
            self._streams.append(stream)
        return (proxy_async_generator if is_async else proxy_generator)(generator, stream)

    def _effects(self, monitor: effects.EffectMonitor | None) -> dict[str, Any] | None:
        if monitor is None:
            return None
        summary = effects.summarize(monitor)
        for entry in summary.values():
            entry["examples"] = [self.encoder.scrub(example) for example in entry["examples"]]
        return summary

    # -- object origins (for replaying calls on objects) ------------------------
    def _register_origin(self, obj: Any, record: dict[str, Any], outcome: dict[str, Any]) -> None:
        """Remember which call produced each library object in a result, and where.

        Objects returned directly, inside (exact) lists, tuples and dicts, and
        in the instance attributes of other such objects are registered with
        the path leading to them, so replay can find the same object in the
        replayed result. Only the first producer of an object is kept.
        """
        found: list[tuple[Any, tuple[tuple[str, Any], ...]]] = []
        _objects_in_result(obj, outcome.get("value"), (), found, self.limits.max_depth, set())
        self._register_found(found, record)

    def _register_found(self, found: list[tuple[Any, tuple[tuple[str, Any], ...]]], record: dict[str, Any]) -> None:
        if not found:
            return
        if record["replay"]["replayable"]:
            self._replayable_producers.add(record["id"])
        for item, path in found:
            if self._origin_of(item) is not None:
                continue
            key = id(item)
            try:
                ref: Any = weakref.ref(item, lambda dead, key=key: self._forget_origin(key, dead))
            except TypeError:
                ref = None  # not weak-referenceable: identity is confirmed by state comparison at replay
            with self._lock:
                self._origins[key] = _Origin(record["id"], ref, type(item), path)

    def _forget_origin(self, key: int, dead_ref: Any) -> None:
        with self._lock:
            entry = self._origins.get(key)
            if entry is not None and entry.ref is dead_ref:
                del self._origins[key]

    def _origin_of(self, obj: Any) -> tuple[int, tuple[tuple[str, Any], ...]] | None:
        entry = self._origins.get(id(obj))
        if entry is None or type(obj) is not entry.kind:
            return None
        if entry.ref is not None and entry.ref() is not obj:
            return None
        return entry.call_id, entry.path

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


class _Stream:
    """Recording state of one generator returned by a recorded call (see instrumentation.proxy_generator)."""

    def __init__(self, recorder: Recorder, record: dict[str, Any], track_effects: bool) -> None:
        self.recorder = recorder
        self.record = record
        self.data: dict[str, Any] = record["stream"]
        self.track_effects = track_effects
        self.monitor: effects.EffectMonitor | None = None
        self.frozen = False

    def resume(self) -> None:
        if not self.frozen and self.track_effects:
            self.monitor = effects.EffectMonitor()
            effects.push(self.monitor)

    def _end_step(self) -> None:
        monitor, self.monitor = self.monitor, None
        if monitor is None:
            return
        effects.pop(monitor)
        if self.frozen:
            return
        with suppressed():
            summary = self.recorder._effects(monitor) or {}
        with self.recorder._lock:
            merged = self.record.get("effects")
            if merged is None:
                return
            for category, entry in summary.items():
                target = merged.setdefault(category, {"count": 0, "examples": []})
                target["count"] += entry["count"]
                for example in entry["examples"]:
                    if len(target["examples"]) < effects.MAX_EXAMPLES and example not in target["examples"]:
                        target["examples"].append(example)

    def pause(self, value: Any) -> None:
        self._end_step()
        if self.frozen:
            return
        recorder = self.recorder
        with suppressed():
            try:
                index = self.data["count"]
                if index < recorder.limits.max_items:
                    encoded = recorder.encoder.encode(value)
                    self.data["items"].append(encoded)
                    found: list[Any] = []
                    _objects_in_result(value, encoded, (("item", index),), found, recorder.limits.max_depth, set())
                    recorder._register_found(found, self.record)
                else:
                    self.data["items_truncated"] = True
                self.data["count"] = index + 1
            except Exception as exc:
                recorder._report_error(self.record["target"], "encode-stream-item", exc)
                self.data["error"] = describe_error(exc)

    def finish(self, status: str, payload: Any) -> None:
        self._end_step()
        if self.frozen or self.data["end"] is not None:
            return
        with suppressed():
            try:
                if status == "raised":
                    self.data["end"] = {"status": "raised", "exception": self.recorder.encoder.encode(payload)}
                else:
                    self.data["end"] = {"status": "returned", "value": self.recorder.encoder.encode(payload)}
            except Exception as exc:
                self.recorder._report_error(self.record["target"], "encode-stream-end", exc)
                self.data["end"] = {"status": "unrecorded", "reason": describe_error(exc)}

    def closed(self) -> None:
        self._end_step()
        if not self.frozen and self.data["end"] is None:
            self.data["end"] = {"status": "closed"}

    def interaction(self, kind: str, value: Any) -> None:
        if not self.frozen:
            self.data.setdefault("interactions", []).append(kind)

    def freeze(self) -> None:
        """Recording stopped: later iteration is no longer recorded."""
        self._end_step()
        if self.data["end"] is None:
            self.data["end"] = {"status": "open"}
        self.frozen = True


def _objects_in_result(
    value: Any, encoded: Any, path: tuple[tuple[str, Any], ...], found: list[Any], depth_left: int, seen: set[int]
) -> None:
    """Collect ``(object, path)`` for library objects summarised in ``encoded``.

    Walks the live value and its encoded form side by side. Only exact list,
    tuple and dict containers and instance state are followed, by direct
    indexing / static attribute reads: no user code runs.
    """
    if depth_left < 0 or not isinstance(encoded, (dict, list)) or id(value) in seen:
        return
    seen.add(id(value))
    kind = type(value)
    if isinstance(encoded, dict) and encoded.get(TAG) == "object":
        found.append((value, path))
        state = encoded.get("state")
        if isinstance(state, dict):
            live_state, error = object_state(value)
            if error is None and live_state:
                for name, item in state.items():
                    if name in live_state:
                        _objects_in_result(live_state[name], item, (*path, ("attr", name)), found, depth_left - 1, seen)
        return
    if kind is list or kind is tuple:
        if isinstance(encoded, list):
            items = encoded
        elif encoded.get(TAG) in ("list", "tuple") and "class" not in encoded and isinstance(encoded.get("items"), list):
            items = encoded["items"]
        else:
            return
        for index, (item, encoded_item) in enumerate(zip(value, items, strict=False)):  # encoded items may be truncated
            _objects_in_result(item, encoded_item, (*path, ("index", index)), found, depth_left - 1, seen)
    elif kind is dict:
        if isinstance(encoded, dict) and TAG not in encoded:
            pairs = list(encoded.items())
        elif isinstance(encoded, dict) and encoded.get(TAG) == "dict" and "class" not in encoded and isinstance(encoded.get("items"), list):
            pairs = [(k, v) for k, v in (p for p in encoded["items"] if isinstance(p, list) and len(p) == 2) if isinstance(k, (str, int)) and not isinstance(k, bool)]
        else:
            return
        for key, encoded_item in pairs:
            if dict.__contains__(value, key):
                _objects_in_result(dict.__getitem__(value, key), encoded_item, (*path, ("key", key)), found, depth_left - 1, seen)


def _threads_started(token: CallToken) -> int:
    if token.monitor is None or token.threads_before is None:
        return 0
    still_running = sum(1 for thread in threading.enumerate() if thread not in token.threads_before)
    return max(token.monitor.threads_started, still_running)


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
