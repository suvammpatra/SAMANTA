"""The agent interface: one saved, evidence-first state per project, and compact queries over it.

Typical use by a coding agent (or a person)::

    samanta agent inspect --break requests          # run the engines once, save the state
    samanta agent summary                           # ~1 KB: counts, top findings, errors
    samanta agent findings --min-severity medium    # brief findings, paginated
    samanta agent show 3fa2                         # one finding with its evidence

The same from Python::

    from samanta.agent import inspect_project, save_state, load_state, query
    state = inspect_project(".", breaks=["requests"])
    save_state(state)
    query.summary(load_state("."))

Read-only: nothing here installs, upgrades, executes project code or publishes.
"""

from samanta.agent import query
from samanta.agent.state import (
    NEXT_ACTIONS,
    AgentError,
    BreakTarget,
    floor_findings,
    input_fingerprint,
    inspect_project,
    load_state,
    save_state,
    staleness,
    state_path,
)

__all__ = [
    "NEXT_ACTIONS",
    "AgentError",
    "BreakTarget",
    "floor_findings",
    "input_fingerprint",
    "inspect_project",
    "load_state",
    "query",
    "save_state",
    "staleness",
    "state_path",
]
