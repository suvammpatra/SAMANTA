# Audit of 0.1.0.dev0

After the first development sprint the whole implementation was reviewed for
correctness, security and architectural weaknesses, in a separate review pass
that was given the code but not the author's own assessment. Findings were
accepted only after they were reproduced. This page lists the confirmed defects, how each was fixed,
and the regression test that guards it (all in `tests/test_hardening.py`
unless noted).

Severity: **high** = data loss or the recorded program breaks; **medium** =
wrong results, misleading reports, or unsafe behaviour on crafted input;
**low** = robustness and usability.

| # | Severity | Defect | Fix | Regression test |
| --- | --- | --- | --- | --- |
| 1 | high | A wrapper kept by user code (`f = lib.f`) stayed bound to its first recorder: a later recording missed those calls. Wrappers copied into modules imported during a recording (`from .core import add`) were not restored. | Wrappers are cached process-wide and dispatch to the currently active recorder; wrapper-valued attributes become patches and are restored. | `test_stale_wrapper_reference_records_into_the_current_recording`, `test_wrappers_copied_into_lazily_imported_modules_are_restored` |
| 2 | high | Instrumentation could break the recorded program's imports (an object whose `__class__` property raises; a metaclass whose `__setattr__` raises). A failure in `start()` could leave the import hook installed. | `type()`-only checks, a guard per attribute (failures listed as skipped), rollback in `install()`. | `test_instrumentation_survives_hostile_attributes`, `test_failed_start_leaves_no_hooks_behind` |
| 3 | high | Saving the tape failed, losing the recording, when a value held an integer too large for `str()` or a lone surrogate. | Big integers stored as hex; tapes written with `ensure_ascii`; a failed save is reported with exit code 3. | `test_huge_ints_and_lone_surrogates_survive_save_and_load`, `test_cli_record_reports_unwritable_tape` (test_replay_safety.py) |
| 4 | medium (security) | Replay resolved targets by plain attribute walking, so a crafted tape could name `pkg:os.system` (a module imported by the package) or a classmethod receiver `{"$type": "module", "name": "os"}`. | Strict resolution: every step must be a class from the recorded packages, the callable must be defined there, a classmethod receiver must be the owner class or a subclass. | `test_replay_refuses_targets_reached_through_modules_or_defined_elsewhere` |
| 5 | medium | Malformed tapes crashed the CLI with tracebacks (wrong field types, binary files, deep nesting); exit code 1 was shared by "differences" and crashes; one unreadable tape aborted `samanta tapes`. | Deep structural validation on load; all read errors become `TapeFormatError`; exit code 2 for input errors and 3 for internal errors; per-file handling in `tapes`; internal replay failures become an `ERROR` result for that call. | `test_deep_tape_validation`, `test_unreadable_tape_files_raise_tape_format_errors`, `test_cli_reports_internal_errors_with_exit_code_3`, `test_cli_tapes_lists_unreadable_tapes`, `test_internal_replay_failures_become_error_results` |
| 6 | medium | A failure to encode a replayed outcome aborted the whole replay. | Guarded per call, reported as `ERROR`. | `test_unencodable_replay_outcome_becomes_error_result` |
| 7 | medium | Memory addresses inside exception messages (`<object at 0x...>`) made identical behaviour show as `CHANGED`. | Addresses normalised in exception messages, arguments and warning messages. | `test_exception_messages_with_addresses_replay_as_match`, `test_compare_ignores_addresses_in_exception_messages` |
| 8 | medium | Warnings raised by *other* threads during a recorded call were attributed to that call. | Capture through a `showwarning` hook that checks the thread; foreign warnings are re-displayed, not recorded. | `test_warnings_from_other_threads_are_not_attributed` |
| 9 | medium (security) | Redaction gaps: secrets inside strings (URLs with passwords, bearer tokens, `token=...`), `auth=(user, password)`, positional `*args`. Over-redaction of `max_tokens`. | Value-based scrubbing of every recorded string; `auth` in default keys; whole-word key matching with a quantity exemption; `positional_redaction: false` when positional values have no name. | `test_auth_tuples_are_redacted_and_quantities_are_not`, `test_unnamed_positional_arguments_are_flagged`, plus `tests/test_serializer.py` |
| 10 | medium | A module reloaded with `importlib.reload` during a recording was no longer instrumented. | Modules executed again are re-instrumented and their stale patches dropped. | `test_reloaded_modules_stay_instrumented` |
| 11 | low | SAMANTA's own error reporting could raise (exception whose `__str__` fails) inside the user's program. | `describe_error` never raises; traceback formatting guarded. | `test_error_reporting_survives_unprintable_exceptions` |
| 12 | low | Encoding a very large set sorted every element. | Sets above `max_items` are summarised without items. | `test_large_sets_are_summarised` |
| 13 | low | Ctrl+C during replay was caught and recorded as the call's outcome. | Re-raised unless the recording itself ended in `KeyboardInterrupt`. | `test_keyboard_interrupt_during_replay_propagates` |
| 14 | medium (security) | Decoding a reference could trigger a module's `__getattr__`; enum tags accepted any class and called it. | Static lookups only; enum tags must name an `Enum`. | `test_decode_does_not_trigger_module_getattr`, `test_enum_decoding_requires_an_enum_class` |
| 15 | low | `datetime.fold`, non-fixed tzinfo and composite `Flag` values were lost or wrong after decoding. | Stored explicitly; zone-rule tzinfo marked not reconstructable. | `test_datetime_fold_tzinfo_and_composite_flags_round_trip` |
| 16 | low | Malformed `pyproject.toml` (invalid TOML, `dependencies = "x"`) crashed `samanta init` and `samanta deps`. | Reported under "Not interpreted". | `test_dependency_analyzer_reports_malformed_pyproject` |
| 17 | medium (security) | `--tape C:evil` (Windows drive-relative) and similar names escaped the tape directory. | Tape names restricted to `[A-Za-z0-9_][A-Za-z0-9._-]*`. | `test_unsafe_tape_names_are_rejected` |
| 18 | low | `samanta record --help` printed "missing '--'". | Help handled first. | `test_record_help` |
| 19 | medium | A function returning a generator was marked replayable, but only the generator's `repr` was compared, so every replay "matched". | Lazy results (generators, coroutines) make the call not replayable, with the reason. | `test_functions_returning_generators_are_not_replayable` |
| 20 | low | Recording memory was unbounded. | `max_calls` (default 100 000) with a dropped-call count. | `test_max_calls_bounds_the_recording` |

## Suspected issues not confirmed as defects

* **Uninstalling while another thread is inside a wrapper.** Safe: wrappers
  check the active recorder at call time, and patch bookkeeping is under a
  lock. Calls in flight when recording stops are saved as `incomplete`.
* **`repr()` side effects.** Real for some libraries; not a SAMANTA bug.
  Addressed with the `call_repr = false` option.
* **One wrapper per function shared by several names.** The target name comes
  from the function's own `__module__`/`__qualname__`, so aliases record the
  defining location. Documented, intended.
* **Code compiled from strings (`<string>`) is never first-party.** Intended
  (there is no file to place under a project root); documented in
  architecture.md.

## Not fixed (known limitations)

Gaps the audit identified that need more than a fix: native I/O, background
threads and already-open handles are invisible to the side-effect guard; see
[replay-safety.md](replay-safety.md). Linux and macOS have not executed the
test suite yet; see the README's "Tested platforms".

**Update (0.2):** background threads are now policed during replay; Linux
and macOS run in CI. The second audit, with nine more security findings,
is in [audit-0.2.md](audit-0.2.md). Finding 19 above (generators not
replayable) was superseded: generators and async functions are now
recorded with their items and replayed (see tape-format.md, `stream`).
