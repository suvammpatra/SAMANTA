"""Project configuration.

SAMANTA reads, in order of preference:

1. ``samanta.toml`` with a ``[samanta]`` table (written by ``samanta init``);
2. ``pyproject.toml`` with a ``[tool.samanta]`` table;
3. built-in defaults.

The project directory is the nearest directory, from the current one upward,
containing ``samanta.toml`` or ``pyproject.toml``. Unknown keys are rejected so
typos surface immediately.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from samanta.core.recorder import DEFAULT_MAX_CALLS
from samanta.core.serializer import DEFAULT_REDACT_KEYS, LIMIT_CEILINGS, SerializerLimits, redact_patterns_problem

CONFIG_FILE = "samanta.toml"
DEFAULT_TAPE_DIR = ".samanta/tapes"

_KNOWN_KEYS = {
    "packages": list,
    "project_roots": list,
    "tape_dir": str,
    "capture_warnings": bool,
    "capture_effects": bool,
    "max_calls": int,
    "max_depth": int,
    "max_items": int,
    "max_string": int,
    "max_repr": int,
    "redact_keys": list,
    "redact_values": bool,
    "redact_patterns": list,
    "call_repr": bool,
    "analysis_exclude": list,
    "index_url": str,
    "find_links": str,
    "cache_dir": str,
    "risk_policy": str,
}


class ConfigError(ValueError):
    """Invalid SAMANTA configuration."""


@dataclass
class SamantaConfig:
    project_dir: Path
    packages: list[str] = field(default_factory=list)
    project_roots: list[Path] = field(default_factory=list)
    tape_dir: Path = Path(DEFAULT_TAPE_DIR)
    capture_warnings: bool = True
    capture_effects: bool = True
    max_calls: int = DEFAULT_MAX_CALLS
    limits: SerializerLimits = field(default_factory=SerializerLimits)
    source: Path | None = None
    analysis_exclude: list[str] = field(default_factory=list)  # surface / floor: relative-path globs to skip
    index_url: str | None = None  # floor: PyPI-compatible index (HTTPS)
    find_links: Path | None = None  # floor: local directory of wheels/sdists instead of an index
    cache_dir: Path | None = None  # floor: API snapshot cache (default: the user cache directory)
    risk_policy: str | None = None  # risk: a policy name (default, strict, security-first) or a JSON file relative to the project


def find_project_dir(start: str | os.PathLike[str] | None = None) -> Path:
    current = Path(start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / CONFIG_FILE).is_file():
            return candidate
    for candidate in (current, *current.parents):
        if (candidate / "pyproject.toml").is_file():
            return candidate
    return current


def load_config(project_dir: str | os.PathLike[str] | None = None) -> SamantaConfig:
    root = Path(project_dir).resolve() if project_dir is not None else find_project_dir()
    table: dict[str, Any] = {}
    source: Path | None = None
    samanta_toml = root / CONFIG_FILE
    pyproject = root / "pyproject.toml"
    if samanta_toml.is_file():
        source = samanta_toml
        data = _read_toml(samanta_toml)
        table = data.get("samanta", {})
        if not isinstance(table, dict):
            raise ConfigError(f"{samanta_toml}: [samanta] must be a table")
    elif pyproject.is_file():
        data = _read_toml(pyproject)
        tool = data.get("tool", {})
        if isinstance(tool, dict) and isinstance(tool.get("samanta"), dict):
            source = pyproject
            table = tool["samanta"]
    return _build(root, table, source)


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML: {exc}") from exc


def _build(root: Path, table: dict[str, Any], source: Path | None) -> SamantaConfig:
    where = str(source) if source else "configuration"
    for key, value in table.items():
        expected = _KNOWN_KEYS.get(key)
        if expected is None:
            raise ConfigError(f"{where}: unknown key {key!r} (known keys: {', '.join(sorted(_KNOWN_KEYS))})")
        if expected is int and (isinstance(value, bool) or not isinstance(value, int)):
            raise ConfigError(f"{where}: {key} must be an integer")
        if expected is not int and not isinstance(value, expected):
            raise ConfigError(f"{where}: {key} must be a {expected.__name__}")
        if expected is list and not all(isinstance(item, str) for item in value):
            raise ConfigError(f"{where}: {key} must be a list of strings")
        if expected is int and value < 1:
            raise ConfigError(f"{where}: {key} must be at least 1")
        if key in LIMIT_CEILINGS and value > LIMIT_CEILINGS[key]:
            raise ConfigError(f"{where}: {key} must be at most {LIMIT_CEILINGS[key]}")
    if "index_url" in table and not str(table["index_url"]).startswith("https://"):
        raise ConfigError(f"{where}: index_url must be an https:// URL")
    problem = redact_patterns_problem(table.get("redact_patterns", []))
    if problem:
        raise ConfigError(f"{where}: redact_patterns: {problem}")

    roots = [_resolve(root, item) for item in table.get("project_roots", ["."])]
    limits = SerializerLimits(
        max_depth=table.get("max_depth", SerializerLimits.max_depth),
        max_items=table.get("max_items", SerializerLimits.max_items),
        max_string=table.get("max_string", SerializerLimits.max_string),
        max_repr=table.get("max_repr", SerializerLimits.max_repr),
        redact_keys=tuple(table.get("redact_keys", DEFAULT_REDACT_KEYS)),
        redact_values=table.get("redact_values", True),
        redact_patterns=tuple(table.get("redact_patterns", ())),
        call_repr=table.get("call_repr", True),
    )
    return SamantaConfig(
        project_dir=root,
        packages=list(table.get("packages", [])),
        project_roots=roots,
        tape_dir=_resolve(root, table.get("tape_dir", DEFAULT_TAPE_DIR)),
        capture_warnings=table.get("capture_warnings", True),
        capture_effects=table.get("capture_effects", True),
        max_calls=table.get("max_calls", DEFAULT_MAX_CALLS),
        limits=limits,
        source=source,
        analysis_exclude=list(table.get("analysis_exclude", [])),
        index_url=table.get("index_url"),
        find_links=_resolve(root, table["find_links"]) if "find_links" in table else None,
        cache_dir=_resolve(root, table["cache_dir"]) if "cache_dir" in table else None,
        risk_policy=table.get("risk_policy"),
    )


def _resolve(root: Path, value: str) -> Path:
    path = Path(value)
    return (path if path.is_absolute() else root / path).resolve()


def render_config(packages: list[str], notes: list[str]) -> str:
    """Text of a new samanta.toml (written by ``samanta init``)."""
    lines = ["# SAMANTA configuration. All keys are documented in SAMANTA's docs/configuration.md.", ""]
    lines += [f"# {note}" for note in notes]
    if notes:
        lines.append("")
    package_list = ", ".join(f'"{name}"' for name in packages)
    lines += [
        "[samanta]",
        "# Import names of the third-party packages whose calls are recorded.",
        f"packages = [{package_list}]",
        "",
        "# Directories holding first-party code. Calls are recorded only when made from here.",
        'project_roots = ["."]',
        "",
        "# Where tapes are written.",
        f'tape_dir = "{DEFAULT_TAPE_DIR}"',
        "",
        "# Record warnings raised inside third-party calls (they are still shown as usual).",
        "capture_warnings = true",
        "",
        "# Observe side effects (file writes, network, subprocesses, databases, environment)",
        "# of each call; replay uses them to decide what is safe to re-execute.",
        "capture_effects = true",
        "",
        "# Stop recording new calls after this many (bounds memory).",
        f"max_calls = {DEFAULT_MAX_CALLS}",
        "",
        "# Serialization limits.",
        f"max_depth = {SerializerLimits.max_depth}",
        f"max_items = {SerializerLimits.max_items}",
        f"max_string = {SerializerLimits.max_string}",
        f"max_repr = {SerializerLimits.max_repr}",
        "",
        "# Arguments and dict keys named with any of these words (password, api_key, X-Auth-Token, ...)",
        "# are stored as redacted. Quantities such as max_tokens are not.",
        "redact_keys = [" + ", ".join(f'"{key}"' for key in DEFAULT_REDACT_KEYS) + "]",
        "",
        "# Also mask secrets recognised by their value (URL passwords, bearer tokens, cloud keys, ...).",
        "redact_values = true",
        "",
        "# Extra regular expressions whose matches are masked in every recorded string.",
        "redact_patterns = []",
        "",
        "# Store repr() of objects; set false if a library's __repr__ has side effects or leaks data.",
        "call_repr = true",
        "",
    ]
    return "\n".join(lines)
