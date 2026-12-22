"""``samanta changes``: CHANGE-MAP, every API and metadata change of an upgrade, mapped to the files that use it."""

from __future__ import annotations

import argparse
from typing import Any

from samanta.commands import _common

NAME = "changes"


def add_parser(subparsers: Any, add_format: Any) -> None:
    p = subparsers.add_parser(NAME, help="map an upgrade's API and metadata changes to the project's files, and find the release that made each")
    p.add_argument("distribution", help="distribution name, e.g. requests")
    p.add_argument("--from", dest="from_version", metavar="VERSION", help="baseline release (default: the installed version)")
    p.add_argument("--to", dest="to_version", metavar="VERSION", help="target release (default: the newest stable release)")
    p.add_argument("--all", dest="all_apis", action="store_true", help="every changed public API, not only those the project uses")
    p.add_argument("--api", action="append", default=[], metavar="NAME", help="only this API (repeatable)")
    p.add_argument("--file", metavar="PATH", help="only changes used in this project-relative file")
    p.add_argument("--fail-on", choices=("breaking", "never"), default="never",
                   help="exit 1 when a breaking change touches the project's usage (default: never)")
    _common.add_release_args(p)
    _common.add_common_args(p)
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.analyzers.breaking import BreakError
    from samanta.reports.intelligence import changes_text
    from samanta.upgrade.change_map import analyze_changes

    config = cli._config()
    history = _common.history(args, config, cli)
    try:
        report = analyze_changes(config.project_dir, args.distribution, from_version=args.from_version, to_version=args.to_version,
                                 history=history, all_apis=args.all_apis, apis=args.api, exclude=_common.exclude(args, config))
    except BreakError as exc:
        raise cli.CliError(str(exc)) from exc
    finally:
        if history.cache is not None:
            history.cache.close()
    data = report.to_dict()
    if args.api:
        data["scope"] = f"{data['scope']}; api {', '.join(args.api)}"
    if args.file:
        wanted = args.file.replace("\\", "/").strip("/")
        total = len(data["changes"])
        def in_file(locations: list[Any]) -> bool:  # change locations are "file:line"; finding locations are {file, line}
            return any((loc.get("file") if isinstance(loc, dict) else str(loc).rpartition(":")[0]) == wanted for loc in locations)

        data["changes"] = [c for c in data["changes"] if in_file(c.get("locations", []))]
        data["findings"] = [f for f in data["findings"] if in_file(f.get("locations", []))]
        data["files"] = [f for f in data["files"] if f == wanted] if isinstance(data["files"], list) else \
            {k: v for k, v in data["files"].items() if k == wanted}
        data["scope"] = f"{data['scope']}; file {wanted}"
        data["notes"] = [*data.get("notes", []), f"filtered to {wanted}: {len(data['changes'])} of {total} change(s) shown; "
                         "the summary counts, timeline and metadata are for the whole upgrade"]
    _common.finish(args, data, lambda: changes_text(data, args.verbose), cli)
    used_breaking = any(c["breaking"] and c.get("locations") for c in data["changes"])
    return cli.EXIT_DIFFERENCES if args.fail_on == "breaking" and used_breaking else cli.EXIT_OK
