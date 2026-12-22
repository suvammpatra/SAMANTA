# Tape format (version 1)

A tape is one JSON document, written atomically (temporary file + rename)
as ASCII with `\uXXXX` escapes, so strings containing lone surrogates (from
undecodable file names) survive. Strict JSON: no `NaN`/`Infinity` literals.
`samanta` refuses to load files whose `format` is not `"samanta-tape"` or
whose `format_version` it does not support, and validates the structure
(field types of every call, limits, regular expressions) before use; a
malformed tape is rejected with the reason.

**Stability (from 1.0.0).** Format version 1 is stable. Every 1.x release
loads every version-1 tape, including those written by 0.1 and 0.2 (a tape
recorded by 0.1.0.dev0 is part of the test suite). New fields may be added,
always optional. An incompatible change would get a new `format_version` and
a new major release of SAMANTA. The hardening phase added `effects`,
`receiver_after`, `produced_by` and new value fields. Release 0.2 added
`stream`, `async`, `threads_started`, `produced_path`,
`warning_attribution`, the `native` effect category and `sha256_omitted`.
All of these are optional fields, so tapes written before them still load,
and readers that ignore unknown fields can read newer tapes.

**Validation on load.** The format name and version are checked first.
Then:

* JSON nesting deeper than 256 levels is refused;
* package names must be valid import names that are neither standard
  library nor `samanta`;
* `limits` must be within the ceilings listed in
  [configuration.md](configuration.md);
* `redact_patterns` must pass the regular-expression safety check;
* every call's fields must have the right types.

A tape that fails is rejected with the reason (`TapeFormatError`, exit code 2).

```json
{
  "format": "samanta-tape",
  "format_version": 1,
  "metadata": { ... },
  "instrumentation": { ... },
  "errors": [ ... ],
  "calls": [ ... ]
}
```

## metadata

