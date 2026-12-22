"""CLI commands added in 2.0, one module each.

Every module defines ``NAME``, ``add_parser(subparsers, add_format)`` and
``run(args) -> int``. :mod:`samanta.cli` registers them after the 1.x
commands, whose definitions stay in ``cli.py`` unchanged.
"""

from __future__ import annotations

from samanta.commands import agent, breaking, coverage, graph

COMMANDS = (breaking, graph, coverage, agent)

__all__ = ["COMMANDS"]
