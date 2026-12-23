"""Security advisories for PyPI distributions: OSV records, a local store, version-range evaluation.

Source: `OSV <https://osv.dev>`_, which aggregates the PyPA advisory database
(``PYSEC-*``) and GitHub security advisories (``GHSA-*``) for the PyPI
ecosystem. Advisories come in two ways:

* **online**: ``POST https://api.osv.dev/v1/query`` per distribution (HTTPS
  only, size-capped, paginated); the full records are stored with the time
  they were fetched;
* **import**: OSV JSON from a file, a directory of ``*.json`` files or a zip
  such as OSV's published ``PyPI/all.zip`` export, for offline and
  air-gapped use. The zip is read in memory with member, size and ratio
  limits, never extracted.

Every record is treated as untrusted input: only the fields used are read,
their types are checked, text is length-capped and stripped of control
characters, versions are parsed with :mod:`packaging`, and no URL in an
advisory is ever fetched. OSV records are not signed; their integrity rests
on HTTPS to api.osv.dev or on the file the user imports (an expected SHA-256
can be given).

Range evaluation follows the OSV schema: ``ECOSYSTEM`` ranges are a sorted
list of ``introduced`` / ``fixed`` / ``last_affected`` / ``limit`` events
compared with PEP 440 ordering, plus an explicit ``versions`` list. ``GIT``
and ``SEMVER`` ranges are not evaluated for PyPI (reported, not guessed).
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.utils import InvalidName, canonicalize_name
from packaging.version import InvalidVersion, Version

from samanta.analyzers.releases import read_limited

OSV_API = "https://api.osv.dev"
ECOSYSTEM = "PyPI"
MAX_RECORD_BYTES = 2_000_000  # one advisory
MAX_RESPONSE_BYTES = 50_000_000  # one API page
MAX_PAGES = 50
MAX_IMPORT_MEMBERS = 500_000
MAX_IMPORT_BYTES = 2_000_000_000  # uncompressed, whole import
MAX_COMPRESSION_RATIO = 200
MAX_ARCHIVE_BYTES = 1_000_000_000  # one import file (the whole PyPI OSV export is far smaller), checked before reading
MAX_TEXT = 2_000  # summary / details kept per advisory
MAX_LIST = 500  # aliases, functions, references, versions per advisory
ADVISORY_TTL_SECONDS = 24 * 3600
HTTP_TIMEOUT = 60

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


class AdvisoryError(ValueError):
    """An advisory record, file or response that cannot be used."""


def clean_text(value: Any, limit: int = MAX_TEXT) -> str:
    """Untrusted advisory text made safe to display: a string, no control characters, capped."""
    text = value if isinstance(value, str) else ""
    text = _CONTROL.sub("", text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------

@dataclass
class Affected:
    """One ``affected[]`` entry for a PyPI package."""

    package: str  # canonical distribution name
    ranges: list[list[tuple[str, str]]] = field(default_factory=list)  # ECOSYSTEM ranges: [(event, version), ...]
    versions: list[str] = field(default_factory=list)  # explicitly listed affected versions
    functions: list[str] = field(default_factory=list)  # affected symbols, when the advisory names them
    unsupported_ranges: list[str] = field(default_factory=list)  # range types not evaluated (GIT, SEMVER)

    def to_dict(self) -> dict[str, Any]:
        return {"package": self.package, "ranges": [[list(e) for e in r] for r in self.ranges], "versions": self.versions,
                "functions": self.functions, "unsupported_ranges": self.unsupported_ranges}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Affected:
        return cls(str(data["package"]), [[(str(a), str(b)) for a, b in r] for r in data.get("ranges", [])],
                   [str(v) for v in data.get("versions", [])], [str(f) for f in data.get("functions", [])],
                   [str(u) for u in data.get("unsupported_ranges", [])])


@dataclass
class Advisory:
    id: str
    aliases: list[str] = field(default_factory=list)
    summary: str = ""
    details: str = ""
    published: str | None = None
    modified: str | None = None
    withdrawn: str | None = None
    severity: str | None = None  # high | medium | low | info, when the record supports one
    severity_basis: str = "none"  # how ``severity`` was derived, e.g. "CVSS_V3 7.5", "GHSA: HIGH"
    affected: list[Affected] = field(default_factory=list)
    references: list[str] = field(default_factory=list)  # displayed only, never fetched
    source: str = ""  # where this copy came from: "api.osv.dev" or an imported file

    @property
    def ids(self) -> set[str]:
        return {self.id, *self.aliases}

    def entries(self, package: str) -> list[Affected]:
        name = canonicalize_name(package)
        return [a for a in self.affected if a.package == name]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "aliases": self.aliases, "summary": self.summary, "details": self.details,
            "published": self.published, "modified": self.modified, "withdrawn": self.withdrawn,
            "severity": self.severity, "severity_basis": self.severity_basis,
            "affected": [a.to_dict() for a in self.affected], "references": self.references, "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Advisory:
        return cls(
            id=str(data["id"]), aliases=[str(a) for a in data.get("aliases", [])], summary=str(data.get("summary", "")),
            details=str(data.get("details", "")), published=data.get("published"), modified=data.get("modified"),
            withdrawn=data.get("withdrawn"), severity=data.get("severity"), severity_basis=str(data.get("severity_basis", "none")),
            affected=[Affected.from_dict(a) for a in data.get("affected", [])], references=[str(r) for r in data.get("references", [])],
            source=str(data.get("source", "")),
        )


def _strings(value: Any, limit: int = MAX_LIST, pattern: re.Pattern[str] | None = None) -> list[str]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:limit]:
        if isinstance(item, str) and item and len(item) <= 500 and (pattern is None or pattern.fullmatch(item)):
            out.append(_CONTROL.sub("", item))
    return out


def _timestamp(value: Any) -> str | None:
    return (clean_text(value, 64) or None) if isinstance(value, str) else None


def parse_osv(record: Any, source: str) -> Advisory:
    """An :class:`Advisory` from one OSV JSON record (validated; PyPI entries only)."""
    if not isinstance(record, dict):
        raise AdvisoryError("an OSV record must be a JSON object")
    adv_id = record.get("id")
    if not isinstance(adv_id, str) or not _ID.fullmatch(adv_id):
        raise AdvisoryError(f"invalid advisory id {str(adv_id)[:80]!r}")
    affected: list[Affected] = []
    raw_affected = record.get("affected")
    for item in raw_affected[:MAX_LIST] if isinstance(raw_affected, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("package"), dict):
            continue
        package = item["package"]
        if package.get("ecosystem") != ECOSYSTEM or not isinstance(package.get("name"), str) or not package["name"].strip():
            continue
        try:
            name = canonicalize_name(package["name"].strip()[:200], validate=True)
        except InvalidName:
            continue  # not a valid distribution name: the entry cannot match any installed package
        entry = Affected(name, versions=_strings(item.get("versions")))
        for raw in item.get("ranges", [])[:MAX_LIST] if isinstance(item.get("ranges"), list) else []:
            if not isinstance(raw, dict):
                continue
            kind = raw.get("type")
            if kind != "ECOSYSTEM":
                entry.unsupported_ranges.append(clean_text(kind, 20) or "untyped")
                continue
            events = []
            for event in raw.get("events", [])[:MAX_LIST] if isinstance(raw.get("events"), list) else []:
                if isinstance(event, dict) and len(event) == 1:
                    (key, value), = event.items()
                    if key in ("introduced", "fixed", "last_affected", "limit") and isinstance(value, str) and 0 < len(value) <= 100:
                        events.append((key, value))
            if events:
                entry.ranges.append(events)
        for container in (item.get("ecosystem_specific"), item.get("database_specific")):
            if isinstance(container, dict):
                entry.functions += [f for f in _strings(container.get("affected_functions")) if f not in entry.functions]
                imports = container.get("imports")
                if isinstance(imports, list):  # the Go-style {"path", "symbols"} layout, used by some tools
                    for imp in imports[:MAX_LIST]:
                        if isinstance(imp, dict) and isinstance(imp.get("path"), str):
                            for symbol in _strings(imp.get("symbols")):
                                qualified = f"{imp['path']}.{symbol}"
                                if qualified not in entry.functions:
                                    entry.functions.append(qualified)
        affected.append(entry)
    references = []
    for ref in record.get("references", [])[:MAX_LIST] if isinstance(record.get("references"), list) else []:
        if isinstance(ref, dict) and isinstance(ref.get("url"), str) and ref["url"].startswith(("https://", "http://")):
            references.append(clean_text(ref["url"], 500))
    severity, basis = _severity(record)
    return Advisory(
        id=adv_id,
        aliases=[a for a in _strings(record.get("aliases"), pattern=_ID) if a != adv_id],
        summary=clean_text(record.get("summary"), 300),
        details=clean_text(record.get("details")),
        published=_timestamp(record.get("published")),
        modified=_timestamp(record.get("modified")),
        withdrawn=_timestamp(record.get("withdrawn")),
        severity=severity,
        severity_basis=basis,
        affected=affected,
        references=references,
        source=source,
    )


# ---------------------------------------------------------------------------
# Severity
# ---------------------------------------------------------------------------

_GHSA_LEVELS = {"CRITICAL": "high", "HIGH": "high", "MODERATE": "medium", "MEDIUM": "medium", "LOW": "low"}


def _severity(record: dict[str, Any]) -> tuple[str | None, str]:
    """Severity from the record: a CVSS v3 vector (base score computed), else the database's own label."""
    for entry in record.get("severity", []) if isinstance(record.get("severity"), list) else []:
        if isinstance(entry, dict) and entry.get("type") == "CVSS_V3" and isinstance(entry.get("score"), str):
            score = cvss3_base_score(entry["score"])
            if score is not None:
                return _band(score), f"CVSS_V3 {score}"
    specific = record.get("database_specific")
    if isinstance(specific, dict) and isinstance(specific.get("severity"), str):
        level = _GHSA_LEVELS.get(specific["severity"].upper())
        if level:
            return level, f"database_specific.severity {specific['severity'].upper()}"
    return None, "none"


