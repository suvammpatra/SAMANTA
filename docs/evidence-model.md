# The evidence model

> Status: new in the 2.0 development line (not in 1.0.0). Every 2.0 engine
> reports in this model: BREAK, the dependency graph, COVERAGE, SECURITY,
> CHANGE-MAP, REGRESSION, ECOSYSTEM, PREDICT, RISK, ADVISOR and AUTO-FIX,
> plus the agent's FLOOR adapter.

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
| `data` | optional engine-specific facts, e.g. a vulnerability's `exposure` and `remediation`, a risk finding's `band` and `score`, a regression's `explanation`. Not part of the `id`. |

## Certainty

| value | meaning |
| --- | --- |
| `confirmed` | both sides were analysed and the project's resolved usage is affected |
| `possible` | the change is real, but whether it matters depends on values or code that static analysis cannot see |
| `unknown` | the evidence cannot decide: compiled module, unreadable release, unresolved name |
| `estimate` | a labelled prediction (PREDICT); never counted with confirmed findings, and never scored by RISK |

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
