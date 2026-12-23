"""``samanta fix``: reviewable fix plans (unified diffs); files change only on an explicit, confirmed ``--apply``."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from samanta.commands import _common

NAME = "fix"


def add_parser(subparsers: Any, add_format: Any) -> None:
    p = subparsers.add_parser(NAME, help="plan reviewable fixes for an upgrade or vulnerabilities (a diff); apply only with --apply after confirmation")
    p.add_argument("distribution", nargs="*", metavar="DIST", help="plan fixes for upgrading these distributions (see --to)")
    p.add_argument("--to", dest="to_version", metavar="VERSION", help="target release for a single DIST (default: the newest stable release)")
    p.add_argument("--security", action="store_true", help="plan constraint changes that allow the fixed versions of known vulnerabilities")
    p.add_argument("--validate", action="store_true", help="check every fix on a temporary copy of the project before showing the plan")
    p.add_argument("--show", metavar="PLAN", help="print a saved plan and its diff")
    p.add_argument("--list", action="store_true", help="list saved plans")
    p.add_argument("--apply", metavar="PLAN", help="apply a saved plan's applicable fixes (backs up every file first)")
    p.add_argument("--only", action="append", default=None, metavar="FIX", help="with --apply: only this fix id (repeatable)")
    p.add_argument("--restore", metavar="PLAN", help="put back the files an applied plan changed")
    p.add_argument("--force", action="store_true", help="with --restore: restore even files edited after the plan was applied")
    p.add_argument("--yes", action="store_true", help="with --apply/--restore: do not ask for confirmation")
    _common.add_release_args(p)
    _common.add_advisory_args(p)
    _common.add_common_args(p)
    add_format(p)


def run(args: argparse.Namespace) -> int:
    from samanta import cli
    from samanta.upgrade.fix import FixError

    config = cli._config()
    actions = [bool(args.distribution or args.security), bool(args.show), args.list, bool(args.apply), bool(args.restore)]
    if sum(actions) != 1:
        raise cli.CliError("choose one: DIST... / --security (plan), --show PLAN, --list, --apply PLAN or --restore PLAN")
    misplaced = [flag for flag, given, allowed in (
        ("--only", args.only is not None, args.apply), ("--force", args.force, args.restore), ("--yes", args.yes, args.apply or args.restore),
        ("--validate", args.validate, actions[0]), ("--to", args.to_version, actions[0])) if given and not allowed]
    if misplaced:
        raise cli.CliError(f"{', '.join(misplaced)}: not used by this action (--only with --apply, --force with --restore, "
                           "--yes with --apply/--restore, --validate and --to when planning)")
    try:
        if args.list:
            return _list(args, config, cli)
        if args.show:
            return _show(args, config, cli)
        if args.apply:
            return _apply(args, config, cli)
        if args.restore:
            return _restore(args, config, cli)
        return _plan(args, config, cli)
    except FixError as exc:
        raise cli.CliError(str(exc)) from exc


def _confirm(args: argparse.Namespace, question: str) -> bool:
    if args.yes:
        return True
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(f"{question} [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def _plan(args: argparse.Namespace, config: Any, cli: Any) -> int:
    from samanta.analyzers.breaking import BreakError, analyze_break
    from samanta.reports.intelligence import fix_text
    from samanta.upgrade.fix import plan_fixes, save_plan, validate_plan

    if args.to_version and len(args.distribution) != 1:
        raise cli.CliError("--to needs exactly one DIST")
    history = _common.history(args, config, cli)
    store = _common.advisory_store(args, config, cli) if args.security else None
    exclude = _common.exclude(args, config)
    try:
        reports = []
        for name in args.distribution:
            try:
                reports.append(analyze_break(config.project_dir, name, to_version=args.to_version, history=history, remap=True, exclude=exclude))
            except BreakError as exc:
                raise cli.CliError(f"{name}: {exc}") from exc
        security = None
        if store is not None:
            from samanta.upgrade.security import analyze_security

            security = analyze_security(config.project_dir, store=store, offline=args.offline, refresh=args.refresh, exclude=exclude)
        plan = plan_fixes(config.project_dir, break_reports=reports, history=history, security=security,
                          upgrades={r.distribution: r.to_version for r in reports})
        if args.validate:
            plan = validate_plan(plan, break_reports=reports, history=history)
    finally:
        if store is not None:
            store.close()
        if history.cache is not None:
            history.cache.close()
    directory = save_plan(plan) if (plan.fixes or plan.manual) else None
    data = plan.to_dict() | {"saved": str(directory) if directory else None}
    diff = plan.diff()
    _common.finish(args, data, lambda: fix_text(data, diff, args.verbose), cli)
    return cli.EXIT_OK


def _show(args: argparse.Namespace, config: Any, cli: Any) -> int:
    from samanta.reports.intelligence import fix_text
    from samanta.upgrade.fix import FIX_DIR, load_plan

    plan = load_plan(config.project_dir, args.show)
    data = plan.to_dict()
    # The diff as planned (saved with the plan): recomputing it would fail, or mislead, once the files changed or the plan was applied.
    saved = config.project_dir / FIX_DIR / plan.id / "changes.patch"
    try:
        diff = saved.read_bytes().decode("utf-8") if saved.is_file() else plan.diff()
    except (OSError, UnicodeDecodeError) as exc:
        raise cli.CliError(f"plan {plan.id}: unreadable changes.patch: {exc}") from exc
    if plan.applied:
        data["notes"] = [*data["notes"], f"this plan is applied; undo with: samanta fix --restore {plan.id}"]
    _common.finish(args, data | {"diff": diff}, lambda: fix_text(data, diff, args.verbose), cli)
    return cli.EXIT_OK


def _list(args: argparse.Namespace, config: Any, cli: Any) -> int:
    from samanta.upgrade.fix import FIX_DIR

    plans = []
    directory = config.project_dir / FIX_DIR
    for path in sorted(directory.glob("*/plan.json")) if directory.is_dir() else []:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            plans.append({"id": path.parent.name, "error": str(exc)})
            continue
        plans.append({"id": doc.get("id"), "created": doc.get("created"), **doc.get("summary", {}),
                      "applied": (path.parent / "backup.json").is_file()})
    data = {"kind": "fix-plans", "directory": str(directory), "plans": plans}

    def text() -> str:
        if not plans:
            return f"No saved fix plans in {directory}."
        return "\n".join(f"{p['id']}  {p.get('created', '?')}  " + (f"error: {p['error']}" if "error" in p else
                         f"{p.get('applicable', 0)} applicable, {p.get('manual', 0)} manual" + ("  [applied]" if p["applied"] else ""))
                         for p in plans)

    _common.finish(args, data, text, cli)
    return cli.EXIT_OK


def _apply(args: argparse.Namespace, config: Any, cli: Any) -> int:
    from samanta.upgrade.fix import apply_plan, load_plan, stage_plan

    plan = load_plan(config.project_dir, args.apply)
    staged = stage_plan(plan, args.only)  # every check first: a clear error before any diff or question
    if args.format != "json" or not args.yes:
        print(staged.diff(), file=sys.stderr)
    question = f"Apply {len(staged.fixes)} fix(es) to {', '.join(sorted(staged.files))}?"
    if not _confirm(args, question):
        raise cli.CliError("not applied: confirm interactively or pass --yes (nothing was changed)")
    result = apply_plan(plan, approved=True, fix_ids=args.only)
    data = {"kind": "fix-applied", **result, "restore": f"samanta fix --restore {plan.id}"}
    _common.finish(args, data, lambda: f"Applied {len(result['applied'])} fix(es) to {', '.join(result['files'])}.\n"
                                       f"Backup: {result['backup']}\nUndo with: samanta fix --restore {plan.id}", cli)
    return cli.EXIT_OK


def _restore(args: argparse.Namespace, config: Any, cli: Any) -> int:
    from samanta.upgrade.fix import restore_backup

    if not _confirm(args, f"Restore the files changed by plan {args.restore} from its backup?"):
        raise cli.CliError("not restored: confirm interactively or pass --yes (nothing was changed)")
    result = restore_backup(config.project_dir, args.restore, approved=True, force=args.force)
    data = {"kind": "fix-restored", **result}
    _common.finish(args, data, lambda: f"Restored {', '.join(result['restored'])} from plan {args.restore}'s backup.", cli)
    return cli.EXIT_OK
