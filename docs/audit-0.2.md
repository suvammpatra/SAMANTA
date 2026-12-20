# Audit for 0.2.0.dev0

The second audit started from the CI results of the first push and a security
review of everything that reads untrusted input. That covers tapes, configuration,
the isolation protocol, and (new in this release) package archives and
index responses. A finding is listed only after it was reproduced. Each fix
has a regression test that fails without it.

Severity: **high** = arbitrary code reachable, data loss, or a broken build;
**medium** = wrong results, or unsafe behaviour on crafted input;
**low** = robustness.

## Confirmed defects

| # | Severity | Defect (how it was reproduced) | Fix | Regression test |
| --- | --- | --- | --- | --- |
| A1 | high (CI) | `test_full_workflow` failed on Ubuntu (3.12, 3.13, 3.14 across two runs): replay reported 0 differences after the library was "upgraded". The test rewrote a module with a same-size edit within the same second, and CPython validates `.pyc` files by whole-second mtime and size, so it loaded the old bytecode. Reproduced in WSL Ubuntu: 2 failures in 12 runs. | Test fixtures that rewrite library sources discard `__pycache__` (`write_fakelib`, `rewrite_module`). Not a SAMANTA runtime defect. | `test_rewriting_fakelib_never_serves_stale_bytecode` (tests/test_cli.py); 0 failures in 40 WSL runs after the fix |
| S1 | high (security) | A crafted tape naming a standard-library module as its package (`"packages": {"nt": {}}`, target `nt:getpid`) was replayed: target resolution only required the target to come from a recorded package, and the tape chose the package. | Package names in tapes and recorder options must be valid identifiers, must not be in `sys.stdlib_module_names`, and must not be `samanta`. They are checked on load, in `ReplaySession`, and for in-memory tapes. | `test_tape_naming_stdlib_or_samanta_as_package_is_rejected`, `test_in_memory_tape_naming_stdlib_is_refused_by_replay` (tests/test_security.py) |
| S2 | medium (security) | The built-in `key=value` secret pattern was quadratic: `"a_" * 2000` took 0.39 s and longer inputs grew as n². One recorded string could stall recording. | All built-in value patterns rewritten for linear time (anchored starts with lookbehind, bounded repetition). An adversarial scan of every pattern found no super-linear case, and 1 MB inputs take 0.3 to 0.9 s. | `test_builtin_redaction_runs_in_linear_time`, `test_builtin_redaction_still_masks_after_the_rewrite` |
| S3 | medium (security) | User and tape `redact_patterns` were compiled and run unchecked. A tape carrying `(a+)+$` stalls any process that loads it and records with its limits. | A structural regex check, run on the parsed pattern tree, rejects nested unbounded repeats, ambiguous alternation inside unbounded repeats (`(a\|ab)*`), backreferences, patterns over 500 characters and more than 64 patterns. It applies to configuration, tapes and directly built `Scrubber`s. | `test_dangerous_redaction_patterns_are_refused`, `test_ordinary_redaction_patterns_are_accepted`, `test_tape_with_catastrophic_pattern_is_rejected`, `test_config_with_catastrophic_or_too_many_patterns_is_rejected`, `test_scrubber_refuses_unsafe_patterns_even_when_built_directly` |
| S4 | medium (security) | Resource exhaustion through tape contents: absurd limits (`max_items: 10**12`) were accepted, and deeply nested JSON could exhaust the stack during validation. | Ceilings on every limit (`max_depth` 50, `max_items` 100 000, `max_string` 10 000 000, `max_repr` 1 000 000), in tapes and configuration. Tape JSON nesting is capped at 256 levels and checked iteratively before validation. | `test_absurd_limits_in_a_tape_are_rejected`, `test_deeply_nested_tape_is_rejected_on_load` |
| S5 | medium (security) | Importing the target module during replay was not guarded. A module that writes files or opens sockets at import time ran unguarded the first time replay imported it. | Target resolution runs under the replay guard. A blocked import-time effect makes the call `BLOCKED` with the module named. | `test_import_time_side_effects_are_blocked_during_replay` |
| S6 | medium (security) | Threads started by a replayed library were not policed. A library doing its I/O on a background thread escaped the guard, and the thread could outlive the replay. | A background guard polices every other thread for the whole replay session and reports what it blocked. Thread starts are counted (`threads_started`), and threads still alive at the end are reported. | `test_writes_from_threads_started_by_the_library_are_recorded_and_blocked` |
| S7 | medium (security) | The isolation protocol used a fixed line prefix on the child's stdout. A replayed library that printed that prefix could forge results (`MATCH`) for later calls. | A per-worker random marker (128 bits), passed in the job and never printed by SAMANTA elsewhere. Events are validated: order, call index, structure. Anything else is an `IsolationError`, not a result. | `test_library_output_cannot_forge_isolation_protocol_events` |
| S8 | low (security) | Long strings were truncated before scrubbing, but `sha256` of the *full* string was stored. For a secret beyond the cut, the hash lets an attacker confirm a guess. | The hash is stored only when the full string was scanned (up to 200 000 characters) and scrubbing changed nothing. Otherwise `sha256_omitted` says why. | `test_long_strings_scan_only_what_is_kept_and_never_fingerprint_secrets` |
| S9 | low | `ctypes` use was invisible, so a call that loads or calls C code looked side-effect free. | The new informational category `native` (`ctypes.dlopen`, `dlsym`, `call_function`, ...) is recorded and reported, never blocked, so tapes show where effects may be invisible. | `test_ctypes_use_is_recorded_as_native_and_does_not_block_replay` |
| S10 | low | Warning attribution depends on a CPython detail (frames whose file name contains `importlib` and `_bootstrap` are skipped by `stacklevel`). On an interpreter without it, warnings would silently point at SAMANTA. | A self-check runs when recording starts. Its result is stored in the tape (`metadata.warning_attribution`) and reported by `samanta report` when it fails. | `test_warning_attribution_self_check_passes_and_is_recorded` |
| A2 | medium | On Python 3.11, `threads_started` missed threads that a call started *and joined* before returning: 3.11 raises no thread-start audit event, and the fallback (comparing `threading.enumerate()` before and after) only sees threads still alive. Found by running the suite on Windows with 3.11.18. | On 3.11 only, `threading._start_new_thread` is wrapped to raise the same `_thread.start_new_thread` audit event that 3.12+ raises natively. Threads started through `_thread` directly stay uncounted on 3.11 (documented). | `test_writes_from_threads_started_by_the_library_are_recorded_and_blocked` (failed on 3.11 before the fix) |
| B1 | medium | `pytest --samanta-record` ignored the `capture_effects` and `max_calls` settings. | Passed through to the `Recorder`. | `test_flag_honours_capture_effects_and_max_calls_settings` (tests/test_pytest_plugin.py) |
| B2 | medium | New code, found before release: FLOOR reported an API in a *module* that an old release did not have yet as `unknown` instead of `missing`, so a too-low floor could pass as `PARTIALLY_ANALYZABLE`. Found by running FLOOR against real PyPI (`packaging.requirements` was absent in 16.0). | The "class not found under this name" leniency now applies only to class members. | `test_api_in_a_module_that_did_not_exist_yet_is_missing_not_unknown` (tests/test_floor.py) |

