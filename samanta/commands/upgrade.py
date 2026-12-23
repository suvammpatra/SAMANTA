"""``samanta upgrade``: the whole pipeline for one dependency upgrade, as one evidence-linked report.

analyze -> recommend (when no --to) -> detect changes -> measure coverage ->
check security and the ecosystem -> compare recordings -> estimate -> score
risk -> plan fixes. Read-only: it never installs, and the fix plan is only
saved under ``.samanta/fixes/`` (apply it with ``samanta fix --apply``).
"""

from __future__ import annotations

import argparse
from typing import Any

from samanta.commands import _common

NAME = "upgrade"


def add_parser(subparsers: Any, add_format: Any) -> None:
    from samanta.upgrade.advisor import POLICIES

    p = subparsers.add_parser(NAME, help="run every engine for one dependency upgrade: changes, coverage, security, risk, estimates and a fix plan")
    p.add_argument("distribution", help="distribution to upgrade")
    p.add_argument("--to", dest="to_version", metavar="VERSION", help="target release (default: ADVISOR's recommendation)")
    p.add_argument("--from", dest="from_version", metavar="VERSION", help="baseline release (default: the installed version)")
    p.add_argument("--tape", action="append", default=[], metavar="NAME", help="use this tape's observations (repeatable)")
    p.add_argument("--baseline", metavar="TAPE", help="with --candidate: compare behaviour (REGRESSION)")
    p.add_argument("--candidate", metavar="TAPE", help="tape recorded with the target version")
    p.add_argument("--changes", action="store_true", help="also run CHANGE-MAP (finds the release of each change; reads more snapshots)")
    p.add_argument("--history", dest="window", type=int, default=0, metavar="N", help="PREDICT: API churn over the last N releases")
    p.add_argument("--policy", metavar="NAME|FILE", help="RISK scoring policy (see samanta risk --policy)")
    p.add_argument("--advisor-policy", choices=POLICIES, default="newest-safe", help="how ADVISOR picks a target when --to is not given")
    p.add_argument("--no-security", action="store_true", help="do not use advisories")
    p.add_argument("--no-fixes", action="store_true", help="do not plan fixes")
    p.add_argument("--fail-on", choices=("low", "medium", "high", "never"), default="never",
                   help="exit 1 when the upgrade's risk band is at least this (default: never)")
    _common.add_release_args(p)
    _common.add_advisory_args(p)
    _common.add_common_args(p)
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.commands.risk import policy
    from samanta.reports.intelligence import upgrade_text
    from samanta.upgrade.fix import save_plan
    from samanta.upgrade.plan import UpgradeError, plan_upgrade

    config = cli._config()
    if bool(args.baseline) != bool(args.candidate):
        raise cli.CliError("give both --baseline and --candidate, or neither")
    if not 0 <= args.window <= 50:
        raise cli.CliError("--history must be between 0 and 50")
    chosen = policy(args, config, cli)
    history = _common.history(args, config, cli)
    store = None if args.no_security else _common.advisory_store(args, config, cli)
    try:
        plan = plan_upgrade(
            config.project_dir, args.distribution, to_version=args.to_version, from_version=args.from_version, history=history, store=store,
            tapes=_common.tapes(args.tape, cli), baseline=cli._load(args.baseline) if args.baseline else None,
            candidate=cli._load(args.candidate) if args.candidate else None, changes=args.changes, history_window=args.window,
            risk_policy=chosen, advisor_policy=args.advisor_policy, offline=args.offline, plan_fixes_too=not args.no_fixes,
            exclude=_common.exclude(args, config),
        )
    except UpgradeError as exc:
        raise cli.CliError(str(exc)) from exc
    finally:
        if store is not None:
            store.close()
        if history.cache is not None:
            history.cache.close()
    fix_plan = plan.reports.get("fix")
    if fix_plan is not None and (fix_plan.fixes or fix_plan.manual):
        save_plan(fix_plan)
    data = plan.to_dict()
    _common.finish(args, data, lambda: upgrade_text(data, args.verbose), cli)
    band = (plan.risk or {}).get("band")
    rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
    fails = args.fail_on != "never" and band in rank and rank[band] >= rank[args.fail_on.upper()]
    return cli.EXIT_DIFFERENCES if fails else cli.EXIT_OK
