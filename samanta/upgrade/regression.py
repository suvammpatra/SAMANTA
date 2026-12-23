"""REGRESSION: behavioural changes of dependency calls across an upgrade, explained or not by API changes.

Inputs are recordings: a baseline tape plus either a candidate tape (the same
workload recorded after the upgrade, compared with COMPARE's alignment) or a
replay report (the baseline's calls re-executed against what is installed
now, by REPLAY). Every difference becomes a finding per (kind, API):

* ``return-changed``, ``exception-changed`` (including returned <-> raised),
  ``warning-changed``, ``effects-changed``, ``receiver-changed`` (object state
  after a method call), ``stream-changed`` (generator items);
* ``call-missing`` / ``call-new``: a call of the baseline has no partner in the
  candidate, or the reverse (the call sequence changed);
* ``call-order-changed``: the same calls happened in a different order;
* ``replay-failed``: the call could not be re-executed (error, timeout, crash):
  its behaviour is unknown.

A difference is ``confirmed`` when the dependency's version differs between
the two sides, and ``possible`` when it does not (nondeterminism, inputs or
the environment may explain it). It is ``explained`` when a BREAK finding
names the same API, ``unexplained`` otherwise.

Only recorded calls are compared: an API the recordings did not exercise
has no behavioural evidence (see COVERAGE). No result here means "no
difference in these recordings", never "compatible".
"""

from __future__ import annotations

import difflib
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.utils import canonicalize_name

from samanta.evidence import CONFIRMED, HIGH, LOW, MEDIUM, POSSIBLE, UNKNOWN, Evidence, Finding, Location, count_by, sort_findings

ENGINE = "regression"

RETURN_CHANGED = "return-changed"
EXCEPTION_CHANGED = "exception-changed"
WARNING_CHANGED = "warning-changed"
EFFECTS_CHANGED = "effects-changed"
RECEIVER_CHANGED = "receiver-changed"
STREAM_CHANGED = "stream-changed"
CALL_MISSING = "call-missing"
CALL_NEW = "call-new"
CALL_ORDER_CHANGED = "call-order-changed"
REPLAY_FAILED = "replay-failed"
SEVERITY = {
    RETURN_CHANGED: MEDIUM, EXCEPTION_CHANGED: HIGH, WARNING_CHANGED: LOW, EFFECTS_CHANGED: MEDIUM, RECEIVER_CHANGED: MEDIUM,
    STREAM_CHANGED: MEDIUM, CALL_MISSING: MEDIUM, CALL_NEW: LOW, CALL_ORDER_CHANGED: LOW, REPLAY_FAILED: MEDIUM,
}
CODES = tuple(SEVERITY)

LIMITATIONS = [
    "only recorded calls are compared: APIs the recordings did not exercise have no behavioural evidence",
    "a difference between two recordings can also come from nondeterminism, different inputs or the environment",
    "calls skipped or blocked by the replay safety policy are not compared",
]


def _code_for(path: str) -> str:
    if path == "outcome" or path.startswith("exception"):
        return EXCEPTION_CHANGED
    if path.startswith("return"):
        return RETURN_CHANGED
    if path.startswith("warnings"):
        return WARNING_CHANGED
    if path.startswith("effects"):
        return EFFECTS_CHANGED
    if path.startswith("receiver_after"):
        return RECEIVER_CHANGED
    if path.startswith("stream"):
        return STREAM_CHANGED
    return RETURN_CHANGED