## New attack surface in this release, and how it is handled

FLOOR downloads and reads third-party archives. Each of the following is
covered by tests in `tests/test_floor.py`:

* **Transport:** HTTPS only, including redirects. Every file must match the
  index's SHA-256 digest, and files without a digest are refused
  (`test_index_requires_https`, `test_download_digest_must_match`,
  `test_files_without_digest_are_refused`).
* **Archives:** read in memory and never extracted. Paths with `..`, absolute
  paths and drive letters are dropped, and sdist links and devices are
  ignored. Member, per-file and total size caps apply, and zip members with
  an extreme compression ratio are refused (`test_wheel_members_with_unsafe_paths_are_ignored`,
  `test_zip_bombs_are_refused`, `test_sdist_with_src_layout_and_links`).
* **No code execution:** `setup.py` and build backends are never run, and
  sources are only given to `ast.parse`. The sdist test includes a
  `setup.py` that would exit if it ran.
* **Index responses:** a malformed listing is parsed defensively, and entries
  of the wrong type or with invalid versions are skipped
  (`test_listing_parser_ignores_malformed_entries`).
* **Cache:** only SAMANTA's own JSON (zlib-compressed) is stored, never
  pickle. Rows that do not load are treated as misses and reported
  (`test_corrupt_cache_entries_are_ignored`).
* **SURFACE** parses project files with `ast` only, with a 2 MB per-file cap.
  Unparsable files are listed, not fatal.

## Reviewed and not changed

* **SQLite and concurrency.** The cache uses one connection per process, a
  30 s busy timeout, and a transaction per write. Two concurrent `samanta
  floor` runs may both download the same release. The last writer wins with
  an identical snapshot, which is harmless.
* **Temporary files.** Isolated replay passes the job over a pipe. SURFACE
  and FLOOR write nothing except the cache and the requested `--output`.
* **Dependency metadata.** `importlib.metadata` reads metadata files and
  never imports or runs packages.

## Residual risks (not fixable in a pure-Python tool)

These are documented in [replay-safety.md](replay-safety.md) and
[limitations.md](limitations.md):

* Native code doing its own I/O (C database drivers, libcurl, gRPC) is
  invisible to audit hooks. `native` only flags `ctypes` use, not C
  extensions.
* Writes on handles opened before the call (`os.write`, `socket.send`) raise
  no audit event.
* Audit hooks are not a security boundary: code already running in the
  process can bypass them, and isolation runs as the same user with the same
  access. Only replay tapes you trust.
* Redaction is heuristic. A secret with no recognisable name or format can
  get through.
* The regex safety check is conservative and structural. It can reject safe
  patterns, and it does not prove arbitrary patterns linear. It targets the
  known catastrophic shapes.
