"""Tape files: the JSON documents SAMANTA records into and replays from.

The format is documented in docs/tape-format.md. Tapes are plain JSON so they
can be inspected, diffed and committed like any other text file.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from samanta.core.serializer import SerializerLimits

FORMAT_NAME = "samanta-tape"
FORMAT_VERSION = 1
TAPE_SUFFIX = ".json"

_TAPE_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")

# Encoded values are bounded by SerializerLimits.max_depth (at most 50), which
# needs far fewer JSON levels than this. Deeper documents are hand-made, and
# would exhaust the recursion limit in comparison and decoding code.
MAX_JSON_DEPTH = 256

# Expected JSON types of the fields every call record carries.
_CALL_FIELDS: dict[str, type | tuple[type, ...]] = {
    "id": int,
    "target": str,
    "kind": str,
    "args": list,
    "kwargs": dict,
    "outcome": dict,
}


class TapeFormatError(ValueError):
    """The file is not a SAMANTA tape this version can read."""


def package_name_problem(name: object) -> str | None:
    """Why ``name`` cannot be a recorded (and so replayed) package, or ``None``.

    Replay executes callables only from a tape's packages, so a tape must not
    be able to name the standard library (``os``, ``posix``, ``nt``...) or
    SAMANTA itself as one.
    """
    if not isinstance(name, str) or not name:
        return f"invalid package name: {name!r}"
    if not all(part.isidentifier() for part in name.split(".")):
        return f"{name!r} is not an importable module name (use the import name, e.g. 'yaml' not 'PyYAML')"
    top = name.split(".")[0]
    if top == "samanta":
        return "SAMANTA cannot record itself"
    if top in sys.stdlib_module_names:
        return f"{name!r} is part of the standard library; SAMANTA records third-party packages only"
    return None


def json_depth_exceeds(data: Any, limit: int = MAX_JSON_DEPTH) -> bool:
    """True if ``data`` nests lists/objects deeper than ``limit`` (iterative: no recursion)."""
    stack: list[tuple[Any, int]] = [(data, 1)]
    while stack:
        value, depth = stack.pop()
        if isinstance(value, dict):
            children: Any = value.values()
        elif isinstance(value, list):
            children = value
        else:
            continue
        if depth > limit:
            return True
        stack.extend((child, depth + 1) for child in children if isinstance(child, (dict, list)))
    return False


@dataclass
class Tape:
    metadata: dict[str, Any]
    calls: list[dict[str, Any]]
    instrumentation: dict[str, Any] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    path: Path | None = None

    @property
    def packages(self) -> list[str]:
        return list(self.metadata.get("packages", {}))

    @property
    def limits(self) -> SerializerLimits:
        return SerializerLimits.from_dict(self.metadata.get("limits", {}))

    @property
    def capture_warnings(self) -> bool:
        return bool(self.metadata.get("capture_warnings", True))

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": FORMAT_NAME,
            "format_version": FORMAT_VERSION,
            "metadata": self.metadata,
            "instrumentation": self.instrumentation,
            "errors": self.errors,
            "calls": self.calls,
        }

    @classmethod
    def from_dict(cls, data: Any, path: Path | None = None) -> Tape:
        where = f" in {path}" if path else ""
        if not isinstance(data, dict) or data.get("format") != FORMAT_NAME:
            raise TapeFormatError(f"not a SAMANTA tape{where}: missing \"format\": \"{FORMAT_NAME}\"")
        version = data.get("format_version")
        if version != FORMAT_VERSION:
            raise TapeFormatError(f"unsupported tape format version {version!r}{where}; this SAMANTA reads version {FORMAT_VERSION}")
        for key, kind in (("metadata", dict), ("calls", list), ("instrumentation", dict), ("errors", list)):
            if not isinstance(data.get(key), kind):
                raise TapeFormatError(f"tape field {key!r} must be a {kind.__name__}{where}")
        if not isinstance(data["metadata"].get("packages", {}), dict):
            raise TapeFormatError(f"tape field 'metadata.packages' must be an object{where}")
        for name in data["metadata"].get("packages", {}):
            problem = package_name_problem(name)
            if problem:
                raise TapeFormatError(f"tape field 'metadata.packages' is invalid{where}: {problem}")
        if json_depth_exceeds(data):
            raise TapeFormatError(f"tape data is nested more than {MAX_JSON_DEPTH} levels deep{where}; SAMANTA never writes such tapes")
        if not isinstance(data["metadata"].get("limits", {}), dict):
            raise TapeFormatError(f"tape field 'metadata.limits' must be an object{where}")
        try:
            SerializerLimits.from_dict(data["metadata"].get("limits", {}))
        except (TypeError, ValueError) as exc:
            raise TapeFormatError(f"tape field 'metadata.limits' is invalid{where}: {exc}") from exc
        for index, call in enumerate(data["calls"]):
            if not isinstance(call, dict):
                raise TapeFormatError(f"call #{index} is malformed: not an object{where}")
            for key, kind in _CALL_FIELDS.items():
                if key not in call:
                    raise TapeFormatError(f"call #{index} is malformed: missing {key!r}{where}")
                value = call[key]
                if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
                    raise TapeFormatError(f"call #{index} is malformed: {key!r} has the wrong type ({type(value).__name__}){where}")
            for key in ("replay", "effects"):
                if call.get(key) is not None and not isinstance(call[key], dict):
                    raise TapeFormatError(f"call #{index} is malformed: {key!r} must be an object{where}")
            if call.get("warnings") is not None and not isinstance(call["warnings"], list):
                raise TapeFormatError(f"call #{index} is malformed: 'warnings' must be a list{where}")
        return cls(
            metadata=data["metadata"],
            calls=data["calls"],
            instrumentation=data["instrumentation"],
            errors=data["errors"],
            path=path,
        )

    def save(self, path: str | os.PathLike[str]) -> Path:
        """Write the tape atomically (temporary file + rename). Returns the path."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        # ensure_ascii: lone surrogates (from undecodable file names, surrogateescape)
        # cannot be written as UTF-8 but survive as \udcxx escapes.
        text = json.dumps(self.to_dict(), indent=2, ensure_ascii=True, allow_nan=False)
        fd, tmp_name = tempfile.mkstemp(prefix=".tape-", suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.write("\n")
            os.replace(tmp_name, target)
        except BaseException:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        self.path = target
        return target


def load_tape(path: str | os.PathLike[str]) -> Tape:
    source = Path(path)
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TapeFormatError(f"{source} is not valid JSON: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise TapeFormatError(f"{source} is not UTF-8 text: {exc}") from exc
    except RecursionError as exc:
        raise TapeFormatError(f"{source} is nested too deeply to read") from exc
    except ValueError as exc:  # e.g. integers longer than the interpreter's digit limit
        raise TapeFormatError(f"{source} could not be parsed: {exc}") from exc
    return Tape.from_dict(data, path=source)


def new_tape_path(tape_dir: str | os.PathLike[str], name: str | None = None) -> Path:
    directory = Path(tape_dir)
    if name:
        if not _TAPE_NAME_RE.match(name):
            raise ValueError(
                f"tape name must be a plain file name of letters, digits, '.', '_' and '-' (not starting with '.' or '-'), got {name!r}"
            )
        return directory / (name if name.endswith(TAPE_SUFFIX) else name + TAPE_SUFFIX)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = directory / f"tape-{stamp}{TAPE_SUFFIX}"
    counter = 1
    while candidate.exists():
        counter += 1
        candidate = directory / f"tape-{stamp}-{counter}{TAPE_SUFFIX}"
    return candidate


def list_tapes(tape_dir: str | os.PathLike[str]) -> list[Path]:
    """Tapes in ``tape_dir``, oldest first."""
    directory = Path(tape_dir)
    if not directory.is_dir():
        return []
    return sorted((p for p in directory.glob(f"*{TAPE_SUFFIX}") if p.is_file()), key=lambda p: (p.stat().st_mtime, p.name))


def resolve_tape(reference: str | None, tape_dir: str | os.PathLike[str]) -> Path:
    """Turn a CLI tape reference (path, name, or ``None`` for latest) into a path."""
    if reference is None:
        tapes = list_tapes(tape_dir)
        if not tapes:
            raise FileNotFoundError(f"no tapes found in {tape_dir}; run 'samanta record -- <command>' first")
        return tapes[-1]
    direct = Path(reference)
    if direct.is_file():
        return direct
    for candidate in (Path(tape_dir) / reference, Path(tape_dir) / (reference + TAPE_SUFFIX)):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"tape {reference!r} not found (looked for a file path and in {tape_dir})")
