"""Command-line interface: ``samanta <command>``.

Exit codes: 0 success; 1 differences found (replay/compare) or the recorded
command's own non-zero exit code (record); 2 usage, configuration or input
error (bad tape, unknown option); 3 internal SAMANTA error (a bug: please
report it with the printed traceback); 130 interrupted.
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path
from typing import Any

from samanta import __version__

EXIT_OK = 0
EXIT_DIFFERENCES = 1
EXIT_USAGE = 2
EXIT_INTERNAL = 3
EXIT_INTERRUPTED = 130


class CliError(Exception):
    """A user-facing error: printed without a traceback, exit code 2."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="samanta",
        description="SAMANTA - record, replay and compare how your code uses third-party libraries.",
    )
    parser.add_argument("--version", action="version", version=f"samanta {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    p = sub.add_parser("init", help="create samanta.toml from the project's declared dependencies")
    p.add_argument("--force", action="store_true", help="overwrite an existing samanta.toml")
    p.add_argument("--package", "-p", action="append", default=[], metavar="NAME", help="import name to record (repeatable); overrides detection")

    p = sub.add_parser("deps", help="show declared dependencies, installed versions and import names")
    p.add_argument("--json", action="store_true", help="print machine-readable JSON")

    p = sub.add_parser(
        "record",
        help="run a Python command and record its third-party calls",
        usage="samanta record [--tape NAME] [--package NAME ...] -- <command> [args...]",
    )
    p.add_argument("--tape", metavar="NAME", help="tape file name (default: timestamped)")
    p.add_argument("--package", "-p", action="append", default=[], metavar="NAME", help="import name to record (repeatable); overrides samanta.toml")

    p = sub.add_parser("report", help="summarise a recorded tape")
    p.add_argument("tape", nargs="?", help="tape path or name (default: most recent)")
    p.add_argument("--verbose", "-v", action="store_true")

    p = sub.add_parser("tapes", help="list recorded tapes")

    p = sub.add_parser("replay", help="re-execute recorded calls against installed libraries and report differences")
    p.add_argument("tape", nargs="?", help="tape path or name (default: most recent)")
    p.add_argument("--include", action="append", default=[], metavar="PATTERN", help="only replay targets matching this fnmatch pattern")
    p.add_argument("--exclude", action="append", default=[], metavar="PATTERN", help="skip targets matching this fnmatch pattern")
    p.add_argument("--check-determinism", action="store_true", help="run each call twice and flag unstable results")
    p.add_argument("--strict", action="store_true", help="also compare private attributes of returned objects")
    p.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="CATEGORY",
        help="side effects replay may perform, besides file reads (repeatable): "
        "file-write, network, subprocess, database, environment, or all",
    )
    p.add_argument("--isolate", action="store_true", help="replay in a child process so crashes and hangs cannot stop SAMANTA")
    p.add_argument("--timeout", type=float, metavar="SECONDS", help="per-call time limit (requires --isolate)")
    p.add_argument("--json", metavar="FILE", help="also write the full report as JSON")
    p.add_argument("--verbose", "-v", action="store_true", help="list matched and skipped calls too")

    p = sub.add_parser("compare", help="compare two tapes call by call")
    p.add_argument("baseline", help="baseline tape path or name")
    p.add_argument("candidate", help="candidate tape path or name")
    p.add_argument("--strict", action="store_true", help="also compare private attributes of returned objects")
    p.add_argument("--json", metavar="FILE", help="also write the full comparison as JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    command: list[str] = []
    if args_list[:1] == ["record"]:
        if "--" not in args_list and not {"-h", "--help"} & set(args_list):
            print("samanta record: missing '--' before the command, e.g. samanta record -- pytest", file=sys.stderr)
            return EXIT_USAGE
        if "--" in args_list:
            split = args_list.index("--")
            args_list, command = args_list[:split], args_list[split + 1 :]
    parser = build_parser()
    args = parser.parse_args(args_list)
    if args.command is None:
        parser.print_help()
        return EXIT_USAGE
    handler = _HANDLERS[args.command]
    try:
        return handler(args, command) if args.command == "record" else handler(args)
    except CliError as exc:
        print(f"samanta {args.command}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print(f"samanta {args.command}: interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    except Exception:
        # Distinct from "differences found" (1) and usage errors (2), so CI can tell them apart.
        print(f"samanta {args.command}: internal error (this is a SAMANTA bug; please report it):", file=sys.stderr)
        traceback.print_exc()
        return EXIT_INTERNAL


def _config() -> Any:
    from samanta.config import ConfigError, load_config

    try:
        return load_config()
    except ConfigError as exc:
        raise CliError(str(exc)) from exc


def cmd_init(args: argparse.Namespace) -> int:
    from samanta.analyzers.dependency import analyze_project
    from samanta.config import CONFIG_FILE, DEFAULT_TAPE_DIR, render_config

    project_dir = Path.cwd()
    target = project_dir / CONFIG_FILE
    if target.exists() and not args.force:
        raise CliError(f"{target} already exists (use --force to overwrite)")
    notes: list[str] = []
    if args.package:
        packages = list(dict.fromkeys(args.package))
        notes.append("Packages given on the command line.")
    else:
        report = analyze_project(project_dir)
        packages = report.runtime_import_names()
        if report.sources:
            notes.append(f"Packages detected from installed runtime dependencies declared in: {', '.join(report.sources)}.")
        missing = [d.name for d in report.dependencies if d.group == "runtime" and d.status == "not-installed"]
        if missing:
            notes.append(f"Declared but not installed (not added): {', '.join(missing)}.")
        if not packages:
            notes.append("No installed runtime dependencies detected: add import names to 'packages' before recording.")
    target.write_text(render_config(packages, notes), encoding="utf-8")
    (project_dir / DEFAULT_TAPE_DIR).mkdir(parents=True, exist_ok=True)
    print(f"Created {target}")
    print(f"Packages to record: {', '.join(packages) if packages else '(none - edit samanta.toml)'}")
    print(f"Tapes will be written to {DEFAULT_TAPE_DIR}/")
    print("Next: samanta record -- <command>   (e.g. samanta record -- pytest)")
    return EXIT_OK


def cmd_deps(args: argparse.Namespace) -> int:
    from samanta.analyzers.dependency import analyze_project
    from samanta.config import find_project_dir
    from samanta.reporting import dependency_report

    report = analyze_project(find_project_dir())
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(dependency_report(report))
    return EXIT_OK


def cmd_record(args: argparse.Namespace, command: list[str]) -> int:
    from samanta.core import runner
    from samanta.core.recorder import Recorder, RecordingError
    from samanta.reporting import recording_report, recording_warnings
    from samanta.storage.tape import new_tape_path

    config = _config()
    packages = args.package or config.packages
    try:
        runner.plan(command)  # validate before instrumenting anything
        recorder = Recorder(
            packages,
            project_roots=config.project_roots,
            limits=config.limits,
            capture_warnings=config.capture_warnings,
            capture_effects=config.capture_effects,
            max_calls=config.max_calls,
            command=command,
        )
        path = new_tape_path(config.tape_dir, args.tape)
    except (runner.UnsupportedCommand, RecordingError, ValueError) as exc:
        raise CliError(str(exc)) from exc

    try:
        recorder.start()
    except RecordingError as exc:
        raise CliError(str(exc)) from exc
    try:
        exit_code = runner.run(command)
    finally:
        tape = recorder.stop()
        try:
            tape.save(path)
        except (OSError, ValueError) as exc:
            print(f"\n[samanta] ERROR: the tape could not be saved to {path}: {exc}", file=sys.stderr)
            saved = False
        else:
            saved = True
    print("", file=sys.stderr)
    if not saved:
        return EXIT_INTERNAL
    print(f"[samanta] recorded {len(tape.calls)} calls to {', '.join(recorder.packages)} -> {path}", file=sys.stderr)
    for warning in recording_warnings(tape):
        print(f"[samanta] warning: {warning}", file=sys.stderr)
    if tape.errors:
        print(recording_report(tape), file=sys.stderr)
    return exit_code


def cmd_report(args: argparse.Namespace) -> int:
    from samanta.reporting import recording_report

    tape = _load(args.tape)
    print(recording_report(tape, verbose=args.verbose))
    return EXIT_OK


def cmd_tapes(args: argparse.Namespace) -> int:
    from samanta.storage.tape import TapeFormatError, list_tapes, load_tape

    config = _config()
    tapes = list_tapes(config.tape_dir)
    if not tapes:
        print(f"No tapes in {config.tape_dir}")
        return EXIT_OK
    for path in tapes:
        try:
            tape = load_tape(path)
        except (TapeFormatError, OSError) as exc:
            print(f"{path.name}  (unreadable: {exc})")
            continue
        print(f"{path.name}  {tape.metadata.get('created_at')}  {len(tape.calls)} calls  packages: {', '.join(tape.packages)}")
    return EXIT_OK


def cmd_replay(args: argparse.Namespace) -> int:
    from samanta.core import effects
    from samanta.core.isolation import IsolationError
    from samanta.core.replay import replay_tape
    from samanta.reporting import replay_report

    try:
        allow = effects.DEFAULT_REPLAY_ALLOW | effects.validate_categories(args.allow)
    except ValueError as exc:
        raise CliError(str(exc)) from exc
    if args.timeout is not None and not args.isolate:
        raise CliError("--timeout requires --isolate (a call running inside SAMANTA's own process cannot be stopped safely)")
    if args.timeout is not None and not args.timeout > 0:
        raise CliError("--timeout must be a positive number of seconds")
    tape = _load(args.tape)
    try:
        report = replay_tape(
            tape,
            include=args.include,
            exclude=args.exclude,
            check_determinism=args.check_determinism,
            strict=args.strict,
            allow=allow,
            isolate=args.isolate,
            timeout=args.timeout,
        )
    except IsolationError as exc:
        print(f"samanta replay: {exc}", file=sys.stderr)
        return EXIT_INTERNAL
    print(replay_report(report, verbose=args.verbose))
    if args.json:
        _write_json(args.json, report.to_dict())
    return EXIT_DIFFERENCES if report.has_differences else EXIT_OK


def cmd_compare(args: argparse.Namespace) -> int:
    from samanta.core.comparator import compare_tapes
    from samanta.reporting import comparison_report

    comparison = compare_tapes(_load(args.baseline), _load(args.candidate), strict=args.strict)
    print(comparison_report(comparison))
    if args.json:
        _write_json(args.json, comparison.to_dict())
    return EXIT_DIFFERENCES if comparison.has_differences else EXIT_OK


def _load(reference: str | None) -> Any:
    from samanta.storage.tape import TapeFormatError, load_tape, resolve_tape

    config = _config()
    try:
        return load_tape(resolve_tape(reference, config.tape_dir))
    except (OSError, TapeFormatError) as exc:
        raise CliError(str(exc)) from exc


def _write_json(path: str, data: dict[str, Any]) -> None:
    try:
        Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    except OSError as exc:
        raise CliError(f"could not write the JSON report to {path}: {exc}") from exc
    print(f"JSON report written to {path}")


_HANDLERS = {
    "init": cmd_init,
    "deps": cmd_deps,
    "record": cmd_record,
    "report": cmd_report,
    "tapes": cmd_tapes,
    "replay": cmd_replay,
    "compare": cmd_compare,
}


if __name__ == "__main__":
    raise SystemExit(main())
