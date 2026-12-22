"""The evidence model shared by SAMANTA's intelligence engines.

A :class:`Finding` is one statement an engine makes about the project, for
example "``fetch(timeout=...)`` at app.py:12 no longer binds in datakit 3.0".
Every finding carries the :class:`Evidence` it rests on, how certain it is,
and what the analysis could not see. Engines exchange findings; higher
engines (risk, advice) combine them without reaching into the engine that
produced them.

Certainty describes whether the *project* is affected:

* ``confirmed``: both sides were analysed and the project's resolved usage
  is affected;
* ``possible``: the change is real, but whether it matters depends on values
  or code that static analysis cannot see;
* ``unknown``: the evidence cannot decide (compiled module, unreadable
  release, unresolved name);
* ``estimate``: a labelled prediction, never counted with confirmed findings.

Only the standard library is used here.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

CONFIRMED = "confirmed"
POSSIBLE = "possible"
UNKNOWN = "unknown"
ESTIMATE = "estimate"
CERTAINTIES = (CONFIRMED, POSSIBLE, UNKNOWN, ESTIMATE)

HIGH = "high"
MEDIUM = "medium"
LOW = "low"
INFO = "info"
SEVERITIES = (HIGH, MEDIUM, LOW, INFO)

EVIDENCE_KINDS = (
    "release-snapshot",  # parsed API of a published release
    "installed-index",  # parsed API of the installed distribution
    "static-usage",  # a reference in the project's source (SURFACE)
    "tape",  # a recorded call
    "replay",  # a replayed call
    "advisory",  # a security advisory record
    "graph",  # dependency metadata or a lock file
    "heuristic",  # a rule of thumb, stated as such
)


@dataclass(frozen=True)
class Location:
    """A place in the project, with a project-relative ``/``-separated path."""

    file: str
    line: int
    column: int | None = None

    def __str__(self) -> str:
        return f"{self.file}:{self.line}"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"file": self.file, "line": self.line}
        if self.column is not None:
            data["column"] = self.column
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Location:
        column = data.get("column")
        return cls(str(data["file"]), int(data["line"]), int(column) if column is not None else None)


@dataclass(frozen=True)
class Evidence:
    """One fact a finding rests on: where it came from and what it says."""

    kind: str
    source: str  # e.g. "datakit 3.0 (datakit-3.0-py3-none-any.whl)"
    detail: str  # one human-readable sentence
    data: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    def __post_init__(self) -> None:
        if self.kind not in EVIDENCE_KINDS:
            raise ValueError(f"unknown evidence kind {self.kind!r}")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind, "source": self.source, "detail": self.detail}
        if self.data:
            data["data"] = self.data
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Evidence:
        return cls(str(data["kind"]), str(data["source"]), str(data["detail"]), dict(data.get("data", {})))


@dataclass
class Finding:
    """One evidence-backed statement about the project."""

    engine: str
    code: str  # stable kebab-case code, e.g. "api-removed"
    certainty: str
    severity: str
    distribution: str
    subject: str  # API dotted name, advisory id or distribution
    message: str
    evidence: list[Evidence]
    locations: list[Location] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    # Engine-specific, machine-readable facts (an advisory's fixed versions, a risk score...). Not part of the id.
    data: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.certainty not in CERTAINTIES:
            raise ValueError(f"unknown certainty {self.certainty!r}")
        if self.severity not in SEVERITIES:
            raise ValueError(f"unknown severity {self.severity!r}")
        if not self.evidence:
            raise ValueError(f"finding {self.code} on {self.subject} has no evidence")

    @property
    def id(self) -> str:
        """A content hash: the same finding gets the same id in every run."""
        key = [self.engine, self.code, self.distribution, self.subject, sorted(str(loc) for loc in self.locations)]
        return hashlib.sha256(json.dumps(key).encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "engine": self.engine,
            "code": self.code,
            "certainty": self.certainty,
            "severity": self.severity,
            "distribution": self.distribution,
            "subject": self.subject,
            "message": self.message,
            "locations": [loc.to_dict() for loc in self.locations],
            "evidence": [item.to_dict() for item in self.evidence],
            "limitations": list(self.limitations),
        } | ({"data": self.data} if self.data else {})

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Finding:
        return cls(
            engine=str(data["engine"]),
            code=str(data["code"]),
            certainty=str(data["certainty"]),
            severity=str(data["severity"]),
            distribution=str(data["distribution"]),
            subject=str(data["subject"]),
            message=str(data["message"]),
            evidence=[Evidence.from_dict(e) for e in data["evidence"]],
            locations=[Location.from_dict(loc) for loc in data.get("locations", [])],
            limitations=[str(x) for x in data.get("limitations", [])],
            data=dict(data["data"]) if isinstance(data.get("data"), dict) else {},
        )


_CERTAINTY_ORDER = {c: i for i, c in enumerate(CERTAINTIES)}
_SEVERITY_ORDER = {s: i for i, s in enumerate(SEVERITIES)}


def sort_findings(findings: list[Finding]) -> list[Finding]:
    """Deterministic order: severity, then certainty, then distribution, subject, code, first location."""
    return sorted(
        findings,
        key=lambda f: (
            _SEVERITY_ORDER[f.severity],
            _CERTAINTY_ORDER[f.certainty],
            f.distribution,
            f.subject,
            f.code,
            str(f.locations[0]) if f.locations else "",
        ),
    )


def count_by(findings: list[Finding], attribute: str) -> dict[str, int]:
    values = CERTAINTIES if attribute == "certainty" else SEVERITIES if attribute == "severity" else None
    counts: dict[str, int] = {v: 0 for v in values} if values else {}
    for finding in findings:
        value = getattr(finding, attribute)
        counts[value] = counts.get(value, 0) + 1
    return counts


__all__ = [
    "CERTAINTIES",
    "CONFIRMED",
    "ESTIMATE",
    "EVIDENCE_KINDS",
    "HIGH",
    "INFO",
    "LOW",
    "MEDIUM",
    "POSSIBLE",
    "SEVERITIES",
    "UNKNOWN",
    "Evidence",
    "Finding",
    "Location",
    "count_by",
    "sort_findings",
]
