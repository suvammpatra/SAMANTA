"""SAMANTA: Python dependency intelligence toolkit.

SAMANTA records how application code calls into third-party libraries, stores
those interactions as JSON "tapes", replays them against the currently
installed library versions and reports behavioural differences.

Public API (details: docs/api-reference.md)::

    import samanta

    with samanta.record(packages=["packaging"]) as recorder:
        ...  # run code that uses the packages
    tape = recorder.tape          # samanta.Tape
    tape.save("my.tape.json")

    report = samanta.replay(samanta.load_tape("my.tape.json"))
    comparison = samanta.compare(tape_a, tape_b)
    surface = samanta.analyze_surface(".")       # SURFACE: APIs the project uses
    floor = samanta.analyze_floor(".")           # FLOOR: are the minimum versions right?
    brk = samanta.analyze_break(".", "requests")  # BREAK: what an upgrade breaks in this project
    graph = samanta.build_graph(".")              # GRAPH: direct/transitive dependencies, problems
    cov = samanta.analyze_coverage(".", tapes=[tape])  # COVERAGE: static vs observed API usage
    state = samanta.inspect_project(".")          # the agent state (see samanta.agent)

Upgrade intelligence (2.0; details: docs/upgrade.md)::

    sec = samanta.analyze_security(".")                     # SECURITY: known vulnerabilities, exposure
    cmap = samanta.analyze_changes(".", "requests", to_version="2.32.3")  # CHANGE-MAP
    reg = samanta.analyze_regression(".", tape_a, candidate=tape_b)       # REGRESSION
    eco = samanta.analyze_ecosystem(".")                    # ECOSYSTEM: concentration, activity
    risk = samanta.assess_risk(findings, assessed=...)      # RISK: explainable bands
    advice = samanta.advise(".", history=history)           # ADVISOR: recommended versions
    plan = samanta.plan_fixes(".", break_reports=[brk])     # AUTO-FIX: a reviewable plan (never applied here)
    upgrade = samanta.plan_upgrade(".", "requests", history=history)      # every engine for one upgrade

PYTEST_DONT_REWRITE: SAMANTA's pytest plugin needs no assertion rewriting, and
under ``samanta record -- pytest`` this package is imported before pytest starts.
"""

__version__ = "2.0.0rc1"

from typing import Any

# Imported on first use (PEP 562), so that ``samanta --version`` and commands
# that need only part of the package start quickly.
_LAZY = {
    "TapeComparison": ("samanta.core.comparator", "TapeComparison"),
    "compare": ("samanta.core.comparator", "compare_tapes"),
    "Recorder": ("samanta.core.recorder", "Recorder"),
    "record": ("samanta.core.recorder", "record"),
    "ReplayReport": ("samanta.core.replay", "ReplayReport"),
    "replay": ("samanta.core.replay", "replay_tape"),
    "Tape": ("samanta.storage.tape", "Tape"),
    "load_tape": ("samanta.storage.tape", "load_tape"),
    "analyze_surface": ("samanta.analyzers.api_surface", "analyze_surface"),
    "analyze_floor": ("samanta.analyzers.dependency_floor", "analyze_floor"),
    "analyze_break": ("samanta.analyzers.breaking", "analyze_break"),
    "build_graph": ("samanta.analyzers.graph", "build_graph"),
    "analyze_coverage": ("samanta.upgrade.coverage", "analyze_coverage"),
    "inspect_project": ("samanta.agent.state", "inspect_project"),
    "analyze_security": ("samanta.upgrade.security", "analyze_security"),
    "analyze_changes": ("samanta.upgrade.change_map", "analyze_changes"),
    "analyze_regression": ("samanta.upgrade.regression", "analyze_regression"),
    "analyze_ecosystem": ("samanta.upgrade.ecosystem", "analyze_ecosystem"),
    "predict_upgrade": ("samanta.upgrade.predict", "predict_upgrade"),
    "assess_risk": ("samanta.upgrade.risk", "assess_risk"),
    "advise": ("samanta.upgrade.advisor", "advise"),
    "plan_fixes": ("samanta.upgrade.fix", "plan_fixes"),
    "apply_plan": ("samanta.upgrade.fix", "apply_plan"),
    "plan_upgrade": ("samanta.upgrade.plan", "plan_upgrade"),
}


def __getattr__(name: str) -> Any:
    try:
        module_name, attribute = _LAZY[name]
    except KeyError:
        raise AttributeError(f"module 'samanta' has no attribute {name!r}") from None
    import importlib

    value = getattr(importlib.import_module(module_name), attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY))


__all__ = [
    "__version__",
    "Recorder",
    "ReplayReport",
    "Tape",
    "TapeComparison",
    "advise",
    "analyze_break",
    "analyze_changes",
    "analyze_coverage",
    "analyze_ecosystem",
    "analyze_floor",
    "analyze_regression",
    "analyze_security",
    "analyze_surface",
    "apply_plan",
    "assess_risk",
    "build_graph",
    "plan_fixes",
    "plan_upgrade",
    "predict_upgrade",
    "compare",
    "inspect_project",
    "load_tape",
    "record",
    "replay",
]
