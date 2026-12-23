"""``samanta graph``: the project's dependency graph, with provenance and problems."""

from __future__ import annotations

import argparse
from typing import Any

NAME = "graph"
FAIL_LEVELS = ("high", "medium", "low", "never")


def add_parser(subparsers: Any, add_format: Any) -> None:
    p = subparsers.add_parser(NAME, help="show the project's direct and transitive dependencies, their constraints and problems")
    p.add_argument("--dependency", "-d", metavar="DIST", help="show only this distribution: its requirements, who requires it and why")
    p.add_argument("--why", metavar="DIST", help="list the chains of requirements that bring DIST into the project")
    p.add_argument("--depth", type=int, default=3, metavar="N", help="tree depth in text output, or requirement depth with --dependency (default 3)")
    p.add_argument("--no-lock", action="store_true", help="ignore uv.lock / pylock.toml")
    p.add_argument("--no-imports", action="store_true", help="do not scan the source for imported but undeclared distributions")
    p.add_argument(
        "--fail-on", choices=FAIL_LEVELS, default="high",
        help="exit 1 when a confirmed problem at this severity or above exists (default: high)",
    )
    p.add_argument("--output", "-o", metavar="FILE", help="write the JSON report to FILE")
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from packaging.utils import canonicalize_name

    from samanta import cli
    from samanta.analyzers.api_surface import analyze_surface
    from samanta.analyzers.graph import build_graph
    from samanta.reports.graph import graph_report

    config = cli._config()
    surface = None if args.no_imports else analyze_surface(config.project_dir, exclude=config.analysis_exclude, check_installed=False)
    graph = build_graph(config.project_dir, surface=surface, use_lock=not args.no_lock)
    focus = args.dependency or args.why
    if focus and canonicalize_name(focus) not in graph.nodes:
        raise cli.CliError(f"{focus} is not in the project's dependency graph ({len(graph.nodes)} distributions)")
    if args.dependency:
        data = {"kind": "graph-node", "samanta_version": graph.to_dict()["samanta_version"], "schema_version": 1,
                "distribution": canonicalize_name(args.dependency), **graph.subgraph(args.dependency, depth=args.depth)}
    elif args.why:
        data = {"kind": "graph-paths", "samanta_version": graph.to_dict()["samanta_version"], "schema_version": 1,
                "distribution": canonicalize_name(args.why), "paths": graph.paths(args.why)}
    else:
        data = graph.to_dict()
    cli._emit(args, data, lambda: graph_report(graph, dependency=args.dependency, why=args.why, depth=args.depth))
    if args.output:
        cli._write_json(args.output, data, quiet=args.format == "json")
    return cli.EXIT_DIFFERENCES if fails(graph, args.fail_on) else cli.EXIT_OK


def fails(graph: Any, level: str) -> bool:
    if level == "never":
        return False
    order = FAIL_LEVELS[: FAIL_LEVELS.index(level) + 1]
    return any(f.certainty == "confirmed" and f.severity in order for f in graph.findings)
