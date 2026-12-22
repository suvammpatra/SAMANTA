"""``samanta mcp``: serve the agent queries to MCP clients over stdio (optional; standard library only)."""

from __future__ import annotations

import argparse
from typing import Any

NAME = "mcp"


def add_parser(subparsers: Any, add_format: Any) -> None:
    from samanta.agent.mcp import DEFAULT_MAX_BYTES

    p = subparsers.add_parser(NAME, help="run a read-only Model Context Protocol server on stdio over the saved agent state")
    p.add_argument("--project", metavar="DIR", help="project directory (default: the current directory)")
    p.add_argument("--allow-inspect", action="store_true",
                   help="also offer samanta_inspect, which runs the engines and rewrites .samanta/agent/state.json (may use the network)")
    p.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES, metavar="N",
                   help=f"refuse answers larger than N bytes, asking the client to filter or paginate (default {DEFAULT_MAX_BYTES})")


def run(args: argparse.Namespace) -> int:
    from pathlib import Path

    from samanta import cli
    from samanta.agent.mcp import serve_stdio

    if not 1024 <= args.max_bytes <= 16 * 1024 * 1024:
        raise cli.CliError("--max-bytes must be between 1024 and 16777216")
    project = Path(args.project) if args.project else cli._config().project_dir
    if not project.is_dir():
        raise cli.CliError(f"{project} is not a directory")
    serve_stdio(project, allow_inspect=args.allow_inspect, max_bytes=args.max_bytes)
    return cli.EXIT_OK
