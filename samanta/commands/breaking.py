"""``samanta break``: breaking changes between two releases, mapped to the project's usage."""

from __future__ import annotations

import argparse
from typing import Any

NAME = "break"


def add_parser(subparsers: Any, add_format: Any) -> None:
    p = subparsers.add_parser(NAME, help="find changes between two releases of a dependency that affect the project's usage")
    p.add_argument("distribution", help="distribution name, e.g. requests")
    p.add_argument("--from", dest="from_version", metavar="VERSION", help="baseline release (default: the installed version)")
    p.add_argument("--to", dest="to_version", metavar="VERSION", help="target release (default: the newest stable release)")
    p.add_argument("paths", nargs="*", help="files or directories to analyse (default: the whole project)")
    p.add_argument("--all-changes", action="store_true", help="also list every change to the public API, used or not")
    p.add_argument(
        "--fail-on", choices=("confirmed", "possible", "never"), default="confirmed",
        help="exit 1 when a breaking finding at this certainty exists (default: confirmed)",
    )
    p.add_argument("--offline", action="store_true", help="use cached release data only; never contact the index")
    p.add_argument("--refresh", action="store_true", help="re-fetch the release list even if the cached one is recent")
    p.add_argument("--index-url", metavar="URL", help="PyPI-compatible index (HTTPS; default https://pypi.org)")
    p.add_argument("--find-links", metavar="DIR", help="read releases from a directory of wheels/sdists instead of an index")
    p.add_argument("--cache-dir", metavar="DIR", help="API snapshot cache directory (default: the user cache directory)")
    p.add_argument("--no-cache", action="store_true", help="do not read or write the cache")
    p.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="skip relative paths matching this pattern (repeatable)")
    p.add_argument("--tape", action="append", default=[], metavar="NAME", help="include APIs observed in this tape (repeatable)")
    p.add_argument("--output", "-o", metavar="FILE", help="write the JSON report to FILE")
    p.add_argument("--verbose", "-v", action="store_true", help="show the evidence of every finding")
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.analyzers.breaking import BreakError, analyze_break
    from samanta.analyzers.releases import DEFAULT_INDEX_URL
    from samanta.reports.breaking import break_report

    config = cli._config()
    if args.find_links and args.index_url:
        raise cli.CliError("use either --find-links or --index-url, not both")
    tapes = [cli._load(name) for name in args.tape]
    try:
        report = analyze_break(
            config.project_dir,
            args.distribution,
            from_version=args.from_version,
            to_version=args.to_version,
            index_url=args.index_url or config.index_url or DEFAULT_INDEX_URL,
            find_links=args.find_links or config.find_links,
            offline=args.offline,
            refresh=args.refresh,
            cache_dir=args.cache_dir or config.cache_dir,
            use_cache=not args.no_cache,
            paths=args.paths,
            exclude=[*config.analysis_exclude, *args.exclude],
            tapes=tapes,
            all_changes=args.all_changes,
        )
    except BreakError as exc:
        raise cli.CliError(str(exc)) from exc
    data = report.to_dict()
    cli._emit(args, data, lambda: break_report(report, verbose=args.verbose))
    if args.output:
        cli._write_json(args.output, data, quiet=args.format == "json")
    return cli.EXIT_DIFFERENCES if report.fails(args.fail_on) else cli.EXIT_OK