def _band(score: float) -> str:
    if score >= 7.0:
        return "high"
    if score >= 4.0:
        return "medium"
    if score > 0:
        return "low"
    return "info"


_CVSS3 = {
    "AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2},
    "AC": {"L": 0.77, "H": 0.44},
    "UI": {"N": 0.85, "R": 0.62},
    "C": {"H": 0.56, "L": 0.22, "N": 0.0},
    "I": {"H": 0.56, "L": 0.22, "N": 0.0},
    "A": {"H": 0.56, "L": 0.22, "N": 0.0},
}


def _roundup(value: float) -> float:
    """CVSS v3.1 Roundup: the smallest number with one decimal that is >= value (floating-point safe)."""
    integer = round(value * 100_000)
    if integer % 10_000 == 0:
        return integer / 100_000
    return (math.floor(integer / 10_000) + 1) / 10.0


def cvss3_base_score(vector: str) -> float | None:
    """The CVSS v3.0/v3.1 base score of a vector string, or None when it is not a valid v3 vector."""
    if not isinstance(vector, str) or len(vector) > 200 or not vector.startswith(("CVSS:3.0/", "CVSS:3.1/")):
        return None
    metrics: dict[str, str] = {}
    for part in vector.split("/")[1:]:
        key, _, value = part.partition(":")
        if key in metrics:
            return None
        metrics[key] = value
    try:
        scope_changed = {"U": False, "C": True}[metrics["S"]]
        pr = {"N": 0.85, "L": 0.68 if scope_changed else 0.62, "H": 0.5 if scope_changed else 0.27}[metrics["PR"]]
        av, ac, ui = (_CVSS3[k][metrics[k]] for k in ("AV", "AC", "UI"))
        c, i, a = (_CVSS3[k][metrics[k]] for k in ("C", "I", "A"))
    except KeyError:
        return None
    iss = 1 - (1 - c) * (1 - i) * (1 - a)
    impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if scope_changed else 6.42 * iss
    exploitability = 8.22 * av * ac * pr * ui
    if impact <= 0:
        return 0.0
    total = 1.08 * (impact + exploitability) if scope_changed else impact + exploitability
    return _roundup(min(total, 10.0))