@dataclass
class RegressionReport:
    project_dir: Path
    baseline: str
    candidate: str
    mode: str  # compare | replay
    package_changes: list[dict[str, Any]] = field(default_factory=list)
    compared: int = 0
    matched: int = 0
    not_compared: dict[str, int] = field(default_factory=dict)  # skipped / blocked / nondeterministic counts
    compared_by_distribution: dict[str, int] = field(default_factory=dict)  # calls with behavioural evidence, per distribution
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def regressions(self) -> list[Finding]:
        return [f for f in self.findings if f.certainty in (CONFIRMED, POSSIBLE) and f.severity in (HIGH, MEDIUM)]

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        return {
            "kind": "regression",
            "samanta_version": __version__,
            "schema_version": 1,
            "project": {"dir": str(self.project_dir)},
            "mode": self.mode,
            "baseline": self.baseline,
            "candidate": self.candidate,
            "package_changes": self.package_changes,
            "summary": {
                "calls_compared": self.compared, "matched": self.matched, "not_compared": self.not_compared,
                "by_distribution": dict(sorted(self.compared_by_distribution.items())),
                "findings": len(self.findings), "regressions": len(self.regressions),
                "explained": sum(1 for f in self.findings if f.data.get("explanation") == "explained"),
                "unexplained": sum(1 for f in self.findings if f.data.get("explanation") == "unexplained"),
                "certainty": count_by(self.findings, "certainty"), "severity": count_by(self.findings, "severity"),
            },
            "findings": [f.to_dict() for f in self.findings],
            "limitations": LIMITATIONS,
            "notes": self.notes,
        }


class _Mapper:
    """Call target -> (distribution, public API name), from the tape's own package table, then the environment."""

    def __init__(self, tapes: Iterable[Any], surface: Any) -> None:
        from samanta.storage.metadata import import_name_index

        self.roots: dict[str, str] = {}
        for tape in tapes:
            for key, info in (tape.metadata.get("packages") or {}).items():
                dists = info.get("distributions") if isinstance(info, dict) else None
                if isinstance(dists, list) and dists and isinstance(dists[0], dict) and dists[0].get("distribution"):
                    self.roots.setdefault(str(key).split(".")[0], canonicalize_name(dists[0]["distribution"]))
        self.index = import_name_index()
        self.surface = surface

    def map(self, target: str) -> tuple[str | None, str]:
        module, _, qualname = str(target).partition(":")
        name = f"{module}.{qualname}" if qualname else module
        name = name.removesuffix(".__init__")
        root = module.split(".")[0]
        dist = self.roots.get(root)
        if dist is None:
            owners = self.index.get(root) or []
            dist = canonicalize_name(owners[0]) if owners else None
        if dist is not None and self.surface is not None and dist in self.surface.dependencies:
            for api in self.surface.dependencies[dist].apis.values():
                if api.canonical == name or api.name == name:
                    return dist, api.name
        return dist, name


def _changed_dists(package_changes: list[dict[str, Any]], mapper: _Mapper) -> set[str]:
    out = set()
    for change in package_changes:
        key = str(change.get("package", "")).split(".")[0]
        dist = mapper.roots.get(key)
        if dist is None:
            owners = mapper.index.get(key) or []
            dist = canonicalize_name(owners[0]) if owners else canonicalize_name(key)
        out.add(dist)
    return out


def _caller(call: dict[str, Any] | None) -> Location | None:
    caller = (call or {}).get("caller")
    if isinstance(caller, dict) and isinstance(caller.get("file"), str) and isinstance(caller.get("line"), int):
        return Location(caller["file"].replace("\\", "/"), caller["line"])
    return None


