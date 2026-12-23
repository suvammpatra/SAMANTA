"""Environment and package-version metadata stored alongside recordings."""

from __future__ import annotations

import csv
import inspect
import os
import platform
import sys
from importlib import metadata as importlib_metadata
from pathlib import PurePosixPath
from typing import Any


def environment_metadata() -> dict[str, Any]:
    from samanta import __version__

    return {
        "samanta_version": __version__,
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "python_executable": sys.executable,
        "platform": platform.platform(),
    }


_INDEX: tuple[Any, dict[str, tuple[str, ...]]] | None = None


def _environment_key() -> tuple[Any, ...]:
    """Cheap identity of the installed environment: the import path, and each directory's mtime and entry count.

    Installing or removing a distribution adds or removes a ``.dist-info``
    directory, which changes both, so a cached index is rebuilt exactly when
    the environment may have changed (the count also catches two changes
    within one mtime tick).
    """
    key = []
    for entry in sys.path:
        try:
            info = os.stat(entry or ".")
            count = len(os.listdir(entry or ".")) if os.path.isdir(entry or ".") else -1
        except OSError:
            continue
        key.append((entry, info.st_mtime_ns, count))
    return tuple(key)


def top_level_names(dist: Any) -> list[str]:
    """Top-level import names a distribution provides, from its metadata files (nothing is imported).

    ``top_level.txt`` when present, otherwise the first component of every
    path in ``RECORD``. This is what ``importlib.metadata.packages_distributions``
    does, without checking that every recorded file exists (which costs one
    ``stat`` per installed file).
    """
    declared = (dist.read_text("top_level.txt") or "").split()
    if declared:
        return declared
    record = dist.read_text("RECORD") or ""
    names = set()
    for row in csv.reader(record.splitlines()):
        if not row or not row[0]:
            continue
        path = PurePosixPath(row[0])
        if len(path.parts) > 1:
            names.add(path.parts[0])
        else:
            names.add(inspect.getmodulename(row[0]) or row[0])
    return sorted(name for name in names if "." not in name)


def import_name_index() -> dict[str, tuple[str, ...]]:
    """Top-level import name -> distribution names providing it, cached per environment state."""
    global _INDEX
    key = _environment_key()
    if _INDEX is not None and _INDEX[0] == key:
        return _INDEX[1]
    index: dict[str, list[str]] = {}
    for dist in importlib_metadata.distributions():
        name = dist.metadata["Name"] if dist.metadata is not None else None
        if not name:
            continue
        for top in top_level_names(dist):
            index.setdefault(top, []).append(name)
    _INDEX = (key, {top: tuple(names) for top, names in index.items()})
    return _INDEX[1]


def distributions_for_import(import_name: str) -> list[str]:
    """Distribution names providing top-level import name ``import_name``."""
    top = import_name.split(".")[0]
    return sorted(set(import_name_index().get(top, ())), key=str.lower)


def installed_version(distribution: str) -> str | None:
    try:
        return importlib_metadata.version(distribution)
    except importlib_metadata.PackageNotFoundError:
        return None


def package_versions(import_names: list[str]) -> dict[str, dict[str, Any]]:
    """Map each recorded import name to the distribution(s) and versions providing it."""
    result: dict[str, dict[str, Any]] = {}
    for name in import_names:
        dists = distributions_for_import(name)
        entries = [{"distribution": dist, "version": installed_version(dist)} for dist in dists]
        info: dict[str, Any] = {"distributions": entries}
        if not entries:
            info["note"] = "no installed distribution metadata provides this import name"
        result[name] = info
    return result


def version_summary(info: dict[str, Any]) -> str:
    """Human-readable 'dist==version' list for one package entry."""
    entries = info.get("distributions") or []
    if not entries:
        return "unknown"
    return ", ".join(f"{e['distribution']}=={e['version']}" for e in entries)


def clear_caches() -> None:
    """Forget cached distribution metadata (after installs/uninstalls in-process)."""
    global _INDEX
    _INDEX = None


__all__ = [
    "clear_caches",
    "distributions_for_import",
    "environment_metadata",
    "installed_version",
    "package_versions",
    "top_level_names",
    "version_summary",
]
