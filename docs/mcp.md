# MCP: how can an MCP client query SAMANTA's findings?

> Status: new in the 2.0 development line (not in 1.0.0). Command, tool
> names, arguments and results may still change before 2.0.0 is released.

`samanta mcp` is an optional [Model Context Protocol](https://modelcontextprotocol.io)
server. It offers the `samanta agent` queries ([agent.md](agent.md)) as MCP
tools. It uses only the standard library: JSON-RPC 2.0, one message per line,
on stdin and stdout. Nothing extra needs to be installed.

The server answers from the saved agent state, `.samanta/agent/state.json`.
Run `samanta agent inspect` first; without a state, every tool returns the
`no-state` error. The state is read again on every tool call, so a new
`inspect` takes effect without restarting the server.

```console
$ cd /work/proj
$ samanta agent inspect --break smokekit@1.0..2.0 --find-links ../wheels --cache-dir ../cache --offline \
      --no-tapes --security --import-advisories ../osv.json --changes --fixes --quiet
{"kind":"agent-inspect","state":"/work/proj/.samanta/agent/state.json","findings":9,"errors":0}
$ cat requests.jsonl
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"demo","version":"0"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"samanta_risk","arguments":{"dependency":"smokekit"}}}
$ samanta mcp < requests.jsonl
{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-06-18","capabilities":{"tools":{"listChanged":false}},"serverInfo":{"name":"samanta","version":"2.0.0rc1"},"instructions":"Read-only dependency intelligence for this project. Call samanta_summary first; drill down with samanta_findings / samanta_show. Findings carry certainty: confirmed, possible, unknown, estimate."}}
{"jsonrpc":"2.0","id":2,"result":{"tools":[{"name":"samanta_summary","description":"Counts, the top findings, engine results and errors of the saved analysis, and whether it is stale. Start here (a few KB at most: counts and the top five findings).","inputSchema":{"type":"object","properties":{},"additionalProperties":false},"annotations":{"readOnlyHint":true,"openWorldHint":false}}, …]}}
{"jsonrpc":"2.0","id":3,"result":{"content":[{"type":"text","text":"{\"kind\":\"agent-risk\",\"model\":\"risk-1\", …}"}],"structuredContent":{"kind":"agent-risk","model":"risk-1","policy":{"name":"default","thresholds":{"medium":20,"high":50}},"dependency":{"distribution":"smokekit","band":"MEDIUM","score":30,"confirmed_score":30,"certainty":"confirmed","completeness":0.33, …}, …,"stale":false},"isError":false}}
```

The notification got no answer. Each response is one line; they are
shortened here at `…`.

## Usage

```
samanta mcp [--project DIR] [--allow-inspect] [--max-bytes N]
```

| flag | meaning |
| --- | --- |
| `--project DIR` | the project whose state is served. Default: the project found from the current directory, as for every command (the nearest directory with a SAMANTA configuration file, else with a `pyproject.toml`, else the current directory). Exit 2 if it is not a directory |
| `--allow-inspect` | also offer `samanta_inspect`, which runs the engines and rewrites the state |
| `--max-bytes N` | the largest tool answer, 1024 to 16777216 (default 65536). Exit 2 outside that range |

The server runs until stdin is closed, then exits with code 0.

### Client configuration

An MCP client that starts stdio servers needs a command and its arguments.
The usual JSON form:

```json
{
  "mcpServers": {
    "samanta": {
      "command": "samanta",
      "args": ["mcp", "--project", "/path/to/project"]
    }
  }
}
```

Use the absolute path of the `samanta` executable when the client does not
run in the environment where SAMANTA is installed. Add `"--allow-inspect"`
to `args` only if the client should be able to re-run the analysis. The
exchange above was tested with plain JSON-RPC lines on stdin. No particular
MCP client product has been tested.

## Protocol

* **Transport:** newline-delimited JSON-RPC 2.0 over stdin and stdout, in
  UTF-8. Responses are compact, ASCII-only JSON, one per line. Internal
  errors are logged to stderr.
* **Protocol versions:** `2025-06-18`, `2025-03-26` and `2024-11-05`.
  `initialize` returns the client's `protocolVersion` if it is one of these,
  otherwise `2025-06-18`.
* **Capabilities:** `tools` only, with `listChanged: false`.
* **Methods:** `initialize`, `ping`, `tools/list` and `tools/call`.
* **Notifications** (valid JSON-RPC 2.0 messages without `id`) are never
  answered, whatever their method. A message with `"id": null` is a request
  and is answered.
* **Requests** are handled one at a time, in order.

Protocol errors are JSON-RPC errors:

| code | when |
| --- | --- |
| `-32700` | the line is not valid JSON, or nests arrays and objects more than 64 levels deep (`id` is `null`) |
| `-32600` | not a JSON-RPC 2.0 request (no `"jsonrpc": "2.0"` or no string `method`), a batch (a JSON array), or a line longer than 1048576 characters |
| `-32601` | unknown method, e.g. `resources/list` |
| `-32602` | `params` or `arguments` present and not an object (`[]` included; `null` or missing counts as `{}`), or an unknown tool name (including `samanta_inspect` without `--allow-inspect`) |
| `-32603` | an unexpected exception in one request. It is logged to stderr, and the session continues |

Lines are read at most 1 MiB + 1 characters at a time. A line longer than
1048576 characters is answered with `-32600` (`message longer than 1048576
characters`, `id` `null`). The rest of that line is read and discarded
without being kept in memory, and the session continues. A malformed or
deeply nested message is answered with an error and does not end the
session either. The nesting limit (64 levels) is checked by SAMANTA, not
left to the JSON decoder, whose own limit depends on the Python version,
platform and stack size.

## Tools

| tool | arguments | returns |
| --- | --- | --- |
| `samanta_summary` | none | counts, the top findings, engine results and errors, staleness (`agent summary`) |
| `samanta_findings` | `dependency`, `file`, `engine`, `code`, `certainty`, `min_severity`, `limit` (1–500), `cursor`, `evidence` | a page of brief findings with `next_cursor` (`agent findings`) |
| `samanta_show` | `id` (required; 4+ character prefix), `evidence` (default true) | one full finding with its evidence |
| `samanta_dependency` | `name` (required) | how it is required, coverage, BREAK and FLOOR results, findings |
| `samanta_graph` | `name` (required), `depth` (0–10, default 1) | the graph neighbourhood |
| `samanta_coverage` | `dependency`, `classification`, `file` | used APIs and whether they were observed at run time |
| `samanta_risk` | `dependency`, `evidence` (default false) | the project's band, or one dependency's score, factors and findings |
| `samanta_advice` | `dependency` | ADVISOR's recommendations, or one entry with alternatives and rejections |
| `samanta_security` | `dependency`, `exposure` | vulnerabilities with exposure, fixed versions and data freshness |
| `samanta_fixes` | none | the saved AUTO-FIX plan and how a person reviews and applies it |
| `samanta_changes` | `dependency` (required), `file`, `limit`, `cursor` | CHANGE-MAP for one upgrade, paginated |
| `samanta_regression` | `dependency` | behaviour regressions between the two compared tapes |
| `samanta_ecosystem` | `dependency` | concentration, shared dependencies, release activity, target constraints |
| `samanta_predict` | `dependency` (required) | the labelled estimates for one upgrade |
| `samanta_file` | `path` (required; project-relative, `/` separators) | the findings, used APIs and unresolved references of one file |
| `samanta_inspect` | `breaks` (strings `DIST`, `DIST@TO`, `DIST@FROM..TO`), `security`, `advise`, `offline` | only with `--allow-inspect`: runs the analysis, saves the state, returns the summary and the state path |

The enumerations (`engine`, `certainty`, `min_severity`, `classification`,
`exposure`) are listed in each tool's `inputSchema`. Every query tool
except `samanta_summary` adds `stale` (and `stale_reasons` when the
project changed since `inspect`), as the CLI does.

A tool call result has the answer twice: as compact JSON text in
`content[0].text` and as an object in `structuredContent`. `isError` is
`true` for a tool error. A tool error is a document
`{"kind": "error", "error": {"code", "message", "hint"}}`:
* `invalid-argument`: an argument fails the tool's schema. The causes are a
  missing required key, an unknown key, a wrong type, a value outside the
  enumeration, or an integer out of range;
* `response-too-large`: the answer is over `--max-bytes`. The message gives
  its size. For tools that take `limit`, `dependency` or `file`, the hint
  says to filter or to lower `limit` and page with `cursor`. For the others
  it says `this tool takes no filter: restart the server with a larger
  --max-bytes`. Answers are never truncated;
* the query errors of [agent.md](agent.md), for example `no-state`,
  `not-run` (the engine was not run by `inspect`; the hint names the flag),
  `unknown-finding`, `unknown-dependency` and `unknown-file`.

## Read-only by default

The query tools only read the state. In `tools/list` they are annotated
`readOnlyHint: true` and `openWorldHint: false`. No tool:
* modifies project files;
* installs anything;
* applies a fix. `samanta_fixes` only describes the plan and the command
  (`samanta fix --apply ID`) a person runs after review.

`samanta_inspect` exists only with `--allow-inspect` and is annotated
`readOnlyHint: false`, `destructiveHint: false`, `openWorldHint: true`. It
writes `.samanta/agent/state.json`, and the state it replaces becomes
`previous.json`. Unless `offline` is true, it reads release data and OSV
advisories from the network. Release sources come from the project's
`[tool.samanta]` configuration (`find_links`, `index_url`, `cache_dir`);
the tool has no arguments for them. It cannot request FLOOR, CHANGE-MAP,
REGRESSION, fixes or release activity; for those, run `samanta agent
inspect` yourself.

## Limitations

* **stdio only.** No HTTP or SSE transport.
* **Tools only.** No resources, prompts, sampling, completion or logging
  capabilities, and no `notifications/tools/list_changed`.
* **No batches.** A JSON array is answered with a single `-32600` error.
* **No progress or cancellation.** Requests run one after another, so a slow
  `samanta_inspect` blocks the session until it finishes.
  `notifications/cancelled` is ignored like any notification.
* **No session checks.** Tools can be called before `initialize`; the server
  does not reject them.
* **Size accounting.** `--max-bytes` applies to the tool's JSON answer.
  The response line holds that answer twice (text and `structuredContent`),
  so a line can be about twice as large. The answers are ASCII, so bytes and
  characters are equal. The request limit is counted in characters.
* **Argument validation** covers the flat schemas used here: types,
  enumerations, integer ranges, required and unknown keys.
* **No `export` or `schema` tool.** The whole state is the large document
  the other tools exist to avoid. Use `samanta agent export` and `samanta
  agent schema` on the command line.
* **Answers are as current as the last `inspect`.** The `stale` flag
  reports when sources, dependency files or tapes have changed since then,
  when an installed version differs, or when the state was built by another
  SAMANTA version.