# ---------------------------------------------------------------------------
# Version evaluation
# ---------------------------------------------------------------------------

@dataclass
class Verdict:
    """Is one version of one package affected by one advisory?"""

    affected: bool | None  # None: the record could not be evaluated for this version
    fixed: list[str] = field(default_factory=list)  # fixed versions named by the ranges, sorted
    last_affected: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    by: str = ""  # "range" | "versions" | "range+versions"


def _in_range(events: list[tuple[str, str]], version: Version) -> bool:
    """OSV ECOSYSTEM range semantics over PEP 440 versions (raises InvalidVersion on unparsable events)."""
    keyed: list[tuple[Version | None, int, str]] = []
    order = {"introduced": 0, "fixed": 1, "last_affected": 1, "limit": 1}
    for kind, text in events:
        keyed.append((None if kind == "introduced" and text == "0" else Version(text), order[kind], kind))
    keyed.sort(key=lambda item: (item[0] is not None, item[0] or Version("0"), item[1]))
    affected = False
    for point, _, kind in keyed:
        if kind == "introduced":
            if point is None or version >= point:
                affected = True
        elif kind in ("fixed", "limit"):
            if point is not None and version >= point:
                affected = False
        elif kind == "last_affected" and point is not None and version > point:
            affected = False
    return affected


