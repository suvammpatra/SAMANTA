# Configuration

SAMANTA reads `[samanta]` from `samanta.toml`, or `[tool.samanta]` from
`pyproject.toml` when there is no `samanta.toml`. Unknown keys and wrong
types are errors (exit code 2), so typos never pass silently. Relative paths
are resolved against the directory containing the configuration file.

```toml
[samanta]
packages = ["requests", "yaml"]   # import names (not distribution names) to record
project_roots = ["."]             # first-party code lives here
tape_dir = ".samanta/tapes"
capture_warnings = true
capture_effects = true            # observe file/network/subprocess/database/environment effects
max_calls = 100000                # stop recording new calls after this many
max_depth = 6                     # nesting depth before values are truncated
max_items = 100                   # items per container / attributes per object
max_string = 10000                # characters per string, bytes per bytes value
max_repr = 500                    # characters kept from repr() of summarised objects
redact_keys = ["password", "passwd", "secret", "token", "api_key", "apikey",
               "authorization", "auth", "cookie", "credential", "private_key"]
redact_values = true              # mask secrets recognised by their value
redact_patterns = []              # extra regular expressions to mask
call_repr = true                  # store repr() of summarised objects
```

| key | default | notes |
| --- | --- | --- |
| `packages` | `[]` | Top-level or dotted import names. Standard-library modules and `samanta` itself are rejected. `samanta init` fills this from installed declared dependencies. |
| `project_roots` | `["."]` | Calls are recorded only when the immediate caller's file is under one of these and outside site-packages / the stdlib. Add `src`, `tests` etc. if your layout needs it. |
| `tape_dir` | `.samanta/tapes` | |
| `capture_warnings` | `true` | `false` disables warning capture entirely; every call then has `"warnings": null`. |
| `capture_effects` | `true` | Observe each call's side effects through audit hooks (see [replay-safety.md](replay-safety.md)). With `false`, every call has `"effects": null`; replay then cannot skip side-effecting calls in advance and relies on the runtime guard alone, reporting such calls as `BLOCKED`. |
| `max_calls` | `100000` | Calls beyond this number are not recorded (memory bound); the tape's `metadata.dropped_calls` counts them and `samanta record` warns. |
| `max_*` | see above | Values beyond the limits are stored as truncated summaries, which are never replayable. |
| `redact_keys` | see above | Words matched case-insensitively against names normalised to snake_case (`X-Api-Key` → `x_api_key`, `accessToken` → `access_token`), as whole words, singular or plural: `token` matches `auth_token` and `tokens` but not `tokenizer`. Names of quantities (`max_tokens`, `token_count`, `min_password_length`) are exempt. Matching keyword arguments, positional parameters (by name, when the signature is introspectable), dict keys and object attributes are stored as `{"$type": "redacted"}`. Calls with redacted arguments are not replayable. `[]` disables name-based redaction. |
| `redact_values` | `true` | Mask secrets recognisable by value in every recorded string: `scheme://user:password@`, `Bearer`/`Basic` credentials, `key=value` / `key: value` pairs whose key matches `redact_keys`, PEM private keys, AWS access key ids, GitHub/Slack tokens, Google API keys, JWTs, `sk-` keys. Masked strings are stored as `{"$type": "str", "redacted": true, "value": "...[REDACTED]..."}` and are not replayable. |
| `redact_patterns` | `[]` | Extra regular expressions (Python syntax); each match is replaced by `[REDACTED]`. Invalid expressions are configuration errors. |
| `call_repr` | `true` | `false` stores summarised objects without `repr()`, for libraries whose `__repr__` is slow, has side effects, or prints secrets. |
