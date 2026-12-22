"""``samanta ecosystem``: dependency concentration, release activity and the constraints around an upgrade target."""

from __future__ import annotations

import argparse
from typing import Any

from samanta.commands import _common

NAME = "ecosystem"


def add_parser(subparsers: Any, add_format: Any) -> None:
    p = subparsers.add_parser(NAME, help="concentration and shared dependencies, release activity, and what constrains an upgrade target")
    p.add_argument("--target", action="append", default=[], metavar="DIST==VERSION",
                   help="check what would block upgrading DIST to VERSION (repeatable)")
    p.add_argument("--dependency", "-d", action="append", default=None, metavar="DIST",
                   help="collect release activity only for this distribution (repeatable; default: the direct dependencies)")
    p.add_argument("--no-activity", action="store_true", help="skip release activity (no release lists for the dependencies); --target still reads the target's release (use --offline to stay off the network)")
    p.add_argument("--fail-on", choices=("blocked", "never"), default="never",
                   help="exit 1 when a --target is blocked or incompatible (default: never)")
    _common.add_release_args(p)
    _common.add_common_args(p, exclude=False)
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.reports.intelligence import ecosystem_text
    from samanta.upgrade.ecosystem import analyze_ecosystem, parse_target

    config = cli._config()
    try:
        targets = [parse_target(t) for t in args.target]
    except ValueError as exc:
        raise cli.CliError(str(exc)) from exc
    needs_history = bool(targets) or not args.no_activity
    history = _common.history(args, config, cli) if needs_history else None
    try:
        report = analyze_ecosystem(config.project_dir, history=history, targets=targets, activity=not args.no_activity, packages=args.dependency)
    finally:
        if history is not None and history.cache is not None:
            history.cache.close()
    data = report.to_dict()
    _common.finish(args, data, lambda: ecosystem_text(data, args.verbose), cli)
    blocked = any(f.code in ("upgrade-blocked", "python-incompatible") for f in report.findings)
    return cli.EXIT_DIFFERENCES if args.fail_on == "blocked" and blocked else cli.EXIT_OK
