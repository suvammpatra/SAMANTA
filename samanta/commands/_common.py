"""Arguments and builders shared by the upgrade-intelligence commands."""

from __future__ import annotations

import argparse
import sys
from typing import Any


def add_release_args(p: argparse.ArgumentParser) -> None:
    """Where release data comes from (the same options as ``samanta break``)."""
    p.add_argument("--offline", action="store_true", help="use cached data only; never contact an index or OSV")
    p.add_argument("--refresh", action="store_true", help="re-fetch release lists and advisories even if the cached ones are recent")
    p.add_argument("--index-url", metavar="URL", help="PyPI-compatible index (HTTPS; default https://pypi.org)")
    p.add_argument("--find-links", metavar="DIR", help="read releases from a directory of wheels/sdists instead of an index")
    p.add_argument("--cache-dir", metavar="DIR", help="cache directory for API snapshots and advisories (default: the user cache directory)")
    p.add_argument("--no-cache", action="store_true", help="do not read or write the API snapshot cache")


def add_advisory_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--import-advisories", action="append", default=[], metavar="PATH",
                   help="import an OSV export (JSON file, directory or .zip) into the local advisory store first (repeatable)")
    p.add_argument("--advisories-sha256", metavar="HEX", help="expected SHA-256 of the --import-advisories file (refuse it otherwise)")


def add_common_args(p: argparse.ArgumentParser, *, exclude: bool = True,
                    verbose: str = "show the evidence and limitations of every finding") -> None:
    """``--exclude`` (only where the command analyses source files), ``--output`` and ``--verbose`` (with this command's meaning)."""
    if exclude:
        p.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="skip relative paths matching this pattern (repeatable)")
    p.add_argument("--output", "-o", metavar="FILE", help="also write the JSON report to FILE")
    p.add_argument("--verbose", "-v", action="store_true", help=verbose)


def history(args: argparse.Namespace, config: Any, cli: Any) -> Any:
    """The release history for the arguments (index or --find-links, through the cache unless --no-cache)."""
    from samanta.analyzers.releases import DEFAULT_INDEX_URL, ApiCache, LocalDirectory, PyPIIndex, ReleaseError, ReleaseHistory

    find_links = args.find_links or config.find_links
    if args.find_links and args.index_url:
        raise cli.CliError("use either --find-links or --index-url, not both")
    try:
        source = LocalDirectory(find_links) if find_links else PyPIIndex(args.index_url or config.index_url or DEFAULT_INDEX_URL)
    except ReleaseError as exc:
        raise cli.CliError(str(exc)) from exc
    cache = None if args.no_cache else ApiCache(args.cache_dir or config.cache_dir)
    return ReleaseHistory(source, cache, offline=args.offline, refresh=args.refresh)


def advisory_store(args: argparse.Namespace, config: Any, cli: Any) -> Any:
    """The local advisory store, after importing ``--import-advisories``.

    A file from which nothing could be imported is an error. Skipped records
    of a partly valid file are reported on stderr (with the count imported),
    never silently dropped. ``--advisories-sha256`` names the hash of one
    import file; it is refused with several imports or with a directory,
    whose contents one hash cannot describe.
    """
    from pathlib import Path

    from samanta.analyzers.advisories import AdvisoryError, AdvisoryStore

    paths = list(getattr(args, "import_advisories", []))
    expected = getattr(args, "advisories_sha256", None)
    if expected and (len(paths) != 1 or Path(paths[0]).is_dir()):
        raise cli.CliError("--advisories-sha256 needs exactly one --import-advisories FILE (a file, not a directory)")
    try:
        store = AdvisoryStore(args.cache_dir or config.cache_dir)
        for path in paths:
            result = store.import_osv(path, expected)
            if result.problems and not result.stored:
                raise AdvisoryError(f"{path}: nothing imported: {'; '.join(result.problems[:3])}")
            print(f"imported {result.stored} advisory record(s) for {len(result.packages)} package(s) from {path}"
                  + (f"; {result.skipped} record(s) skipped: {'; '.join(result.problems[:3])}" if result.skipped else ""), file=sys.stderr)
    except (OSError, AdvisoryError) as exc:
        raise cli.CliError(f"advisories: {exc}") from exc
    return store


def tapes(names: list[str], cli: Any) -> list[Any]:
    return [cli._load(name) for name in names]


def exclude(args: argparse.Namespace, config: Any) -> list[str]:
    return [*config.analysis_exclude, *getattr(args, "exclude", [])]


def finish(args: argparse.Namespace, data: dict[str, Any], text: Any, cli: Any) -> None:
    cli._emit(args, data, text)
    if getattr(args, "output", None):
        cli._write_json(args.output, data, quiet=args.format == "json")