def evaluate(advisory: Advisory, package: str, version: str) -> Verdict:
    """Evaluate ``advisory`` for ``package==version`` (withdrawn advisories never affect anything)."""
    entries = advisory.entries(package)
    if not entries or advisory.withdrawn:
        return Verdict(False)
    try:
        parsed = Version(version)
    except InvalidVersion:
        return Verdict(None, problems=[f"{package} {version!r} is not a PEP 440 version"])
    verdict = Verdict(False)
    by_range: bool | None = None
    by_list: bool | None = None
    for entry in entries:
        for events in entry.ranges:
            try:
                hit = _in_range(events, parsed)
            except InvalidVersion as exc:
                verdict.problems.append(f"{advisory.id}: unparsable version in a range ({exc}); range not evaluated")
                continue
            by_range = bool(by_range) or hit
            for kind, text in events:
                bucket = verdict.fixed if kind == "fixed" else verdict.last_affected if kind == "last_affected" else None
                if bucket is not None and text not in bucket:
                    bucket.append(text)
        if entry.versions:
            listed = False
            for text in entry.versions:
                try:
                    listed = listed or Version(text) == parsed
                except InvalidVersion:
                    continue
            by_list = bool(by_list) or listed
        if entry.unsupported_ranges and not entry.ranges and not entry.versions:
            verdict.problems.append(f"{advisory.id}: only {', '.join(sorted(set(entry.unsupported_ranges)))} ranges, not evaluated for PyPI")
    if by_range is not None and by_list is not None and by_range != by_list:
        verdict.problems.append(f"{advisory.id}: its version list and its ranges disagree about {package} {version}")
    if by_range is None and by_list is None:
        verdict.affected = None if verdict.problems else False
    else:
        verdict.affected = bool(by_range) or bool(by_list)
        verdict.by = "+".join(x for x, v in (("range", by_range), ("versions", by_list)) if v)
    verdict.fixed = _sorted_versions(verdict.fixed)
    verdict.last_affected = _sorted_versions(verdict.last_affected)
    return verdict


def _sorted_versions(values: Iterable[str]) -> list[str]:
    good, bad = [], []
    for text in set(values):
        try:
            good.append((Version(text), text))
        except InvalidVersion:
            bad.append(text)
    return [t for _, t in sorted(good)] + sorted(bad)