class _Collector:
    def __init__(self, report: RegressionReport, mapper: _Mapper, changed: set[str], breaks: dict[tuple[str, str], list[str]], label: str) -> None:
        self.report, self.mapper, self.changed, self.breaks, self.label = report, mapper, changed, breaks, label
        self.groups: dict[tuple[str, str, str], dict[str, Any]] = {}

    def add(self, code: str, target: str, call: dict[str, Any] | None, detail: str, data: dict[str, Any] | None = None) -> None:
        dist, api = self.mapper.map(target)
        key = (code, dist or "", api)
        group = self.groups.setdefault(key, {"calls": 0, "locations": set(), "details": [], "call_ids": []})
        group["calls"] += 1
        location = _caller(call)
        if location is not None:
            group["locations"].add(location)
        if len(group["details"]) < 3 and detail not in group["details"]:
            group["details"].append(detail)
        if call is not None and len(group["call_ids"]) < 20:
            group["call_ids"].append(call.get("id"))
        if data:
            group.setdefault("data", {}).update(data)

    def findings(self) -> list[Finding]:
        out = []
        for (code, dist, api), group in sorted(self.groups.items()):
            explained_by = sorted(self.breaks.get((dist, api), []))
            version_changed = dist in self.changed
            certainty = UNKNOWN if code == REPLAY_FAILED else CONFIRMED if version_changed else POSSIBLE
            limitations = []
            if not version_changed and code != REPLAY_FAILED:
                limitations.append(f"{dist or 'the dependency'}'s version did not change between the two sides: the difference may come from "
                                   "nondeterminism, inputs or the environment")
            if not dist:
                limitations.append("the call's distribution could not be determined from the tape or the environment")
            what = {
                RETURN_CHANGED: "returns a different value", EXCEPTION_CHANGED: "raises differently", WARNING_CHANGED: "emits different warnings",
                EFFECTS_CHANGED: "has different side effects", RECEIVER_CHANGED: "leaves its object in a different state",
                STREAM_CHANGED: "yields different items", CALL_MISSING: "is no longer called", CALL_NEW: "is newly called",
                CALL_ORDER_CHANGED: "is called in a different order", REPLAY_FAILED: "could not be re-executed",
            }[code]
            message = f"{api} {what} ({group['calls']} call(s))" + (f": {group['details'][0]}" if group["details"] else "")
            evidence = [Evidence("replay" if self.report.mode == "replay" else "tape", self.label, d) for d in group["details"]] or [
                Evidence("tape", self.label, f"{group['calls']} call(s) of {api}")]
            out.append(Finding(
                ENGINE, code, certainty, SEVERITY[code], dist or "unknown", api, message, evidence,
                sorted(group["locations"], key=lambda loc: (loc.file, loc.line))[:50], limitations,
                data={"calls": group["calls"], "call_ids": group["call_ids"], "explanation": "explained" if explained_by else "unexplained",
                      "explained_by": explained_by, "version_changed": version_changed, **group.get("data", {})},
            ))
        return out


def _break_index(breaks: Iterable[Any]) -> dict[tuple[str, str], list[str]]:
    out: dict[tuple[str, str], list[str]] = {}
    for item in breaks:
        if isinstance(item, dict):
            findings = item.get("findings", []) if "findings" in item else [item]
        else:
            findings = list(getattr(item, "findings", [item]))  # a BreakReport, or one Finding
        for finding in findings:
            data = finding.to_dict() if hasattr(finding, "to_dict") else finding
            if data.get("engine", "break") == "break" and data.get("code") != "api-added":
                out.setdefault((data["distribution"], data["subject"]), []).append(data["id"])
    return out


