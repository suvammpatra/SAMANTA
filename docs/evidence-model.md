# The evidence model

> Status: new in the 2.0 development line. Used by BREAK today. The other
> 2.0 engines will use it as they are built (see
> [design/samanta-2.0-blueprint.md](design/samanta-2.0-blueprint.md)).

SAMANTA's intelligence engines report **findings**. A finding is one
statement about the project, with the evidence it rests on, how certain it
is, and what the analysis could not see. Engines exchange findings, so a
later engine (risk scoring, version advice) can combine them without
depending on the engine that produced them. The model is defined in
`samanta/evidence.py` and uses only the standard library.

## Finding

| field | meaning |
| --- | --- |
| `id` | 16 hex characters: a hash of engine, code, distribution, subject and locations. The same finding has the same id in every run, so reports can be diffed and suppressed by id. |
| `engine` | the engine that produced it, e.g. `break` |
| `code` | stable kebab-case code, e.g. `api-removed`; listed in each engine's documentation |
| `certainty` | `confirmed`, `possible`, `unknown` or `estimate` (below) |
| `severity` | `high`, `medium`, `low` or `info`, fixed per code |
| `distribution` | canonical distribution name |
| `subject` | the API dotted name, advisory id or distribution the finding is about |
| `message` | one human-readable sentence |
| `locations` | `[{file, line, column?}]`, project-relative with `/` separators |
| `evidence` | at least one item (below). A finding without evidence cannot be created. |
| `limitations` | what this finding could not take into account |

## Certainty

| value | meaning |
| --- | --- |
| `confirmed` | both sides were analysed and the project's resolved usage is affected |
| `possible` | the change is real, but whether it matters depends on values or code that static analysis cannot see |
| `unknown` | the evidence cannot decide: compiled module, unreadable release, unresolved name |
| `estimate` | a labelled prediction; never counted with confirmed findings |

`unknown` findings are always reported. They are never dropped or counted
as "no problem".

## Evidence

| field | meaning |
| --- | --- |
| `kind` | `release-snapshot`, `installed-index`, `static-usage`, `tape`, `replay`, `advisory`, `graph` or `heuristic` |
| `source` | where it came from, e.g. `netkit 2.0 (netkit-2.0-py3-none-any.whl)` |
| `detail` | one sentence, e.g. `after: netkit.fetch is a function (url, timeout=10)` |
| `data` | optional machine-readable specifics |

## Ordering

Findings are sorted by severity, then certainty, distribution, subject,
code and first location. The order is deterministic.