def group_aliases(advisories: Iterable[Advisory]) -> list[list[Advisory]]:
    """Advisories that describe the same vulnerability (shared ids or aliases), grouped; deterministic order."""
    items = sorted(advisories, key=lambda a: a.id)
    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, adv in enumerate(items):
        for ident in sorted(adv.ids):
            if ident in owner:
                parent[find(i)] = find(owner[ident])
            else:
                owner[ident] = i
    groups: dict[int, list[Advisory]] = {}
    for i, adv in enumerate(items):
        groups.setdefault(find(i), []).append(adv)
    return sorted((sorted(g, key=_primary_key) for g in groups.values()), key=lambda g: g[0].id)


def _primary_key(adv: Advisory) -> tuple[int, str]:
    """Which id names a group: the PyPA database first, then GitHub, then anything else."""
    rank = 0 if adv.id.startswith("PYSEC-") else 1 if adv.id.startswith("GHSA-") else 2
    return rank, adv.id


# ---------------------------------------------------------------------------
# Fetching and importing
# ---------------------------------------------------------------------------

Post = Callable[[str, bytes, int], bytes]


def _https_post(url: str, body: bytes, limit: int) -> bytes:
    if urllib.parse.urlsplit(url).scheme != "https":
        raise AdvisoryError(f"refusing a non-HTTPS advisory URL: {url}")
    from samanta import __version__

    request = urllib.request.Request(url, data=body, method="POST", headers={
        "User-Agent": f"samanta/{__version__}", "Content-Type": "application/json", "Accept-Encoding": "identity"})
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:  # noqa: S310 - scheme checked above
            if urllib.parse.urlsplit(response.geturl()).scheme != "https":
                raise AdvisoryError(f"{url} redirected to a non-HTTPS URL")
            data = read_limited(response, limit)
    except urllib.error.HTTPError as exc:
        raise AdvisoryError(f"{url}: HTTP {exc.code} {exc.reason}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise AdvisoryError(f"{url}: {getattr(exc, 'reason', exc)}") from exc
    if len(data) > limit:
        raise AdvisoryError(f"{url}: response larger than {limit} bytes")
    return data


def fetch_osv(package: str, post: Post | None = None, api: str = OSV_API, problems: list[str] | None = None) -> list[Advisory]:
    """Every OSV advisory for one PyPI package (all versions), through the query API.

    A malformed record is skipped so it cannot hide the others, and reported
    in ``problems`` (when given) with the reason.
    """
    post = post or _https_post
    url = f"{api.rstrip('/')}/v1/query"
    out: list[Advisory] = []
    token: str | None = None
    for _ in range(MAX_PAGES):
        query: dict[str, Any] = {"package": {"name": package, "ecosystem": ECOSYSTEM}}
        if token:
            query["page_token"] = token
        raw = post(url, json.dumps(query).encode("utf-8"), MAX_RESPONSE_BYTES)
        try:
            document = json.loads(raw)
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            raise AdvisoryError(f"{url}: not a JSON document ({exc})") from exc
        if not isinstance(document, dict):
            raise AdvisoryError(f"{url}: unexpected response layout")
        vulns = document.get("vulns", [])
        if not isinstance(vulns, list):
            raise AdvisoryError(f"{url}: 'vulns' is not a list")
        for record in vulns:
            try:
                out.append(parse_osv(record, "api.osv.dev"))
            except AdvisoryError as exc:
                if problems is not None:
                    problems.append(f"{package}: an OSV record was skipped: {exc}")
        token = document.get("next_page_token") if isinstance(document.get("next_page_token"), str) else None
        if not token:
            return out
    raise AdvisoryError(f"{url}: more than {MAX_PAGES} pages for {package}")


@dataclass
class ImportResult:
    source: str
    records: int = 0
    stored: int = 0
    skipped: int = 0
    problems: list[str] = field(default_factory=list)
    packages: set[str] = field(default_factory=set)

    def to_dict(self) -> dict[str, Any]:
        return {"source": self.source, "records": self.records, "stored": self.stored, "skipped": self.skipped,
                "packages": len(self.packages), "problems": self.problems[:20]}


def read_osv_documents(path: str | os.PathLike[str], expected_sha256: str | None = None) -> Iterable[tuple[str, bytes]]:
    """``(name, bytes)`` of every JSON document in a file, a directory of ``*.json`` or a zip, read with limits."""
    target = Path(path)
    if target.is_dir():
        files = sorted(target.rglob("*.json"))
        if len(files) > MAX_IMPORT_MEMBERS:
            raise AdvisoryError(f"{target}: more than {MAX_IMPORT_MEMBERS} JSON files")
        total = 0
        for file in files:
            if file.is_file() and not file.is_symlink():
                size = file.stat().st_size
                if size > MAX_RECORD_BYTES:
                    raise AdvisoryError(f"{file}: larger than {MAX_RECORD_BYTES} bytes")
                total += size
                if total > MAX_IMPORT_BYTES:
                    raise AdvisoryError(f"{target}: more than {MAX_IMPORT_BYTES} bytes")
                with file.open("rb") as handle:
                    content = read_limited(handle, MAX_RECORD_BYTES)
                if len(content) > MAX_RECORD_BYTES:
                    raise AdvisoryError(f"{file}: larger than {MAX_RECORD_BYTES} bytes")
                yield str(file), content
        return
    if not target.is_file():
        raise AdvisoryError(f"{target}: no such file or directory")
    if target.stat().st_size > MAX_ARCHIVE_BYTES:
        raise AdvisoryError(f"{target}: larger than {MAX_ARCHIVE_BYTES} bytes")
    with target.open("rb") as handle:
        data = read_limited(handle, MAX_ARCHIVE_BYTES)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise AdvisoryError(f"{target}: larger than {MAX_ARCHIVE_BYTES} bytes")
    if expected_sha256 is not None and hashlib.sha256(data).hexdigest() != expected_sha256.lower():
        raise AdvisoryError(f"{target}: SHA-256 does not match the expected value")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        if len(data) > MAX_RESPONSE_BYTES:
            raise AdvisoryError(f"{target}: larger than {MAX_RESPONSE_BYTES} bytes")
        yield str(target), data
        return
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_IMPORT_MEMBERS:
            raise AdvisoryError(f"{target}: more than {MAX_IMPORT_MEMBERS} members")
        total = 0
        for info in infos:
            if info.is_dir() or not info.filename.endswith(".json"):
                continue
            if info.file_size > MAX_RECORD_BYTES:
                raise AdvisoryError(f"{target}: {info.filename} is larger than {MAX_RECORD_BYTES} bytes")
            if info.compress_size and info.file_size > 100_000 and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
                raise AdvisoryError(f"{target}: {info.filename} has a suspicious compression ratio")
            total += info.file_size
            if total > MAX_IMPORT_BYTES:
                raise AdvisoryError(f"{target}: more than {MAX_IMPORT_BYTES} bytes uncompressed")
            with archive.open(info) as handle:
                content = read_limited(handle, MAX_RECORD_BYTES)
            if len(content) > MAX_RECORD_BYTES:
                raise AdvisoryError(f"{target}: {info.filename} is larger than declared")
            yield f"{target}!{info.filename}", content


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class AdvisoryStore:
    """SQLite store of normalized advisories, next to the API cache.

    ``fetched`` records, per package, where its advisories came from and when,
    so reports can state the age of the data. A package that was never
    fetched or imported has *no data*, which SECURITY reports as unknown.
    """

    FILE = "advisories.sqlite3"

    def __init__(self, directory: str | os.PathLike[str] | None = None) -> None:
        from samanta.analyzers.releases import default_cache_dir

        self.directory = Path(directory) if directory is not None else default_cache_dir()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / self.FILE
        self.problems: list[str] = []
        self._db = sqlite3.connect(self.path, timeout=30)
        with self._db:
            self._db.execute("CREATE TABLE IF NOT EXISTS advisories (id TEXT PRIMARY KEY, modified TEXT, data TEXT)")
            self._db.execute("CREATE TABLE IF NOT EXISTS packages (package TEXT, advisory TEXT, PRIMARY KEY (package, advisory))")
            self._db.execute("CREATE TABLE IF NOT EXISTS fetched (package TEXT PRIMARY KEY, source TEXT, fetched REAL, count INTEGER)")

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> AdvisoryStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def put(self, advisories: Iterable[Advisory]) -> int:
        """Store records; a stored record is replaced only by one with the same or a newer ``modified``."""
        stored = 0
        with self._db:
            for adv in advisories:
                row = self._db.execute("SELECT modified FROM advisories WHERE id = ?", (adv.id,)).fetchone()
                if row is not None and row[0] and adv.modified and adv.modified < row[0]:
                    continue
                self._db.execute("INSERT OR REPLACE INTO advisories VALUES (?, ?, ?)", (adv.id, adv.modified, json.dumps(adv.to_dict())))
                for entry in adv.affected:
                    self._db.execute("INSERT OR IGNORE INTO packages VALUES (?, ?)", (entry.package, adv.id))
                stored += 1
        return stored

    def mark_fetched(self, package: str, source: str, count: int, when: float | None = None) -> None:
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO fetched VALUES (?, ?, ?, ?)",
                             (canonicalize_name(package), source, time.time() if when is None else when, count))

    def fetched(self, package: str) -> tuple[str, float, int] | None:
        """``(source, unix time, record count)`` of the last fetch or import that covered ``package``."""
        row = self._db.execute("SELECT source, fetched, count FROM fetched WHERE package = ?", (canonicalize_name(package),)).fetchone()
        return (str(row[0]), float(row[1]), int(row[2])) if row else None

    def for_package(self, package: str) -> list[Advisory]:
        rows = self._db.execute(
            "SELECT a.data FROM advisories a JOIN packages p ON p.advisory = a.id WHERE p.package = ? ORDER BY a.id",
            (canonicalize_name(package),),
        ).fetchall()
        out = []
        for (data,) in rows:
            try:
                out.append(Advisory.from_dict(json.loads(data)))
            except (ValueError, KeyError, TypeError) as exc:
                self.problems.append(f"a stored advisory for {package} is unreadable ({exc}); ignored")
        return out

    def import_osv(self, path: str | os.PathLike[str], expected_sha256: str | None = None) -> ImportResult:
        """Import OSV JSON (one record, a list of records, a directory or a zip). Marks every package it covers as fetched."""
        result = ImportResult(str(path))
        batch: list[Advisory] = []
        for name, raw in read_osv_documents(path, expected_sha256):
            try:
                document = json.loads(raw)
            except (ValueError, UnicodeDecodeError, RecursionError) as exc:
                result.skipped += 1
                result.problems.append(f"{name}: not JSON ({exc})")
                continue
            for record in document if isinstance(document, list) else [document]:
                result.records += 1
                try:
                    adv = parse_osv(record, f"import:{Path(path).name}")
                except AdvisoryError as exc:
                    result.skipped += 1
                    result.problems.append(f"{name}: {exc}")
                    continue
                if not adv.affected:
                    result.skipped += 1
                    continue
                batch.append(adv)
                result.packages.update(e.package for e in adv.affected)
                if len(batch) >= 1000:
                    result.stored += self.put(batch)
                    batch = []
        result.stored += self.put(batch)
        now = time.time()
        for package in sorted(result.packages):
            count = self._db.execute("SELECT COUNT(*) FROM packages WHERE package = ?", (package,)).fetchone()[0]
            self.mark_fetched(package, f"import:{Path(path).name}", int(count), now)
        return result

    def refresh(self, package: str, post: Post | None = None, api: str = OSV_API) -> int:
        """Fetch every advisory of ``package`` from OSV and store it; returns the number of records."""
        advisories = fetch_osv(package, post, api, self.problems)
        self.put(advisories)
        self.mark_fetched(package, urllib.parse.urlsplit(api).netloc or api, len(advisories))
        return len(advisories)


__all__ = [
    "ADVISORY_TTL_SECONDS",
    "OSV_API",
    "Advisory",
    "AdvisoryError",
    "AdvisoryStore",
    "Affected",
    "ImportResult",
    "Verdict",
    "clean_text",
    "cvss3_base_score",
    "evaluate",
    "fetch_osv",
    "group_aliases",
    "parse_osv",
    "read_osv_documents",
]
