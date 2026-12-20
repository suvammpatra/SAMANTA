"""The replay engine: re-execute recorded calls against installed libraries.

For each replayable call in a tape, SAMANTA resolves the target, rebuilds the
recorded arguments, calls it again and compares the new outcome with the
recorded one. This answers "does the library installed *now* behave the way
it did when the tape was recorded?", e.g. after an upgrade.

Safety (details in docs/replay-safety.md):

* Calls whose recording shows side effects outside the allowed categories
  (default: only file reads) are skipped, and a guard aborts disallowed
  operations attempted during replay (audit hooks, see core/effects.py).
* Targets are resolved strictly inside the packages the tape was recorded
  for: every step of the qualified name must be a class defined there, and
  the final callable must be defined there too. Argument decoding never
  imports modules or executes code.
* Calls on objects (instance methods) are replayed on the live object that
  replaying an earlier call produced, only after checking that its current
  state matches the state recorded just before the original call.

Replay still executes library code with recorded arguments: only replay tapes
you trust. ``--isolate`` (core/isolation.py) runs replay in a child process.
"""

from __future__ import annotations

import fnmatch
import importlib
import inspect
import types
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from samanta.core import effects
from samanta.core.comparator import Difference, diff_call, diff_encoded, package_changes
from samanta.core.instrumentation import module_matches
from samanta.core.outcome import CallResult, encode_outcome, encode_warnings, invoke
from samanta.core.serializer import TAG, Encoder, NotReconstructable, decode, describe_error
from samanta.storage.metadata import clear_caches, package_versions
from samanta.storage.tape import Tape

MATCH = "match"
CHANGED = "changed"
SKIPPED = "skipped"
NONDETERMINISTIC = "nondeterministic"
BLOCKED = "blocked"
ERROR = "error"
TIMEOUT = "timeout"  # --isolate only
CRASHED = "crashed"  # --isolate only
STATUSES = (MATCH, CHANGED, NONDETERMINISTIC, BLOCKED, ERROR, TIMEOUT, CRASHED, SKIPPED)
# Statuses meaning "the call did not behave as recorded, or could not be checked".
FAILING_STATUSES = (CHANGED, ERROR, TIMEOUT, CRASHED)

_CALLABLE_KINDS = {"function", "method", "constructor", "staticmethod", "classmethod"}


@dataclass
class ReplayedCall:
    call_id: Any
    target: Any
    status: str
    reason: str | None = None
    differences: list[Difference] = field(default_factory=list)
    outcome: dict[str, Any] | None = None
    effects: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.call_id,
            "target": self.target,
            "status": self.status,
            "reason": self.reason,
            "differences": [d.to_dict() for d in self.differences],
            "outcome": self.outcome,
            "effects": self.effects,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReplayedCall:
        return cls(
            call_id=data["id"],
            target=data["target"],
            status=data["status"],
            reason=data.get("reason"),
            differences=[Difference(d["path"], d["expected"], d["actual"]) for d in data.get("differences", [])],
            outcome=data.get("outcome"),
            effects=data.get("effects"),
        )


@dataclass
class ReplayReport:
    tape: str
    results: list[ReplayedCall]
    package_changes: list[dict[str, Any]]
    allowed_effects: list[str] = field(default_factory=lambda: sorted(effects.DEFAULT_REPLAY_ALLOW))
    isolated: bool = False
    notes: list[str] = field(default_factory=list)

    def count(self, status: str) -> int:
        return sum(1 for result in self.results if result.status == status)

    @property
    def has_differences(self) -> bool:
        """True when a call behaved differently, or could not be checked (error, timeout, crash)."""
        return any(result.status in FAILING_STATUSES for result in self.results)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tape": self.tape,
            "isolated": self.isolated,
            "allowed_effects": self.allowed_effects,
            "package_changes": self.package_changes,
            "summary": {status: self.count(status) for status in STATUSES},
            "has_differences": self.has_differences,
            "notes": self.notes,
            "results": [r.to_dict() for r in self.results],
        }


