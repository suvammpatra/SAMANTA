"""``samanta risk``: deterministic, explainable upgrade risk from the evidence of every engine."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from samanta.commands import _common

NAME = "risk"


def add_parser(subparsers: Any, add_format: Any) -> None:
    from samanta.upgrade.risk import POLICIES

    p = subparsers.add_parser(NAME, help="score the risk of upgrading a dependency (or show the saved agent state's risk), with every factor explained")
    p.add_argument("distribution", nargs="?", help="assess upgrading this distribution (default: the risk in .samanta/agent/state.json)")
    p.add_argument("--to", dest="to_version", metavar="VERSION", help="target release (default: ADVISOR's recommendation)")
    p.add_argument("--from", dest="from_version", metavar="VERSION", help="baseline release (default: the installed version)")
    p.add_argument("--policy", metavar="NAME|FILE", help=f"scoring policy: {', '.join(POLICIES)} or a JSON file (default: config risk_policy, else default)")
    p.add_argument("--compare", metavar="FILE", help="compare with an earlier 'samanta risk --format json' output")
    p.add_argument("--fail-on", choices=("low", "medium", "high", "never"), default="never",
                   help="exit 1 when a dependency's band is at least this (default: never)")
    p.add_argument("--tape", action="append", default=[], metavar="NAME", help="use this tape's observations (repeatable)")
    p.add_argument("--baseline", metavar="TAPE", help="with --candidate: REGRESSION evidence (behaviour dimension)")
    p.add_argument("--candidate", metavar="TAPE", help="tape recorded with the target version")
    p.add_argument("--no-security", action="store_true", help="do not use advisories (security is then 'not assessed')")
    _common.add_release_args(p)
    _common.add_advisory_args(p)
    _common.add_common_args(p, verbose="list every factor of every dependency (default: the top five per dependency)")
    add_format(p)


def policy(args: argparse.Namespace, config: Any, cli: Any) -> Any:
    from samanta.upgrade.risk import POLICIES, PolicyError, load_policy

    chosen = args.policy or config.risk_policy
    if chosen is None:
        spec: Any = None
    elif chosen in POLICIES:
        spec = chosen
    else:
        path = Path(chosen) if args.policy else config.project_dir / chosen  # a configured file is relative to the project
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise cli.CliError(f"--policy {chosen}: not a known policy ({', '.join(POLICIES)}) and not a readable JSON file: {exc}") from exc
    try:
        return load_policy(spec)
    except PolicyError as exc:
        raise cli.CliError(f"policy: {exc}") from exc


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.reports.intelligence import risk_text
    from samanta.upgrade.risk import compare_risk

    config = cli._config()
    chosen = policy(args, config, cli)
    if args.distribution is None:
        data = _from_state(config, cli, chosen)
    else:
        data = _assess(args, config, cli, chosen)
    if args.compare:
        try:
            previous = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise cli.CliError(f"--compare {args.compare}: {exc}") from exc
        if not isinstance(previous, dict) or previous.get("kind") != "risk":
            raise cli.CliError(f"--compare {args.compare}: not the JSON output of 'samanta risk'")
        data["comparison"] = compare_risk(previous, data)
    _common.finish(args, data, lambda: risk_text(data, args.verbose), cli)
    rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
    fails = args.fail_on != "never" and any(d["band"] in rank and rank[d["band"]] >= rank[args.fail_on.upper()] for d in data["dependencies"])
    return cli.EXIT_DIFFERENCES if fails else cli.EXIT_OK


def _from_state(config: Any, cli: Any, chosen: Any) -> dict[str, Any]:
    """Re-score the saved agent state's findings under the chosen policy (the evidence is not re-collected)."""
    from samanta.agent import AgentError, load_state
    from samanta.evidence import Finding
    from samanta.upgrade.risk import assess_risk

    try:
        state = load_state(config.project_dir)
    except AgentError as exc:
        raise cli.CliError(f"{exc.message} (give a DISTRIBUTION, or run 'samanta agent inspect' first)") from exc
    if not state.get("risk"):
        raise cli.CliError("the saved agent state has no risk assessment; run 'samanta agent inspect' again")
    findings = [Finding.from_dict(_full(record, state)) for record in state["findings"] if record["engine"] != "risk"]
    assessed = {d["distribution"]: set(d["assessed"]) for d in state["risk"]["dependencies"]}
    targets = {d["distribution"]: d["target"] for d in state["risk"]["dependencies"] if d.get("target")}
    report = assess_risk(findings, assessed=assessed, policy=chosen, targets=targets)
    data = report.to_dict()
    data["source"] = "agent state " + str(state.get("created"))
    return data


def _full(record: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    from samanta.evidence import Location

    locations = []
    for text in record.get("locations", []):
        file, _, line = text.rpartition(":")
        locations.append(Location(file, int(line)).to_dict() if line.isdigit() else Location(text, 0).to_dict())
    return {**record, "evidence": [state["evidence"][e] for e in record["evidence"] if e in state["evidence"]],
            "locations": locations, "limitations": record.get("limitations", record.get("open_questions", []))}


def _assess(args: argparse.Namespace, config: Any, cli: Any, chosen: Any) -> dict[str, Any]:
    from samanta.upgrade.plan import UpgradeError, plan_upgrade

    if bool(args.baseline) != bool(args.candidate):
        raise cli.CliError("give both --baseline and --candidate, or neither")
    history = _common.history(args, config, cli)
    store = None if args.no_security else _common.advisory_store(args, config, cli)
    try:
        plan = plan_upgrade(config.project_dir, args.distribution, to_version=args.to_version, from_version=args.from_version, history=history,
                            store=store, tapes=_common.tapes(args.tape, cli),
                            baseline=cli._load(args.baseline) if args.baseline else None,
                            candidate=cli._load(args.candidate) if args.candidate else None,
                            risk_policy=chosen, offline=args.offline, plan_fixes_too=False, exclude=_common.exclude(args, config))
    except UpgradeError as exc:
        raise cli.CliError(str(exc)) from exc
    finally:
        if store is not None:
            store.close()
        if history.cache is not None:
            history.cache.close()
    if "risk" not in plan.reports:
        raise cli.CliError("; ".join(plan.notes) or f"no upgrade target for {args.distribution}")
    data = plan.reports["risk"].to_dict()
    data["upgrade"] = {"distribution": plan.distribution, "from": plan.installed, "to": plan.target, "verification_level": plan.level}
    data["notes"] = plan.notes
    # The findings behind the factors (and the listed unknowns, estimates and current-state items), so every id resolves here.
    cited = {i for d in data["dependencies"] for key in ("unknown_findings", "predictions", "current_vulnerabilities", "current_state")
             for i in d.get(key, [])} | {i for d in data["dependencies"] for f in d["factors"] for i in f["findings"]}
    data["findings"] = [*data["findings"], *[f.to_dict() for f in plan.findings if f.id in cited]]
    return data
