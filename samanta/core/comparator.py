"""Deterministic comparison of recorded outcomes.

All comparisons operate on *encoded* data (the JSON-safe form stored in
tapes), so a live replay and a stored tape are compared the same way.

Normalisation applied before comparing, and nothing else:

* memory addresses (``0x7f...``) inside object ``repr`` strings, exception
  messages/arguments and warning messages are ignored;
* ``produced_by`` / ``produced_path`` lineage links (tape-local) are ignored;
* warnings are compared by category and message, not by file/line (which
  legitimately move between library versions);
* side effects are compared by category, ignoring file reads (imports and
  caches read files incidentally) and informational ``native`` (ctypes)
  use; only when both sides recorded them;
* unless ``strict`` is set, private attributes (names starting with ``_``) in
  recorded object state are ignored: they are implementation details (caches,
  internal representations) that change between versions without any change
  in public behaviour. The object's class and ``repr`` are always compared.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass, field
from typing import Any

from samanta.core.serializer import TAG, canonical_json, normalize_repr
from samanta.storage.metadata import version_summary
from samanta.storage.tape import Tape

_ABSENT = "<absent>"


@dataclass(frozen=True)
class Difference:
    path: str
    expected: Any
    actual: Any

    def describe(self) -> str:
        return f"{self.path}: expected {_short(self.expected)}, got {_short(self.actual)}"

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "expected": self.expected, "actual": self.actual}


def _short(value: Any, limit: int = 120) -> str:
    text = value if isinstance(value, str) and value == _ABSENT else canonical_json(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def diff_encoded(expected: Any, actual: Any, path: str = "value", *, strict: bool = False) -> list[Difference]:
    """Structural differences between two encoded values."""
    differences: list[Difference] = []
    _diff(expected, actual, path, differences, strict)
    return differences


def _public_view(obj: dict[str, Any]) -> dict[str, Any]:
    state = obj.get("state")
    if not isinstance(state, dict):
        return obj
    view = dict(obj)
    public = {key: value for key, value in state.items() if not key.startswith("_")}
    if public:
        view["state"] = public
    else:
        del view["state"]
    return view


def _diff(a: Any, b: Any, path: str, out: list[Difference], strict: bool) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        if a.get(TAG) != b.get(TAG):
            out.append(Difference(path, a, b))
            return
        if a.get(TAG) == "object" and not strict:
            a, b = _public_view(a), _public_view(b)
        for key in sorted(set(a) | set(b)):
            if key in ("produced_by", "produced_path"):
                continue
            sub = f"{path}.{key}"
            if key not in a:
                out.append(Difference(sub, _ABSENT, b[key]))
            elif key not in b:
                out.append(Difference(sub, a[key], _ABSENT))
            elif key == "repr" and isinstance(a[key], str) and isinstance(b[key], str):
                if normalize_repr(a[key]) != normalize_repr(b[key]):
                    out.append(Difference(sub, a[key], b[key]))
            else:
                _diff(a[key], b[key], sub, out, strict)
        return
    if isinstance(a, list) and isinstance(b, list):
        for index in range(max(len(a), len(b))):
            sub = f"{path}[{index}]"
            if index >= len(a):
                out.append(Difference(sub, _ABSENT, b[index]))
            elif index >= len(b):
                out.append(Difference(sub, a[index], _ABSENT))
            else:
                _diff(a[index], b[index], sub, out, strict)
        return
    if type(a) is not type(b) or a != b:
        out.append(Difference(path, a, b))


def diff_outcomes(
    expected_outcome: dict[str, Any],
    expected_warnings: list[dict[str, Any]] | None,
    actual_outcome: dict[str, Any],
    actual_warnings: list[dict[str, Any]] | None,
    *,
    strict: bool = False,
) -> list[Difference]:
    """Differences between two call outcomes (result/exception and warnings)."""
    out: list[Difference] = []
    status_a, status_b = expected_outcome.get("status"), actual_outcome.get("status")
    if status_a != status_b:
        out.append(Difference("outcome", _outcome_summary(expected_outcome), _outcome_summary(actual_outcome)))
    elif status_a == "returned":
        _diff(expected_outcome.get("value"), actual_outcome.get("value"), "return", out, strict)
    elif status_a == "raised":
        exc_a, exc_b = expected_outcome.get("exception") or {}, actual_outcome.get("exception") or {}
        if exc_a.get("class") != exc_b.get("class"):
            out.append(Difference("exception.class", exc_a.get("class"), exc_b.get("class")))
        if _normalized(exc_a.get("message")) != _normalized(exc_b.get("message")):
            out.append(Difference("exception.message", exc_a.get("message"), exc_b.get("message")))
        _diff(_normalized(exc_a.get("args")), _normalized(exc_b.get("args")), "exception.args", out, strict)
    if expected_warnings is not None and actual_warnings is not None:
        counts_a = collections.Counter(_warning_key(w) for w in expected_warnings)
        counts_b = collections.Counter(_warning_key(w) for w in actual_warnings)
        for key in sorted((counts_a - counts_b).elements()):
            out.append(Difference("warnings", key, _ABSENT))
        for key in sorted((counts_b - counts_a).elements()):
            out.append(Difference("warnings", _ABSENT, key))
    return out


def _warning_key(warning: dict[str, Any]) -> str:
    return f"{warning.get('category')}: {_normalized(warning.get('message'))}"


def _normalized(value: Any) -> Any:
    """Strings with memory addresses removed (exception messages often embed reprs)."""
    if isinstance(value, str):
        return normalize_repr(value)
    if isinstance(value, list):
        return [_normalized(item) for item in value]
    return value


def diff_effects(expected: dict[str, Any] | None, actual: dict[str, Any] | None) -> list[Difference]:
    if not isinstance(expected, dict) or not isinstance(actual, dict):
        return []  # not captured on at least one side
    ignore = {"file-read", "native"}
    before, after = sorted(set(expected) - ignore), sorted(set(actual) - ignore)
    return [Difference("effects", before, after)] if before != after else []


def diff_call(expected: dict[str, Any], actual: dict[str, Any], *, strict: bool = False) -> list[Difference]:
    """All differences between two call results: outcome, warnings, receiver state after a method call, effects."""
    out = diff_outcomes(expected["outcome"], expected.get("warnings"), actual["outcome"], actual.get("warnings"), strict=strict)
    if "receiver_after" in expected and "receiver_after" in actual:
        _diff(expected["receiver_after"], actual["receiver_after"], "receiver_after", out, strict)
    if isinstance(expected.get("stream"), dict) and isinstance(actual.get("stream"), dict):
        out.extend(diff_streams(expected["stream"], actual["stream"], strict=strict))
    out.extend(diff_effects(expected.get("effects"), actual.get("effects")))
    return out


def diff_streams(expected: dict[str, Any], actual: dict[str, Any], *, strict: bool = False) -> list[Difference]:
    """Differences between two recorded generator streams: items, item count and how they ended."""
    out: list[Difference] = []
    if expected.get("count") != actual.get("count"):
        out.append(Difference("stream.count", expected.get("count"), actual.get("count")))
    _diff(expected.get("items"), actual.get("items"), "stream.items", out, strict)
    end_a, end_b = expected.get("end") or {}, actual.get("end") or {}
    if end_a.get("status") in ("returned", "raised") or end_b.get("status") in ("returned", "raised"):
        out.extend(
            Difference(f"stream.end{d.path[len('outcome'):]}" if d.path.startswith("outcome") else f"stream.end.{d.path}", d.expected, d.actual)
            for d in diff_outcomes(end_a, None, end_b, None, strict=strict)
        )
    return out


def _outcome_summary(outcome: dict[str, Any]) -> Any:
    status = outcome.get("status")
    if status == "returned":
        return {"returned": outcome.get("value")}
    if status == "raised":
        exc = outcome.get("exception") or {}
        return {"raised": f"{exc.get('class')}: {exc.get('message')}"}
    return {status or "unknown": outcome.get("reason")}


# ---------------------------------------------------------------------------
# Tape vs tape
# ---------------------------------------------------------------------------

@dataclass
class ChangedCall:
    target: str
    baseline_id: int
    candidate_id: int
    differences: list[Difference]

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "baseline_id": self.baseline_id,
            "candidate_id": self.candidate_id,
            "differences": [d.to_dict() for d in self.differences],
        }


@dataclass
class TapeComparison:
    baseline: str
    candidate: str
    package_changes: list[dict[str, Any]] = field(default_factory=list)
    matched: int = 0
    changed: list[ChangedCall] = field(default_factory=list)
    only_in_baseline: list[dict[str, Any]] = field(default_factory=list)
    only_in_candidate: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_differences(self) -> bool:
        return bool(self.changed or self.only_in_baseline or self.only_in_candidate)

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "comparison",
            "samanta_version": __version__,
            "baseline": self.baseline,
            "candidate": self.candidate,
            "package_changes": self.package_changes,
            "matched": self.matched,
            "changed": [c.to_dict() for c in self.changed],
            "only_in_baseline": [_call_ref(c) for c in self.only_in_baseline],
            "only_in_candidate": [_call_ref(c) for c in self.only_in_candidate],
            "has_differences": self.has_differences,
        }


def _call_ref(call: dict[str, Any]) -> dict[str, Any]:
    return {"id": call["id"], "target": call["target"], "args": call["args"], "kwargs": call["kwargs"]}


def call_key(call: dict[str, Any]) -> str:
    """Identity of a call for alignment: target, receiver and arguments."""
    return canonical_json([call["target"], call.get("receiver"), call["args"], call["kwargs"]])


def package_changes(baseline_packages: dict[str, Any], candidate_packages: dict[str, Any]) -> list[dict[str, Any]]:
    changes = []
    for name in sorted(set(baseline_packages) | set(candidate_packages)):
        before = version_summary(baseline_packages[name]) if name in baseline_packages else "not recorded"
        after = version_summary(candidate_packages[name]) if name in candidate_packages else "not recorded"
        if before != after:
            changes.append({"package": name, "baseline": before, "candidate": after})
    return changes


def compare_tapes(baseline: Tape, candidate: Tape, *, strict: bool = False) -> TapeComparison:
    """Align calls of two tapes by (target, arguments) and compare their outcomes.

    The n-th occurrence of a call key in the baseline is paired with the n-th
    occurrence in the candidate, so repeated identical calls are compared in
    order. Calls without a partner are reported as only-in-baseline/candidate.
    """
    comparison = TapeComparison(
        baseline=str(baseline.path or "<baseline>"),
        candidate=str(candidate.path or "<candidate>"),
        package_changes=package_changes(baseline.metadata.get("packages", {}), candidate.metadata.get("packages", {})),
    )
    pending: dict[str, collections.deque[dict[str, Any]]] = collections.defaultdict(collections.deque)
    for call in candidate.calls:
        pending[call_key(call)].append(call)
    for call in baseline.calls:
        queue = pending.get(call_key(call))
        if not queue:
            comparison.only_in_baseline.append(call)
            continue
        other = queue.popleft()
        differences = diff_call(call, other, strict=strict)
        if differences:
            comparison.changed.append(ChangedCall(call["target"], call["id"], other["id"], differences))
        else:
            comparison.matched += 1
    for queue in pending.values():
        comparison.only_in_candidate.extend(queue)
    comparison.only_in_candidate.sort(key=lambda c: c["id"])
    return comparison