@dataclass(frozen=True)
class ReplayOptions:
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    check_determinism: bool = False
    strict: bool = False
    allow: frozenset[str] = effects.DEFAULT_REPLAY_ALLOW

    def to_dict(self) -> dict[str, Any]:
        return {
            "include": list(self.include),
            "exclude": list(self.exclude),
            "check_determinism": self.check_determinism,
            "strict": self.strict,
            "allow": sorted(self.allow),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReplayOptions:
        return cls(
            include=tuple(data.get("include", ())),
            exclude=tuple(data.get("exclude", ())),
            check_determinism=bool(data.get("check_determinism", False)),
            strict=bool(data.get("strict", False)),
            allow=frozenset(data.get("allow", effects.DEFAULT_REPLAY_ALLOW)),
        )


class _TargetMissing(Exception):
    pass


class _TargetRefused(Exception):
    pass


def replay_tape(
    tape: Tape,
    *,
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
    check_determinism: bool = False,
    strict: bool = False,
    allow: Iterable[str] = effects.DEFAULT_REPLAY_ALLOW,
    isolate: bool = False,
    timeout: float | None = None,
) -> ReplayReport:
    """Replay every replayable call in ``tape`` in this process and compare outcomes.

    ``include``/``exclude`` are ``fnmatch`` patterns matched against call
    targets such as ``"packaging.version:Version.__init__"``. With
    ``check_determinism`` stateless calls are executed twice; calls whose two
    replays disagree are reported as nondeterministic instead of changed.
    ``strict`` also compares private attributes of returned objects.
    ``allow`` lists side-effect categories replay may perform (see
    :mod:`samanta.core.effects`); the default allows file reads only.
    ``isolate`` runs the calls in a child process, and ``timeout`` (seconds,
    isolation only) bounds each call; see :mod:`samanta.core.isolation`.
    """
    options = ReplayOptions(tuple(include), tuple(exclude), check_determinism, strict, effects.validate_categories(allow))
    if isolate:
        from samanta.core.isolation import replay_isolated

        return replay_isolated(tape, options, timeout)
    if timeout is not None:
        raise ValueError("a per-call timeout needs isolate=True (an in-process call cannot be interrupted safely)")
    report = new_report(tape, options)
    session = ReplaySession(tape, options)
    for call in tape.calls:
        report.results.append(session.replay_call(call))
    return report


def new_report(tape: Tape, options: ReplayOptions, isolated: bool = False) -> ReplayReport:
    clear_caches()
    return ReplayReport(
        tape=str(tape.path or "<in-memory tape>"),
        results=[],
        package_changes=package_changes(tape.metadata.get("packages", {}), package_versions(tape.packages)),
        allowed_effects=sorted(options.allow),
        isolated=isolated,
    )


class ReplaySession:
    """Replays the calls of one tape in order, keeping objects later calls need."""

    def __init__(self, tape: Tape, options: ReplayOptions) -> None:
        self.tape = tape
        self.options = options
        self.encoder = Encoder(tape.limits)
        self.packages = tape.packages
        self.capture_warnings = tape.capture_warnings
        self.blocked_categories = frozenset(effects.CATEGORIES) - options.allow
        self.live: dict[Any, Any] = {}
        self.needed = referenced_producers(tape.calls)

    def replay_call(self, call: dict[str, Any]) -> ReplayedCall:
        try:
            return self._replay_call(call)
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # malformed tape data or a SAMANTA bug: report per call, keep going
            return ReplayedCall(call.get("id"), call.get("target"), ERROR, f"SAMANTA could not replay this call: {describe_error(exc)}")

    # -- one call --------------------------------------------------------------
    def _replay_call(self, call: dict[str, Any]) -> ReplayedCall:
        options = self.options
        call_id, target, kind = call["id"], call["target"], call["kind"]

        def skipped(reason: str) -> ReplayedCall:
            return ReplayedCall(call_id, target, SKIPPED, reason)

        if options.include and not any(fnmatch.fnmatchcase(target, pattern) for pattern in options.include):
            return skipped("not matched by --include")
        if any(fnmatch.fnmatchcase(target, pattern) for pattern in options.exclude):
            return skipped("matched by --exclude")
        replay_info = call.get("replay") or {}
        if not replay_info.get("replayable"):
            return skipped(replay_info.get("reason") or "not replayable")
        if kind not in _CALLABLE_KINDS:
            return skipped(f"unknown call kind {kind!r}")
        if call["outcome"].get("status") not in ("returned", "raised"):
            return skipped(f"recorded outcome is {call['outcome'].get('status')!r}")
        recorded_effects = call.get("effects")
        if recorded_effects is not None:
            disallowed = [c for c in effects.CATEGORIES if c in recorded_effects and c not in options.allow]
            if disallowed:
                return skipped(
                    f"side effects not allowed during replay: {effects.describe_effects(recorded_effects, disallowed)}; "
                    f"use --allow {disallowed[0]} to replay it"
                )

        module_name, _, qualname = target.partition(":")
        if not module_matches(module_name, self.packages):
            return skipped(f"target module {module_name!r} is outside the tape's recorded packages")
        try:
            func, owner = resolve_target(module_name, qualname, kind, self.packages)
        except _TargetRefused as exc:
            return skipped(f"refused: {exc}")
        except _TargetMissing as exc:
            difference = Difference("target", "callable present", f"unavailable: {exc}")
            return ReplayedCall(call_id, target, CHANGED, "target no longer resolves", [difference])

        uses_live = kind == "method" or _mentions_producer([call["args"], call["kwargs"], call.get("receiver")])
        try:
            receiver = self._receiver(call, kind, owner)
            decode(call["args"], self._resolve)
            decode(call["kwargs"], self._resolve)
        except NotReconstructable as exc:
            return skipped(f"cannot rebuild inputs: {exc}")

        first = self._execute(call, func, kind, receiver)
        if first.error is not None:
            return ReplayedCall(call_id, target, ERROR, first.error)
        if first.blocked:
            return self._blocked(call, first)

        differences = diff_call(call, first.actual, strict=options.strict)
        if options.check_determinism and not uses_live:
            second = self._execute(call, func, kind, receiver)
            if second.error is None and not second.blocked:
                unstable = diff_call(first.actual, second.actual, strict=options.strict)
                if unstable:
                    return ReplayedCall(
                        call_id, target, NONDETERMINISTIC, f"two replays disagree ({unstable[0].describe()})",
                        differences, first.actual["outcome"], first.actual["effects"],
                    )
        if call_id in self.needed and first.produced is not _NOTHING:
            self.live[call_id] = first.produced
        status = CHANGED if differences else MATCH
        return ReplayedCall(call_id, target, status, None, differences, first.actual["outcome"], first.actual["effects"])

    def _receiver(self, call: dict[str, Any], kind: str, owner: type | None) -> Any:
        if kind == "classmethod":
            receiver = decode(call["receiver"], self._resolve)
            if not (isinstance(receiver, type) and owner is not None and issubclass(receiver, owner)):
                raise NotReconstructable(f"class receiver {receiver!r} is not {owner!r} or a subclass of it")
            return receiver
        if kind == "method":
            receiver = decode(call["receiver"], self._resolve)
            if owner is not None and not isinstance(receiver, owner):
                raise NotReconstructable(f"rebuilt receiver is a {type(receiver).__qualname__}, not a {owner.__qualname__}")
            return receiver
        return None

    def _resolve(self, call_id: Any, summary: dict[str, Any]) -> Any:
        """Live object produced by replaying call ``call_id``, if it still matches ``summary``."""
        if call_id not in self.live:
            raise NotReconstructable(f"the object produced by call #{call_id} is not available (that call was not replayed successfully)")
        obj = self.live[call_id]
        current = self.encoder.encode(obj)
        mismatch = diff_encoded(summary, current, "object", strict=self.options.strict)
        if mismatch:
            raise NotReconstructable(
                f"the object rebuilt from call #{call_id} no longer matches the recorded state ({mismatch[0].describe()})"
            )
        return obj

    def _execute(self, call: dict[str, Any], func: Any, kind: str, receiver: Any) -> _Execution:
        args, kwargs = decode(call["args"], self._resolve), decode(call["kwargs"], self._resolve)
        if kind in ("method", "classmethod"):
            args = [receiver, *args]
        monitor = effects.EffectMonitor(block=self.blocked_categories)
        with effects.monitoring(monitor):
            result: CallResult = invoke(func, args, kwargs, self.capture_warnings)
        error = result.exception
        if isinstance(error, KeyboardInterrupt) and not _recorded_exception_is(call, "builtins.KeyboardInterrupt"):
            raise error  # Ctrl+C during replay stops the replay
        try:
            outcome = encode_outcome(result, self.encoder)
            actual: dict[str, Any] = {
                "outcome": outcome,
                "warnings": encode_warnings(result.warnings, self.encoder),
                "effects": _scrubbed_effects(monitor, self.encoder),
            }
            if kind == "method":
                actual["receiver_after"] = self.encoder.encode(receiver)
        except Exception as exc:
            return _Execution(error=f"the new outcome could not be encoded: {describe_error(exc)}")
        produced = result.value if error is None else _NOTHING
        return _Execution(actual=actual, blocked=list(monitor.blocked), produced=produced)

    def _blocked(self, call: dict[str, Any], execution: _Execution) -> ReplayedCall:
        recorded = call.get("effects")
        first = execution.blocked[0]
        if recorded is not None:
            # The recording knew this call's side effects, and the blocked category was
            # not among them: the library now does something new.
            difference = Difference("effects", sorted(recorded), f"new side effect attempted (blocked): {first}")
            return ReplayedCall(
                call["id"], call["target"], CHANGED, "attempted a side effect not seen during recording",
                [difference], execution.actual["outcome"], execution.actual["effects"],
            )
        return ReplayedCall(
            call["id"], call["target"], BLOCKED,
            f"blocked {first} (side effects were not recorded for this call; use --allow to permit)",
            [], execution.actual["outcome"], execution.actual["effects"],
        )


_NOTHING = object()


@dataclass
class _Execution:
    actual: dict[str, Any] = field(default_factory=dict)
    blocked: list[str] = field(default_factory=list)
    produced: Any = _NOTHING
    error: str | None = None


def _scrubbed_effects(monitor: effects.EffectMonitor, encoder: Encoder) -> dict[str, Any]:
    summary = effects.summarize(monitor)
    for entry in summary.values():
        entry["examples"] = [encoder.scrub(example) for example in entry["examples"]]
    return summary


def _recorded_exception_is(call: dict[str, Any], class_name: str) -> bool:
    outcome = call.get("outcome") or {}
    return outcome.get("status") == "raised" and (outcome.get("exception") or {}).get("class") == class_name


def _mentions_producer(data: Any) -> bool:
    if isinstance(data, list):
        return any(_mentions_producer(item) for item in data)
    if isinstance(data, dict):
        if data.get(TAG) == "object" and "produced_by" in data:
            return True
        return any(_mentions_producer(value) for value in data.values())
    return False


def referenced_producers(calls: Iterable[dict[str, Any]]) -> set[Any]:
    """Ids of calls whose results later calls use as receivers or arguments."""
    found: set[Any] = set()

    def walk(data: Any) -> None:
        if isinstance(data, list):
            for item in data:
                walk(item)
        elif isinstance(data, dict):
            if data.get(TAG) == "object" and "produced_by" in data:
                found.add(data["produced_by"])
            for value in data.values():
                walk(value)

    for call in calls:
        if isinstance(call, dict):
            walk([call.get("receiver"), call.get("args"), call.get("kwargs")])
    return found


def resolve_target(module_name: str, qualname: str, kind: str, packages: Sequence[str]) -> tuple[Any, type | None]:
    """Find the callable for ``module:qualname`` strictly inside ``packages``.

    Returns ``(callable, owner_class)``. Raises ``_TargetMissing`` when the name
    no longer exists (a behaviour change) and ``_TargetRefused`` when it
    resolves to something outside the recorded packages (a malformed or
    tampered tape).
    """
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise _TargetMissing(f"cannot import {module_name}: {exc}") from exc
    parts = qualname.split(".")
    if not qualname or any(not part.isidentifier() for part in parts):
        raise _TargetRefused(f"{qualname!r} is not a qualified Python name")
    if kind == "constructor":
        if parts[-1] != "__init__":
            raise _TargetRefused(f"constructor target {qualname!r} does not end in __init__")
        parts = parts[:-1]
    container_parts = parts if kind == "constructor" else parts[:-1]
    obj: Any = module
    owner: type | None = None
    for part in container_parts:
        obj = _lookup_member(obj, part, f"{module_name}:{qualname}")
        if not isinstance(obj, type):
            raise _TargetRefused(f"{part!r} in {module_name}:{qualname} is not a class")
        _require_inside(obj, packages, module_name, qualname)
        owner = obj
    if kind == "constructor":
        if owner is None:
            raise _TargetRefused(f"constructor target {qualname!r} names no class")
        return owner, owner
    member = _lookup_member(obj, parts[-1], f"{module_name}:{qualname}")
    if isinstance(member, (staticmethod, classmethod)):
        member = member.__func__
    if not isinstance(member, (types.FunctionType, types.BuiltinFunctionType, types.MethodDescriptorType)):
        raise _TargetRefused(f"{module_name}:{qualname} is a {type(member).__name__}, not a function")
    _require_inside(member, packages, module_name, qualname)
    if kind in ("method", "classmethod", "staticmethod") and owner is None:
        raise _TargetRefused(f"{kind} target {qualname!r} names no class")
    return member, owner


def _lookup_member(container: Any, name: str, full: str) -> Any:
    if isinstance(container, types.ModuleType):
        try:
            return getattr(container, name)
        except AttributeError as exc:
            raise _TargetMissing(f"{full} ({exc})") from exc
    try:
        return inspect.getattr_static(container, name)
    except AttributeError as exc:
        raise _TargetMissing(f"{full} ({exc})") from exc


def _require_inside(obj: Any, packages: Sequence[str], module_name: str, qualname: str) -> None:
    defined_in = getattr(obj, "__module__", None)
    if not isinstance(defined_in, str) or not module_matches(defined_in, packages):
        raise _TargetRefused(f"{module_name}:{qualname} resolves to an object defined in {defined_in!r}, outside the recorded packages")
