"""``samanta agent``: compact, evidence-first JSON for coding agents (and scripts).

Always JSON on stdout: compact by default, ``--pretty`` to indent. Errors are
JSON too (``{"kind": "error", "error": {"code", "message", "hint"}}``) with
exit code 2. Read-only: no command here installs, upgrades or publishes.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

NAME = "agent"


def add_parser(subparsers: Any, add_format: Any) -> None:
    from samanta.evidence import CERTAINTIES, SEVERITIES
    from samanta.schemas import KINDS
    from samanta.upgrade.coverage import CLASSES

    p = subparsers.add_parser(NAME, help="compact JSON for coding agents: inspect once, then query findings, evidence, graph and coverage")
    sub = p.add_subparsers(dest="agent_command", metavar="ACTION", required=True)

    def action(name: str, help_text: str) -> argparse.ArgumentParser:
        q = sub.add_parser(name, help=help_text)
        q.add_argument("--pretty", action="store_true", help="indent the JSON")
        return q

    q = action("inspect", "run the engines and save .samanta/agent/state.json (prints the summary)")
    q.add_argument("--break", dest="breaks", action="append", default=[], metavar="DIST[@[FROM..]TO]",
                   help="run BREAK for DIST (default: installed -> latest release); repeatable")
    q.add_argument("--break-all", action="store_true", help="run BREAK for every used, installed direct dependency")
    q.add_argument("--floor", action="store_true", help="run FLOOR (needs release data)")
    q.add_argument("--tape", action="append", default=None, metavar="NAME", help="use only this tape (repeatable; default: all tapes)")
    q.add_argument("--no-tapes", action="store_true", help="static analysis only")
    q.add_argument("--offline", action="store_true", help="use cached release data only")
    q.add_argument("--index-url", metavar="URL", help="PyPI-compatible index (HTTPS)")
    q.add_argument("--find-links", metavar="DIR", help="read releases from a directory of wheels/sdists")
    q.add_argument("--cache-dir", metavar="DIR", help="API snapshot cache directory")
    q.add_argument("--no-cache", action="store_true", help="do not read or write the snapshot cache")
    q.add_argument("--no-lock", action="store_true", help="ignore uv.lock / pylock.toml")
    q.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="skip relative paths matching this pattern")
    q.add_argument("--quiet", "-q", action="store_true", help="print only {\"kind\": \"agent-inspect\", ...} with the state path")

    action("summary", "counts, top findings, engine errors and whether the state is stale")

    q = action("findings", "a filtered, paginated page of findings (brief unless --full)")
    q.add_argument("--dependency", "-d", metavar="DIST")
    q.add_argument("--file", metavar="PATH", help="findings located in this file or directory (project-relative)")
    q.add_argument("--engine", metavar="NAME", help="graph, coverage, break or floor")
    q.add_argument("--code", metavar="CODE", help="a finding code, e.g. api-removed")
    q.add_argument("--certainty", choices=CERTAINTIES)
    q.add_argument("--min-severity", choices=SEVERITIES)
    q.add_argument("--changed-since", metavar="previous|FILE", help="only findings that are new since that state; lists resolved ids")
    q.add_argument("--limit", type=int, default=20, help="page size (1-500, default 20)")
    q.add_argument("--cursor", help="next_cursor from the previous page")
    q.add_argument("--evidence", action="store_true", help="include the evidence of the returned findings")
    q.add_argument("--full", action="store_true", help="full finding records instead of brief ones")

    q = action("show", "one finding (id or unique prefix of 4+ characters) with its evidence")
    q.add_argument("id")
    q.add_argument("--no-evidence", action="store_true")

    q = action("dependency", "one distribution: relation, requirements, coverage, BREAK/FLOOR results, findings")
    q.add_argument("distribution")

    q = action("graph", "the dependency-graph neighbourhood of one distribution")
    q.add_argument("distribution")
    q.add_argument("--depth", type=int, default=1)

    q = action("coverage", "dependency API coverage, filtered")
    q.add_argument("--dependency", "-d", metavar="DIST")
    q.add_argument("--class", dest="classification", choices=CLASSES)
    q.add_argument("--file", metavar="PATH")

    action("export", "the whole state document")

    q = action("schema", "the JSON Schema of an output kind (without KIND: the list of kinds)")
    q.add_argument("schema_kind", nargs="?", choices=KINDS, metavar="KIND")


def _print(data: Any, pretty: bool) -> None:
    if pretty:
        print(json.dumps(data, indent=2, ensure_ascii=True))
    else:
        print(json.dumps(data, separators=(",", ":"), ensure_ascii=True))


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.agent import AgentError

    try:
        _print(_dispatch(args, cli), args.pretty)
    except AgentError as exc:
        _print(exc.to_dict(), args.pretty)
        return cli.EXIT_USAGE
    except cli.CliError as exc:
        _print(AgentError("invalid-argument", str(exc)).to_dict(), args.pretty)
        return cli.EXIT_USAGE
    return cli.EXIT_OK


def _dispatch(args: argparse.Namespace, cli: Any) -> Any:
    from samanta.agent import AgentError, inspect_project, load_state, query, save_state
    from samanta.schemas import KINDS, schema

    config = cli._config()
    command = args.agent_command
    if command == "schema":
        return {"kind": "schema-list", "kinds": list(KINDS)} if args.schema_kind is None else schema(args.schema_kind)
    if command == "inspect":
        if args.no_tapes and args.tape:
            raise AgentError("invalid-argument", "use either --tape or --no-tapes, not both")
        if args.find_links and args.index_url:
            raise AgentError("invalid-argument", "use either --find-links or --index-url, not both")
        tapes = [] if args.no_tapes else [cli._load(name) for name in args.tape] if args.tape else None
        try:
            previous = load_state(config.project_dir)
        except AgentError:
            previous = None
        state = inspect_project(
            config.project_dir, breaks=args.breaks, break_all=args.break_all, floor=args.floor, tapes=tapes, offline=args.offline,
            index_url=args.index_url, find_links=args.find_links, cache_dir=args.cache_dir, use_cache=not args.no_cache,
            exclude=args.exclude, use_lock=not args.no_lock, previous=previous,
        )
        path = save_state(state, config.project_dir)
        if args.quiet:
            return {"kind": "agent-inspect", "state": str(path), "findings": len(state["findings"]), "errors": len(state["errors"])}
        return query.summary(state, check_stale=False) | {"state": str(path)}
    state = load_state(config.project_dir)
    if command == "summary":
        return query.summary(state)
    if command == "export":
        return query.export(state)
    return _answer(args, state, config, query, load_state, AgentError) | _freshness(state)


def _freshness(state: dict[str, Any]) -> dict[str, Any]:
    """Every query says whether the state still describes the project, so an agent never acts on stale data unknowingly."""
    from samanta.agent import staleness

    reasons = staleness(state)
    return {"stale": bool(reasons), **({"stale_reasons": reasons} if reasons else {})}


def _answer(args: argparse.Namespace, state: dict[str, Any], config: Any, query: Any, load_state: Any, AgentError: Any) -> dict[str, Any]:
    command = args.agent_command
    if command == "findings":
        changed = None
        if args.changed_since:
            changed = load_state(config.project_dir, "previous.json") if args.changed_since == "previous" else load_state(path=args.changed_since)
        return query.findings(
            state, dependency=args.dependency, file=args.file, engine=args.engine, code=args.code, certainty=args.certainty,
            min_severity=args.min_severity, changed_since=changed, limit=args.limit, cursor=args.cursor, evidence=args.evidence, full=args.full,
        )
    if command == "show":
        return query.show(state, args.id, evidence=not args.no_evidence)
    if command == "dependency":
        return query.dependency(state, args.distribution)
    if command == "graph":
        return query.graph(state, args.distribution, depth=args.depth)
    if command == "coverage":
        return query.coverage(state, dependency=args.dependency, classification=args.classification, file=args.file)
    raise AgentError("invalid-argument", f"unknown action {command!r}")  # argparse prevents this
