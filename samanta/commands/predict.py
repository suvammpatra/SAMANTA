"""``samanta predict``: clearly labelled estimates for an upgrade (never findings, never scored as facts)."""

from __future__ import annotations

import argparse
from typing import Any

from samanta.commands import _common

NAME = "predict"


def add_parser(subparsers: Any, add_format: Any) -> None:
    p = subparsers.add_parser(NAME, help="estimate an upgrade's effort and exposure from BREAK, coverage, the graph and release history")
    p.add_argument("distribution", help="distribution name")
    p.add_argument("--from", dest="from_version", metavar="VERSION", help="baseline release (default: the installed version)")
    p.add_argument("--to", dest="to_version", metavar="VERSION", help="target release (default: the newest stable release)")
    p.add_argument("--history", dest="window", type=int, default=0, metavar="N",
                   help="also measure API churn over the last N releases up to the target (reads up to N+1 API snapshots, 0-50)")
    p.add_argument("--tape", action="append", default=[], metavar="NAME", help="use this tape's observations (repeatable)")
    _common.add_release_args(p)
    _common.add_common_args(p)
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.analyzers.api_surface import analyze_surface
    from samanta.analyzers.breaking import BreakError, analyze_break
    from samanta.analyzers.graph import build_graph
    from samanta.reports.intelligence import predict_text
    from samanta.upgrade.coverage import analyze_coverage
    from samanta.upgrade.predict import predict_upgrade

    config = cli._config()
    if not 0 <= args.window <= 50:
        raise cli.CliError("--history must be between 0 and 50")
    history = _common.history(args, config, cli)
    tapes = _common.tapes(args.tape, cli)
    exclude = _common.exclude(args, config)
    try:
        surface = analyze_surface(config.project_dir, exclude=exclude, tapes=tapes)
        graph = build_graph(config.project_dir, surface=surface)
        breaking = analyze_break(config.project_dir, args.distribution, from_version=args.from_version, to_version=args.to_version,
                                 history=history, surface=surface, remap=True, exclude=exclude, tapes=tapes)
        coverage = analyze_coverage(config.project_dir, surface=surface, graph=graph, breaks=[breaking])
        name = breaking.distribution
        report = predict_upgrade(name, breaking=breaking, coverage=coverage, graph=graph, history=history, window=args.window,
                                 apis=list(surface.dependencies[name].apis) if name in surface.dependencies else [])
    except BreakError as exc:
        raise cli.CliError(str(exc)) from exc
    finally:
        if history.cache is not None:
            history.cache.close()
    data = report.to_dict()
    _common.finish(args, data, lambda: predict_text(data, args.verbose), cli)
    return cli.EXIT_OK
