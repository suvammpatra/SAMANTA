"""``samanta security``: known vulnerabilities in the installed dependencies, linked to the project's usage."""

from __future__ import annotations

import argparse
from typing import Any

from samanta.commands import _common

NAME = "security"


def add_parser(subparsers: Any, add_format: Any) -> None:
    from samanta.upgrade.security import EXPOSURES

    p = subparsers.add_parser(NAME, help="check installed dependencies against OSV advisories and show how the project is exposed")
    p.add_argument("--dependency", "-d", action="append", default=None, metavar="DIST",
                   help="check only this distribution (repeatable; default: the whole installed dependency graph)")
    p.add_argument("--fail-on", choices=(*EXPOSURES, "never"), default="version-affected",
                   help="exit 1 when a vulnerability at this exposure or a stronger one exists (default: version-affected, i.e. any)")
    p.add_argument("--tape", action="append", default=[], metavar="NAME", help="use calls observed in this tape as runtime evidence (repeatable)")
    p.add_argument("--offline", action="store_true", help="use the local advisory store only; never contact OSV")
    p.add_argument("--refresh", action="store_true", help="re-fetch advisories even if the stored ones are recent (24 h)")
    p.add_argument("--cache-dir", metavar="DIR", help="directory of the advisory store (default: the user cache directory)")
    _common.add_advisory_args(p)
    _common.add_common_args(p)
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.reports.intelligence import security_text
    from samanta.upgrade.security import analyze_security

    config = cli._config()
    store = _common.advisory_store(args, config, cli)
    try:
        report = analyze_security(config.project_dir, packages=args.dependency, tapes=_common.tapes(args.tape, cli), store=store,
                                  offline=args.offline, refresh=args.refresh, exclude=_common.exclude(args, config))
    finally:
        store.close()
    data = report.to_dict()
    _common.finish(args, data, lambda: security_text(data, args.verbose), cli)
    return cli.EXIT_DIFFERENCES if report.fails(args.fail_on) else cli.EXIT_OK
