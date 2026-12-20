"""Environment and package-version metadata stored alongside recordings."""

from __future__ import annotations

import functools
import platform
import sys
from importlib import metadata as importlib_metadata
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


@functools.lru_cache(maxsize=1)
def import_name_index() -> dict[str, tuple[str, ...]]:
    return {name: tuple(dists) for name, dists in importlib_metadata.packages_distributions().items()}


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
    import_name_index.cache_clear()


__all__ = [
    "clear_caches",
    "distributions_for_import",
    "environment_metadata",
    "installed_version",
    "package_versions",
    "version_summary",
]
