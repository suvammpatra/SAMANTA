"""``samanta advise``: evidence-based upgrade recommendations, with every rejected candidate explained."""

from __future__ import annotations

import argparse
from typing import Any

from samanta.commands import _common

NAME = "advise"


def add_parser(subparsers: Any, add_format: Any) -> None:
    from samanta.upgrade.advisor import POLICIES

    p = subparsers.add_parser(NAME, help="recommend dependency versions to upgrade to, and explain every rejected candidate (never installs)")
    p.add_argument("distributions", nargs="*", metavar="DIST", help="distributions to advise on (default: every installed direct dependency)")
    p.add_argument("--policy", dest="advisor_policy", choices=POLICIES, default="newest-safe",
                   help="newest-safe: the newest release in the lowest risk band (default); least-change: the nearest acceptable release")
    p.add_argument("--evaluate", type=int, default=3, metavar="N", help="analyse (BREAK, RISK) up to N candidates per dependency, replacing rejected ones up to 2N analyses; least-change analyses one (default 3, 1-20)")
    p.add_argument("--pre", action="store_true", help="consider pre-releases")
    p.add_argument("--risk-policy", metavar="NAME|FILE", help="RISK scoring policy for the candidates (see samanta risk --policy)")
    p.add_argument("--python", metavar="X.Y", help="Python version to check Requires-Python against (default: this interpreter)")
    p.add_argument("--no-security", action="store_true", help="do not use advisories")
    _common.add_release_args(p)
    _common.add_advisory_args(p)
    _common.add_common_args(p, verbose="list every alternative and every rejected candidate, with its reason")
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.commands.risk import policy
    from samanta.reports.intelligence import advice_text
    from samanta.upgrade.advisor import advise

    config = cli._config()
    if not 1 <= args.evaluate <= 20:
        raise cli.CliError("--evaluate must be between 1 and 20")
    args.policy = args.risk_policy
    chosen = policy(args, config, cli)
    history = _common.history(args, config, cli)
    store = None if args.no_security else _common.advisory_store(args, config, cli)
    try:
        from samanta.analyzers.api_surface import analyze_surface
        from samanta.analyzers.graph import build_graph

        exclude = _common.exclude(args, config)
        surface = analyze_surface(config.project_dir, exclude=exclude)
        graph = build_graph(config.project_dir, surface=surface)
        if store is not None and not args.offline:
            # ADVISOR filters candidates with the local store: bring it up to date (OSV) for the advised distributions first.
            from samanta.upgrade.security import analyze_security

            names = args.distributions or sorted(n for n, node in graph.nodes.items() if node.direct and node.installed_version)
            analyze_security(config.project_dir, graph=graph, surface=surface, packages=names, store=store, refresh=args.refresh)
        report = advise(config.project_dir, args.distributions or None, graph=graph, surface=surface, history=history, store=store,
                        policy=args.advisor_policy, evaluate_limit=args.evaluate, include_prereleases=args.pre, python_version=args.python,
                        risk_policy=chosen, exclude=exclude)
    except ValueError as exc:
        raise cli.CliError(str(exc)) from exc
    finally:
        if store is not None:
            store.close()
        if history.cache is not None:
            history.cache.close()
    data = report.to_dict()
    _common.finish(args, data, lambda: advice_text(data, args.verbose), cli)
    return cli.EXIT_OK
