"""CLI commands added in 2.0, one module each.

Every module defines ``NAME``, ``add_parser(subparsers, add_format)`` and
``run(args) -> int``. :mod:`samanta.cli` registers them after the 1.x
commands, whose definitions stay in ``cli.py`` unchanged.
"""

from __future__ import annotations

from samanta.commands import (
    advise,
    agent,
    breaking,
    changes,
    coverage,
    ecosystem,
    fix,
    graph,
    mcp,
    predict,
    regression,
    risk,
    security,
    upgrade,
)

COMMANDS = (breaking, graph, coverage, security, changes, regression, ecosystem, predict, risk, advise, fix, upgrade, agent, mcp)

__all__ = ["COMMANDS"]
