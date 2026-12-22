"""``samanta regression``: behaviour changes between two recordings (or a replay), mapped to dependencies and explained."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from samanta.commands import _common

NAME = "regression"


def add_parser(subparsers: Any, add_format: Any) -> None:
    p = subparsers.add_parser(NAME, help="find behaviour regressions between two tapes, by dependency, explained by BREAK where possible")
    p.add_argument("baseline", help="baseline tape (name or path), recorded with the old dependency versions")
    p.add_argument("candidate", nargs="?", help="candidate tape recorded with the new versions (or use --replay)")
    p.add_argument("--replay", action="store_true", help="replay the baseline in this environment instead of comparing two tapes")
    p.add_argument("--isolate", action="store_true", help="with --replay: run each call in a subprocess")
    p.add_argument("--break-report", action="append", default=[], metavar="FILE",
                   help="JSON from 'samanta break' to explain regressions by API changes (repeatable)")
    p.add_argument("--strict", action="store_true", help="also compare private attributes (names starting with '_') of recorded objects")
    p.add_argument("--fail-on", choices=("unexplained", "any", "never"), default="any",
                   help="exit 1 on any regression (default), only on unexplained ones, or never")
    _common.add_common_args(p, exclude=False)
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.reports.intelligence import regression_text
    from samanta.upgrade.regression import analyze_regression

    config = cli._config()
    if bool(args.candidate) == bool(args.replay):
        raise cli.CliError("give a CANDIDATE tape or --replay (exactly one)")
    baseline = cli._load(args.baseline)
    candidate = cli._load(args.candidate) if args.candidate else None
    replay = None
    if args.replay:
        from samanta.core.replay import replay_tape

        replay = replay_tape(baseline, isolate=args.isolate, strict=args.strict)
    breaks = []
    for path in args.break_report:
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise cli.CliError(f"--break-report {path}: {exc}") from exc
        if not isinstance(doc, dict) or doc.get("kind") != "break":
            raise cli.CliError(f"--break-report {path}: not the JSON output of 'samanta break'")
        breaks.append(doc)
    report = analyze_regression(config.project_dir, baseline, candidate=candidate, replay=replay, breaks=breaks, strict=args.strict)
    data = report.to_dict()
    _common.finish(args, data, lambda: regression_text(data, args.verbose), cli)
    if args.fail_on == "never":
        return cli.EXIT_OK
    relevant = report.regressions if args.fail_on == "any" else [f for f in report.regressions if f.data.get("explanation") == "unexplained"]
    return cli.EXIT_DIFFERENCES if relevant else cli.EXIT_OK
