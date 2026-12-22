# COVERAGE

> New in the 2.0 development line (not in 1.0.0).

`samanta coverage` combines two kinds of evidence about which dependency APIs
the project uses:
- **static:** SURFACE reads the source;
- **dynamic:** RECORD's tapes record calls at run time.

It sorts each API into one of four classes and reports which APIs with
breaking changes no recording exercised.

**This is dependency API coverage, not test coverage.** It does not measure
which lines of the project ran, and "not observed" never means "unused" or
"dead code".

```
samanta coverage [paths ...] [--tape NAME]... [--no-tapes] [--break-report FILE]...
                 [--dependency DIST] [--class CLASS] [--no-graph] [--exclude GLOB]
                 [--fail-on-unobserved-breaks] [--output FILE] [--format {text,json}]
```

```python
import samanta
report = samanta.analyze_coverage("path/to/project", tapes=[samanta.load_tape("run.json")],
                                  graph=samanta.build_graph("path/to/project"),
                                  breaks=[samanta.analyze_break("path/to/project", "requests")])
report.dependencies["requests"].metrics()
```

## The four classes

| class | evidence |
| --- | --- |
| `STATIC_AND_DYNAMIC` | named in the source by SURFACE **and** observed in at least one given tape |
| `STATIC_ONLY` | named in the source, not observed in the given tapes |
| `DYNAMIC_ONLY` | observed at run time, not named by static analysis (dynamic access, an untyped receiver, code outside the analysed paths) |
| `UNRESOLVED` | a *reference site* to the dependency that static analysis could not name (`getattr(mod, name)` with a computed name, a method called on an untyped value) |

The first three classify **APIs**, which are dotted names such as
`requests.Session.get`. `UNRESOLVED` classifies **reference sites**,
`file:line` locations whose API is unknown. Unresolved references are
therefore counted separately and are never part of the API denominator.

## What the percentages measure

Per dependency, let **S** be the set of APIs named statically and **D** the
set of APIs observed in the tapes. Both are sets of dotted API names: an API
called 1,000 times counts once.

| metric | definition | meaning |
| --- | --- | --- |
| `identified_apis` | \|S ∪ D\| | every API known to be used, by either kind of evidence |
| `static_apis`, `dynamic_apis`, `both` | \|S\|, \|D\|, \|S ∩ D\| | |
| `static_only`, `dynamic_only` | \|S − D\|, \|D − S\| | |
| `observed_share_of_static` | \|S ∩ D\| / \|S\| | how much of the statically known usage the recordings exercised |
| `static_share_of_observed` | \|S ∩ D\| / \|D\| | how much of the run-time usage static analysis also found |
| `resolution_rate` | named references / (named + unresolved references) | how much of the source's dependency use SURFACE could name; references are sites, not APIs |
| `affected_apis`, `affected_observed`, `affected_unobserved` | APIs with breaking findings (from BREAK), split by whether a tape observed them | |

- A ratio whose denominator is 0 is `null` (text: `n/a`), never 0% or 100%.
  Without tapes, `static_share_of_observed` is `null` and every API is
  `STATIC_ONLY`.
- Totals over all dependencies use the same definitions over the sum of the
  per-dependency sets.
- `observed_calls` on an API is the number of recorded calls. It is a count,
  not part of any ratio.

What the percentages do **not** measure:
- lines, branches or tests of the project;
- whether an unobserved API is used at all (it may run in paths the
  recordings did not take);
- the completeness of the static analysis beyond `resolution_rate`, since
  code SAMANTA did not analyse (other paths, generated code) is invisible
  to it;
- calls RECORD cannot see: operators, property access, methods of compiled
  classes, and references taken before recording started.

## Evidence from tapes

- By default every tape in `tape_dir` is used. `--tape NAME` selects tapes
  and `--no-tapes` disables them.
- An unreadable tape is skipped and named in `notes`. It is never an error,
  and its calls are never guessed.
- **A tape given twice is counted once.** The same tape file, or the same
  in-memory tape, is merged once, with a note. Two different recordings of
  the same calls are two observations.
- **Incomplete tapes are reported.** A tape that stopped recording at its
  `max_calls` limit (`dropped_calls > 0` in its metadata) gives a note: its
  counts are lower bounds, and an API it did not record may still have
  run. Calls still running when recording stopped (`"status": "incomplete"`)
  count as observed, because they ran.
- Recorded targets (`module:qualname`) are matched to static APIs by their
  defining module. An observed name the installed release does not define
  is kept with status `unknown` ("created dynamically?").

## Links to BREAK and the graph

- `--break-report FILE` (JSON from `samanta break -o FILE`, repeatable), or
  `breaks=` in Python, marks every API with breaking findings. Info-severity
  findings, such as `api-added`, are not attached. A finding whose API is not
  in the coverage map is named in `notes`, not dropped.
- With tapes, each affected API that no tape observed is a finding:
  `affected-api-unobserved` (confirmed, medium; "no recording exercises
  it"). Its next step is to record a run that does.
  `--fail-on-unobserved-breaks` exits 1 when one exists.
- **Without tapes** there is no per-API finding. "Not observed" would be true
  of every API, so one note says how many affected APIs could not be
  checked.
- The graph adds `relation` to each dependency: `direct`, `transitive` or
  `undeclared` (imported but not reachable from the declarations).
  `--no-graph` skips it (`relation: null`).

## Output

Text output gives each dependency's metrics and its APIs by class, with
locations. `--class` filters the classes and `--dependency` filters the
distributions.

JSON is one document of kind `coverage` (schema:
`samanta agent schema coverage`) with `tapes`, `breaks`, `totals`,
`dependencies` (each with `metrics`, `apis` and `unresolved`), `findings`,
`limitations` and `notes`. Notes also carry SURFACE's notes, such as dynamic
imports and unreadable dependency files, because they limit coverage too.

## Limitations

- Static naming follows SURFACE's rules ([surface.md](surface.md)). Values
  whose type is not known statically are `UNRESOLVED`, never guessed.
- Observation is only as complete as the recorded runs. Coverage reports
  what the evidence shows and does not extrapolate.
- Tapes recorded with a different installed version of a dependency are
  matched by name. The tape's own metadata says which versions it saw.