| key | meaning |
| --- | --- |
| `created_at`, `finished_at` | ISO 8601 UTC timestamps |
| `command` | argv given to `samanta record` (or pytest args), or `null` |
| `project_roots` | absolute directories treated as first-party |
| `packages` | `{import_name: {"distributions": [{"distribution": ..., "version": ...}], "note"?: ...}}` |
| `environment` | `samanta_version`, `python_version`, `python_implementation`, `python_executable`, `platform` |
| `limits` | serializer limits used (`max_depth`, `max_items`, `max_string`, `max_repr`, `redact_keys`, `redact_values`, `redact_patterns`, `call_repr`). Replay encodes with the same limits. |
| `capture_warnings` | whether warnings were captured |
| `capture_effects` | whether side effects were captured |
| `max_calls`, `dropped_calls` | the call limit, and how many calls were not recorded because of it |
| `warning_attribution` | `"ok"`, or the reason the warning-attribution self-check failed on this interpreter (warnings may then point at SAMANTA's frames). When warnings are not captured the check is skipped and the value is `"ok"`. Absent in tapes older than 0.2. |

## instrumentation

| key | meaning |
| --- | --- |
| `modules` | modules that were instrumented |
| `wrapped_count` | number of distinct callables wrapped |
| `skipped` | `[{"target", "reason"}]`: things that could not be instrumented |

## errors

Problems inside SAMANTA during recording. They never interrupt the recorded
program. `phase` is one of `encode-arguments`, `encode-outcome`,
`display-warning`, `uninstall`. A non-empty list means some interactions may
be missing. `samanta report` and `samanta record` print them.

## calls

Ordered by `id` (assigned when the call starts).

| key | meaning |
| --- | --- |
| `id` | 1-based sequence number |
| `parent_id` | id of the recorded call this one happened inside (callbacks), else `null` |
| `target` | `"module:Qualname"` where the callable is defined, e.g. `"packaging.version:Version.__init__"` |
| `kind` | `function`, `method`, `constructor`, `staticmethod`, `classmethod` |
| `context` | pytest node id when recorded under pytest, else `null` |
| `thread` | thread name |
| `caller` | `{"file", "line", "function"}`. `file` is relative to the first project root when inside it. |
| `receiver` | encoded `self` (methods), the class reference (classmethods), `{"$type": "instance-under-construction", "class": ...}` (constructors), else `null` |
| `receiver_after` | methods only: encoded `self` after the call returned or raised |
| `args`, `kwargs` | encoded arguments, captured before the call |
| `positional_redaction` | present and `false` when some positional arguments have no parameter name (no introspectable signature, or `*args`), so they could not be redacted by name |
| `replay` | `{"replayable": bool, "reason": str or null}` |
| `outcome` | `{"status": "returned", "value": ...}`, `{"status": "raised", "exception": ...}`, `{"status": "incomplete"}` (still running when recording stopped), or `{"status": "unrecorded", "reason": ...}` |
| `warnings` | `[{"category", "message", "filename", "lineno"}]`, or `null` when not captured |
| `effects` | side effects observed during the call: `{category: {"count": n, "examples": [up to 3 short descriptions]}}` with categories `file-read`, `file-write`, `network`, `subprocess`, `database`, `environment`, `native` (ctypes use; informational); `{}` when none; `null` when not captured (async calls, async generators, `capture_effects = false`). For a generator, effects while iterating are added to the call's. |
| `async` | `true` for calls of `async def` functions (the awaited result is the outcome); absent otherwise |
| `threads_started` | number of threads the call started (their effects are not attributed); absent when 0 |
| `stream` | for calls that returned a generator or async generator: `{"kind": "generator" or "async-generator", "count": n, "items": [encoded items, up to max_items], "items_truncated"?: true, "end": ..., "interactions"?: ["send", "throw", ...]}`. `end` is `{"status": "returned", "value"}`, `{"status": "raised", "exception"}`, `{"status": "closed"}` (the caller stopped early), `{"status": "open"}` (still running when recording stopped) or `{"status": "unrecorded", "reason"}`. Replay consumes the same number of items and compares items and end. Streams with `interactions` are not replayed. |
| `duration_ms` | wall-clock duration |

For constructors, `outcome.value` is the instance after `__init__` returned.

## Value encoding

JSON `null`, booleans, integers, strings (up to `max_string`), finite floats,
and lists are stored as themselves. A dict whose keys are all strings not
starting with `$` is stored as a JSON object. Everything else is an object
with a `"$type"` tag:

| `$type` | fields | reconstructable |
| --- | --- | --- |
| `int` | `hex`: integers too large for decimal conversion (over ~12 000 bits) | yes |
| `float` | `value`: `"nan"`, `"inf"`, `"-inf"` | yes |
| `str` | `redacted: true` and `value` (secrets masked), and/or `truncated`, `length`, `prefix` (scrubbed), `sha256`. The hash of the full value is stored only when the whole string (up to 200 000 characters) was scanned and contains nothing secret-looking. Otherwise there is no hash, and `redacted: true` or `sha256_omitted` gives the reason. | no |
| `bytes`, `bytearray` | `base64`, or `truncated`, `length`, `sha256` | yes unless truncated |
| `complex` | `real`, `imag` | yes |
| `tuple`, `list`, `set`, `frozenset` | `items`; optional `class` (subclass, e.g. namedtuple), `fields`, `truncated`, `length`; sets larger than `max_items` have `items: []` and `items_omitted: true` (sorting them would be costly and arbitrary) | yes unless subclass or truncated |
| `dict` | `items`: `[[key, value], ...]`; optional `class`, `truncated`, `length` | yes unless subclass (except `OrderedDict`) or truncated |
| `decimal`, `date`, `uuid` | `value` (string form) | yes |
| `datetime`, `time` | `value` (ISO form); `fold` when 1; `tzinfo` (class name) when the time zone is not a fixed `datetime.timezone` | yes, unless `tzinfo` is present (the zone rules are not stored) |
| `timedelta` | `days`, `seconds`, `microseconds` | yes |
| `path` | `class`, `value` | yes for pure paths and this OS's concrete path |
| `enum` | `class`, `name`, `value` | yes if the enum's module is already imported and `class` is an `Enum`; composite flags are rebuilt from `value` |
| `ref` | `kind` (`class`/`function`), `name` (`module:qualname`) | yes if module imported and name addressable |
| `module` | `name` | yes if imported |
| `exception` | `class`, `message`, `args` | no |
| `object` | `class`, `repr` or `repr_error` (absent when `call_repr = false`), optional `state`, `state_error`, `state_truncated`, `encode_error` (encoding the value failed), `produced_by` (id of the recorded call that returned, constructed or yielded this object) and `produced_path` (where in that call's result it was found: a list of steps `["index", i]`, `["key", k]`, `["attr", name]`, `["item", i]` for the i-th yielded item; absent when it is the result itself) | only through `produced_by`/`produced_path` at replay (see architecture.md, *Object lineage*) |
| `redacted` | (none) | no |
| `cycle` | `class` | no |
| `truncated` | `reason` (`max_depth`), `class` | no |
