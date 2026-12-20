# Changelog

All notable changes to SAMANTA are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow PEP 440.

## Unreleased

Hardening and validation phase. Details of every defect: docs/audit-0.1.md.

### Added
- Side-effect recording per call (file reads/writes, network, subprocesses,
  SQLite, environment) using PEP 578 audit hooks; `capture_effects` option.
- Replay safety policy: calls with recorded side effects other than file
  reads are skipped unless `--allow CATEGORY`; a runtime guard blocks
  disallowed operations during replay (new statuses `BLOCKED`, and `CHANGED`
  with an `effects` difference when a library starts doing something new).
- Replay of method calls on objects created by recorded calls (object
  lineage, `produced_by`, state verification before each call, `receiver_after`).
- `samanta replay --isolate [--timeout S]`: replay in a child process; new
  statuses `TIMEOUT`, `CRASHED`.
- New status `ERROR` for calls SAMANTA itself could not replay; exit code 3
  for internal errors, 130 for Ctrl+C.
- Value-based secret redaction (`redact_values`, `redact_patterns`),
  `call_repr`, `max_calls` options; `auth` added to default `redact_keys`.
- Warnings after `samanta record` when nothing was recorded, a package was
  never imported, or calls were dropped.
- GitHub Actions workflow: lint, tests on Linux/macOS/Windows × 3.11–3.14,
  wheel build and smoke test. Not yet run.
- docs/replay-safety.md, docs/audit-0.1.md, docs/experiments/audit_hook_probe.py.

### Fixed
- Wrappers kept by user code after a recording did not record in later
  recordings; wrappers copied into lazily imported modules were not restored.
- Instrumentation could break imports (objects lying about `__class__`,
  metaclasses refusing `setattr`); a failed start could leave hooks installed.
- Modules reloaded during a recording were no longer instrumented.
- Tapes could not be saved when values contained huge integers or lone
  surrogates (the recording was lost).
- Replay could be pointed by a crafted tape at objects outside the recorded
  packages (`pkg:os.system`, a classmethod receiver naming another module).
- Malformed tapes crashed the CLI with tracebacks; unreadable files in
  `samanta tapes` aborted the listing.
- Memory addresses inside exception and warning messages produced false
  `CHANGED` results.
- Warnings raised by other threads were attributed to the recorded call.
- `max_tokens`-style quantities were redacted; `auth=(user, password)` was not.
- Decoding could trigger a module's `__getattr__`; enum tags accepted non-enum
  classes; datetime `fold`, non-fixed tzinfo and composite flags were lossy.
- Errors in SAMANTA's own error reporting could propagate into the program.
- Sorting very large sets made encoding slow.
- Ctrl+C during replay was swallowed and recorded as an outcome.
- Malformed `pyproject.toml` / requirements files crashed `samanta init`/`deps`.
- `--tape` accepted names such as `C:evil` that escape the tape directory.
- `samanta record --help` printed an error instead of help.
- Functions returning generators were marked replayable although only the
  generator's repr was compared.

## 0.1.0.dev0 (first development release, not published)

### Added
- Recording engine: import-hook + attribute-wrapping instrumentation of
  configured packages; records calls from first-party code with arguments,
  return values, exceptions, warnings, caller location, thread, duration,
  parent call and pytest context.
- Faithful warning handling: correct `stacklevel` attribution through
  SAMANTA's wrappers, all warnings recorded, display unchanged under the
  program's filters.
- Safe JSON serialization with exact round-tripping of plain data, object
  summaries, limits, cycle detection and redaction of sensitive keys.
- JSON tape format v1 with atomic writes and validation on load.
- Replay engine with fnmatch filtering, determinism checks and strict mode.
- Tape-vs-tape comparison.
- Dependency metadata detection (pyproject dependencies, extras, PEP 735
  groups, requirements files).
- CLI: `init`, `deps`, `record`, `report`, `tapes`, `replay`, `compare`.
- pytest plugin: `--samanta-record`, `--samanta-tape`, `--samanta-package`.
- Examples: basic recording, programmatic API, pytest session, version drift.
