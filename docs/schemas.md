# JSON schemas

> New in the 2.0 development line (not in 1.0.0).

SAMANTA ships JSON Schemas (draft 2020-12) for the documents that agents and
tools consume. They are defined in `samanta/schemas.py` and printed by the
CLI:

```console
$ samanta agent schema                  # {"kind":"schema-list","kinds":[...]}
$ samanta agent schema agent-findings   # one schema
```

| kind | document |
| --- | --- |
| `agent-state` | `.samanta/agent/state.json`, everything `samanta agent inspect` found (also `samanta agent export`) |
| `agent-summary` | `samanta agent summary` (and `inspect` without `--quiet`) |
| `agent-findings` | `samanta agent findings`, a page of findings |
| `agent-finding` | `samanta agent show`, one finding with its evidence |
| `agent-dependency` | `samanta agent dependency` |
| `agent-graph` | `samanta agent graph` |
| `agent-coverage` | `samanta agent coverage` |
| `graph` | `samanta graph --format json` |
| `coverage` | `samanta coverage --format json` |
| `error` | every structured error of `samanta agent` (exit code 2) |

Every document has a `kind` field, and the schema for a document is the one
with that `kind`. The shared definitions (`finding`, `brief`, `evidence`,
`evidence_table`, `edge`, `node`, `metrics`, `coverage_api` and
`engine_error`) are in each schema's `$defs`.

The `break`, `surface`, `floor`, `replay`, `comparison` and `recording`
reports have no JSON Schema yet. Their fields are documented in
[break.md](break.md), [surface.md](surface.md), [floor.md](floor.md) and
[cli.md](cli.md).

## Compatibility

- Within one `schema_version`, fields are only ever **added**. Consumers
  should ignore properties they do not know. In particular, the CLI adds
  `stale` and `stale_reasons` to query answers.
- Removing or renaming a field, or changing its type, increments
  `schema_version`. The agent state is at version 1, and `load_state`
  refuses another version with `invalid-state` instead of misreading it.
- Finding ids, evidence ids and finding codes are part of the contract. Ids
  are content hashes, so they do not change between runs for the same
  finding.

## Validating from Python

```python
from samanta.schemas import schema, validate
problems = validate(document, schema(document["kind"]))   # [] when valid, else "path: problem" strings
```

`validate` uses only the standard library. It implements the subset of JSON
Schema these schemas use: `type`, `enum`, `const`, `required`, `properties`,
`additionalProperties`, `items`, `anyOf`, `minimum`, `pattern` and local
`$ref`. Any full draft 2020-12 validator (for example the `jsonschema`
package) accepts the same schemas. The test suite validates every agent
output, and the graph and coverage documents, against their schemas.