def analyze_regression(
    project_dir: str | os.PathLike[str],
    baseline: Any,
    *,
    candidate: Any = None,
    replay: Any = None,
    breaks: Iterable[Any] = (),
    surface: Any = None,
    strict: bool = False,
) -> RegressionReport:
    """Behavioural differences between ``baseline`` and ``candidate`` (two tapes) or in ``replay`` (a replay report of the baseline).

    ``breaks``: BREAK reports, their documents, or findings, to explain
    differences by API. ``surface`` maps tape targets to the public API names
    the project uses (otherwise the recorded module paths are kept).
    """
    from samanta.core.comparator import compare_tapes

    if (candidate is None) == (replay is None):
        raise ValueError("give exactly one of candidate (a tape) or replay (a replay report)")
    root = Path(project_dir).resolve()
    tapes = [baseline] + ([candidate] if candidate is not None else [])
    mapper = _Mapper(tapes, surface)
    break_index = _break_index(breaks)
    base_label = str(baseline.path or "baseline tape")
    if candidate is not None:
        comparison = compare_tapes(baseline, candidate, strict=strict)
        report = RegressionReport(root, base_label, str(candidate.path or "candidate tape"), "compare", comparison.package_changes)
        collector = _Collector(report, mapper, _changed_dists(comparison.package_changes, mapper), break_index,
                               f"{Path(base_label).name} vs {Path(report.candidate).name}")
        by_id = {c["id"]: c for c in baseline.calls}
        report.matched = comparison.matched
        report.compared = comparison.matched + len(comparison.changed)
        unpaired = {c["id"] for c in comparison.only_in_baseline}
        for call in baseline.calls:
            if call["id"] not in unpaired:
                _count(report, mapper, call["target"])
        for changed in comparison.changed:
            call = by_id.get(changed.baseline_id)
            for code in sorted({_code_for(d.path) for d in changed.differences}):
                diffs = [d for d in changed.differences if _code_for(d.path) == code]
                collector.add(code, changed.target, call, "; ".join(f"{d.path}: expected {_short(d.expected)}, got {_short(d.actual)}" for d in diffs[:2]))
        for call in comparison.only_in_baseline:
            collector.add(CALL_MISSING, call["target"], call, f"call #{call['id']} has no matching call in the candidate")
        cand_by_id = {c["id"]: c for c in candidate.calls}
        for call in comparison.only_in_candidate:
            collector.add(CALL_NEW, call["target"], cand_by_id.get(call["id"], call), f"call #{call['id']} has no matching call in the baseline")
        _order(baseline, candidate, collector)
    else:
        report = RegressionReport(root, base_label, "replay against the installed environment", "replay", list(replay.package_changes))
        collector = _Collector(report, mapper, _changed_dists(replay.package_changes, mapper), break_index, f"replay of {Path(base_label).name}")
        by_id = {c["id"]: c for c in baseline.calls}
        for result in replay.results:
            call = by_id.get(result.call_id)
            if result.status in ("match", "changed"):
                _count(report, mapper, str(result.target))
            if result.status == "match":
                report.matched += 1
                report.compared += 1
            elif result.status == "changed":
                report.compared += 1
                for code in sorted({_code_for(d.path) for d in result.differences}):
                    diffs = [d for d in result.differences if _code_for(d.path) == code]
                    collector.add(code, str(result.target), call,
                                  "; ".join(f"{d.path}: expected {_short(d.expected)}, got {_short(d.actual)}" for d in diffs[:2]))
            elif result.status in ("error", "timeout", "crashed"):
                collector.add(REPLAY_FAILED, str(result.target), call, f"{result.status}: {result.reason or 'no detail'}")
            else:
                report.not_compared[result.status] = report.not_compared.get(result.status, 0) + 1
        if report.not_compared:
            report.notes.append("not compared: " + ", ".join(f"{n} {s}" for s, n in sorted(report.not_compared.items())))
    report.findings = sort_findings(collector.findings())
    if not report.package_changes:
        report.notes.append("no dependency version differs between the two sides: differences may not come from an upgrade")
    return report


def _count(report: RegressionReport, mapper: _Mapper, target: str) -> None:
    dist, _ = mapper.map(target)
    if dist:
        report.compared_by_distribution[dist] = report.compared_by_distribution.get(dist, 0) + 1


def _short(value: Any, limit: int = 80) -> str:
    text = repr(value) if not isinstance(value, str) else value
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _order(baseline: Any, candidate: Any, collector: _Collector) -> None:
    """Same calls (by target) in a different order, per distribution: one finding at the first divergence."""
    def targets(tape: Any) -> list[str]:
        return [c["target"] for c in tape.calls if c.get("parent_id") is None]

    a, b = targets(baseline), targets(candidate)
    if a == b or sorted(a) != sorted(b):
        return  # identical, or the multisets differ (reported as missing / new calls)
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for tag, i1, _i2, j1, _j2 in matcher.get_opcodes():
        if tag != "equal":
            index = i1 if i1 < len(a) else j1
            target = a[index] if index < len(a) else b[j1]
            call = next((c for c in baseline.calls if c.get("parent_id") is None and c["target"] == target), None)
            collector.add(CALL_ORDER_CHANGED, target, call, f"the top-level call sequence first diverges at position {index + 1}",
                          {"position": index + 1})
            return


# ``name==version`` pins in a tape's package-change text (untrusted). Bounded and anchored so a long run of
# name characters without "==" is scanned in linear time (the unbounded form backtracked quadratically).
_PIN = re.compile(r"(?<![A-Za-z0-9._-])([A-Za-z0-9._-]{1,200})==([^\s,;]{1,200})")


def pins(text: Any) -> list[tuple[str, str]]:
    """``(distribution, version)`` for every ``name==version`` in ``text`` (e.g. ``fakelib==2.0.0``)."""
    return _PIN.findall(str(text)[:100_000])


__all__ = [
    "CODES",
    "RegressionReport",
    "analyze_regression",
]
