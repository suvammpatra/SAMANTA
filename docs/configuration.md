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

# SURFACE and FLOOR
analysis_exclude = ["tests/*"]    # relative-path globs never analysed (added to --exclude)
index_url = "https://pypi.org"    # FLOOR: PyPI-compatible index (HTTPS only)
find_links = "wheels"             # FLOOR: read releases from this directory instead of an index
cache_dir = ".samanta/cache"      # FLOOR: API snapshot cache (default: the user cache directory)

# 2.0 development line
risk_policy = "strict"            # RISK: default, strict, security-first, or a JSON policy file
```

| key | default | notes |
| --- | --- | --- |
| `packages` | `[]` | Top-level or dotted import names. Standard-library modules and `samanta` itself are rejected. `samanta init` fills this from installed declared dependencies. |
| `project_roots` | `["."]` | Calls are recorded only when the immediate caller's file is under one of these and outside site-packages / the stdlib. Add `src`, `tests` etc. if your layout needs it. |
| `tape_dir` | `.samanta/tapes` | |
| `capture_warnings` | `true` | `false` disables warning capture entirely; every call then has `"warnings": null`. |
| `capture_effects` | `true` | Observe each call's side effects through audit hooks (see [replay-safety.md](replay-safety.md)). With `false`, every call has `"effects": null`; replay then cannot skip side-effecting calls in advance and relies on the runtime guard alone, reporting such calls as `BLOCKED`. |
| `max_calls` | `100000` | Calls beyond this number are not recorded (memory bound); the tape's `metadata.dropped_calls` counts them and `samanta record` warns. |
| `max_*` | see above | Values beyond the limits are stored as truncated summaries, which are never replayable. Upper bounds (also enforced for tapes): `max_depth` 50, `max_items` 100 000, `max_string` 10 000 000, `max_repr` 1 000 000. |
| `redact_keys` | see above | Words matched case-insensitively against names normalised to snake_case (`X-Api-Key` → `x_api_key`, `accessToken` → `access_token`), as whole words, singular or plural: `token` matches `auth_token` and `tokens` but not `tokenizer`. Names of quantities (`max_tokens`, `token_count`, `min_password_length`) are exempt. Matching keyword arguments, positional parameters (by name, when the signature is introspectable), dict keys and object attributes are stored as `{"$type": "redacted"}`. Calls with redacted arguments are not replayable. `[]` disables name-based redaction. |
| `redact_values` | `true` | Mask secrets recognisable by value in every recorded string: `scheme://user:password@`, `Bearer`/`Basic` credentials, `key=value` / `key: value` pairs whose key matches `redact_keys`, PEM private keys, AWS access key ids, GitHub/Slack tokens, Google API keys, JWTs, `sk-` keys. Masked strings are stored as `{"$type": "str", "redacted": true, "value": "...[REDACTED]..."}` and are not replayable. |
| `redact_patterns` | `[]` | Extra regular expressions (Python syntax); each match is replaced by `[REDACTED]`. Invalid expressions are configuration errors, and so are patterns that could take super-linear time: nested unbounded repeats (`(a+)+`), ambiguous alternatives inside unbounded repeats (`(a\|ab)*`) and backreferences. Patterns are limited to 500 characters and 64 entries. The same checks apply to patterns stored in tapes. |
| `call_repr` | `true` | `false` stores summarised objects without `repr()`, for libraries whose `__repr__` is slow, has side effects, or prints secrets. |
| `analysis_exclude` | `[]` | `fnmatch` patterns on paths relative to the project, skipped by `surface` and `floor` in addition to `--exclude`. Virtual environments, build output and caches are always skipped. |
| `index_url` | `https://pypi.org` | Index for `floor`, using its JSON API (`{index_url}/pypi/{name}/json`). Must be `https://`. `--index-url` overrides it. |
| `find_links` | none | Directory of wheels/sdists for `floor`, used instead of an index (offline, deterministic). `--find-links` overrides it. |
| `risk_policy` | `default` | (2.0) The RISK policy for `risk`, `advise`, `upgrade` and `agent inspect`: a built-in name or a JSON policy file, relative to the project ([risk.md](risk.md)). `--policy` / `--risk-policy` override it. |
| `cache_dir` | user cache dir | Where `floor` keeps `api-cache.sqlite3` (release lists and parsed API snapshots). `SAMANTA_CACHE_DIR` and `--cache-dir` override it. The 2.0 engines use the same directory for BREAK's snapshots and for the advisory store (`advisories.sqlite3`). Defaults: `%LOCALAPPDATA%\samanta\Cache` on Windows, `~/Library/Caches/samanta` on macOS, `$XDG_CACHE_HOME/samanta` or `~/.cache/samanta` elsewhere. |
