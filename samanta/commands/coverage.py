"""``samanta coverage``: dependency API usage classified by static and dynamic evidence."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

NAME = "coverage"


def add_parser(subparsers: Any, add_format: Any) -> None:
    from samanta.upgrade.coverage import CLASSES

    p = subparsers.add_parser(
        NAME, help="which dependency APIs are used statically, observed at run time, both, or unresolved (not test coverage)",
    )
    p.add_argument("paths", nargs="*", help="files or directories to analyse (default: the project directory)")
    p.add_argument("--tape", action="append", default=[], metavar="NAME",
                   help="use this tape (repeatable; default: every tape in the tape directory)")
    p.add_argument("--no-tapes", action="store_true", help="static analysis only")
    p.add_argument("--break-report", action="append", default=[], metavar="FILE",
                   help="JSON from 'samanta break -o FILE': mark the APIs with breaking findings (repeatable)")
    p.add_argument("--dependency", "-d", metavar="DIST", help="show only this distribution")
    p.add_argument("--class", dest="classification", choices=CLASSES, help="show only APIs of this class")
    p.add_argument("--no-graph", action="store_true", help="do not build the dependency graph (direct/transitive)")
    p.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="skip relative paths matching this pattern (repeatable)")
    p.add_argument("--fail-on-unobserved-breaks", action="store_true",
                   help="exit 1 when an API with breaking findings was not observed in any tape")
    p.add_argument("--output", "-o", metavar="FILE", help="write the JSON report to FILE")
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.analyzers.api_surface import analyze_surface
    from samanta.analyzers.graph import build_graph
    from samanta.reports.coverage import coverage_report
    from samanta.storage.tape import TapeFormatError, list_tapes, load_tape
    from samanta.upgrade.coverage import AFFECTED_UNOBSERVED, analyze_coverage

    config = cli._config()
    notes: list[str] = []
    if args.no_tapes:
        if args.tape:
            raise cli.CliError("use either --tape or --no-tapes, not both")
        tapes = []
    elif args.tape:
        tapes = [cli._load(name) for name in args.tape]
    else:
        tapes = []
        for path in list_tapes(config.tape_dir):
            try:
                tapes.append(load_tape(path))
            except (OSError, TapeFormatError) as exc:
                notes.append(f"tape {path.name} was skipped: {exc}")
    breaks = [_read_break(cli, path) for path in args.break_report]
    surface = analyze_surface(config.project_dir, paths=args.paths, exclude=[*config.analysis_exclude, *args.exclude], tapes=tapes)
    graph = None if args.no_graph else build_graph(config.project_dir, surface=surface)
    try:
        report = analyze_coverage(config.project_dir, surface=surface, graph=graph, breaks=breaks)
    except (KeyError, TypeError, ValueError) as exc:
        raise cli.CliError(f"a --break-report is not a usable BREAK report: {exc}") from exc
    report.notes[:0] = notes
    if args.dependency and _canonical(args.dependency) not in report.dependencies:
        raise cli.CliError(f"no usage of {args.dependency} was found (dependencies with usage: {', '.join(report.dependencies) or 'none'})")
    data = report.to_dict(distribution=args.dependency, classification=args.classification)
    cli._emit(args, data, lambda: coverage_report(report, dependency=args.dependency, classification=args.classification))
    if args.output:
        cli._write_json(args.output, data, quiet=args.format == "json")
    if args.fail_on_unobserved_breaks and any(f.code == AFFECTED_UNOBSERVED for f in report.findings):
        return cli.EXIT_DIFFERENCES
    return cli.EXIT_OK


def _canonical(name: str) -> str:
    from packaging.utils import canonicalize_name

    return canonicalize_name(name)


def _read_break(cli: Any, path: str) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise cli.CliError(f"could not read the BREAK report {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("kind") != "break":
        raise cli.CliError(f"{path} is not a BREAK report (expected JSON with \"kind\": \"break\" from 'samanta break -o')")
    return data
