# REGRESSION: did a dependency's behaviour change under this project's calls?

> Status: new in the 2.0 development line (not in 1.0.0). Command, Python
> API and JSON fields may still change before 2.0.0 is released.

`samanta regression` compares recordings of the same workload made before
and after an upgrade. Every recorded call that behaves differently becomes
a finding about the dependency API that was called, with the file:line of
the calling code. It answers questions like these:

* After the upgrade, does a call the project makes return something else?
* Does it raise a different exception, or raise where it used to return?
* Does it emit new warnings, or have different side effects?
* Is each difference explained by an API change that BREAK reported, or not?

The example in `examples/version_drift` has two versions of a small local
library, `driftlib`, in `v1/` and `v2/`. `PYTHONPATH` selects which one is
"installed". The same `app.py` is recorded once against each version
(recording writes tapes to `.samanta/tapes/` in the current directory):

```console
$ cd examples/version_drift
$ PYTHONPATH=v1 samanta record --tape drift-v1 -- python app.py
$ PYTHONPATH=v2 samanta record --tape drift-v2 -- python app.py
$ PYTHONPATH=v2 samanta regression drift-v1 drift-v2
SAMANTA regression: /work/version_drift/.samanta/tapes/drift-v1.json vs /work/version_drift/.samanta/tapes/drift-v2.json  (compare)
Calls compared: 5, matched 2, 0 not compared
Behaviour changes: 3 (0 explained by API changes, 3 unexplained); 2 of them are regressions (high or medium severity)
  package changed: driftlib driftlib==1.0.0 -> driftlib==2.0.0

CONFIRMED (3)
  high    exception-changed             driftlib.parse_ratio raises differently (1 call(s)): exception.class: expected builtins.ZeroDivisionError, got builtins.ValueError; exception.message: expected division by zero, got denominator must not be zero
          at app.py:8
  medium  return-changed                driftlib.slugify returns a different value (1 call(s)): return: expected hello,-world!, got hello-world
          at app.py:5
  low     warning-changed               driftlib.chunk emits different warnings (1 call(s)): warnings: expected <absent>, got builtins.DeprecationWarning: chunk() is deprecated; use itertools.batched
          at app.py:11

$ echo $?
1
```

`slugify("Hello World")` and `parse_ratio("3/4")` behave the same in both
versions and are counted as matched. All three findings are `confirmed`
because driftlib's version differs between the two tapes.

`--replay` gives the same three findings without a second recording: the
baseline's calls are re-executed against what is installed now
(`PYTHONPATH=v2 samanta regression drift-v1 --replay`). The evidence of
each finding is then of kind `replay` instead of `tape`.

## Usage

```console
samanta regression BASELINE CANDIDATE              # compare two tapes
samanta regression BASELINE --replay               # replay BASELINE against the installed environment
samanta regression BASELINE --replay --isolate     # ... each call in a subprocess
samanta regression A B --break-report break.json   # mark differences that BREAK explains (repeatable)
samanta regression A B --fail-on unexplained       # exit 1 only on unexplained regressions
samanta regression A B --fail-on never             # always exit 0
samanta regression A B --format json --output regression.json
samanta regression A B -v                          # evidence of every finding, and the limitations
```

* `BASELINE` and `CANDIDATE` are tape names (as given to `samanta record
  --tape`) or paths. Give either `CANDIDATE` or `--replay`, not both and
  not neither; otherwise the command exits 2.
* `--replay` uses the default replay settings (plus `--strict` when given).
  Replay runs library code:
  it is not a sandbox (see [replay-safety.md](replay-safety.md)).
* `--break-report FILE` takes the JSON output of `samanta break` (for
  example `samanta break DIST --format json --output break.json`). A file
  that is not a `kind: "break"` document is rejected with exit 2.
* `--strict` also compares private attributes (names starting with `_`)
  of recorded objects, which are ignored by default. It applies to the tape
  comparison and, with `--replay`, to the replay.

**Exit codes:**
* `0`: no regression at the `--fail-on` level, or `--fail-on never`;
* `1`: at least one regression (default `--fail-on any`), or at least one
  unexplained regression (`--fail-on unexplained`);
* `2`: the command could not run (missing tape, bad `--break-report`,
  both or neither of `CANDIDATE` and `--replay`).

A **regression** is a finding with severity `high` or `medium` and
certainty `confirmed` or `possible`. Low-severity findings
(`warning-changed`, `call-new`, `call-order-changed`) are reported but
never fail the run.

## How it works

1. **Alignment.** In compare mode, calls are paired with COMPARE's
   alignment: by target and arguments, the n-th occurrence in the baseline
   with the n-th in the candidate. Outcomes are compared on the encoded
   tape data, with the normalisation described in
   `samanta/core/comparator.py` (memory addresses, warning file/line and
   file-read effects are ignored). In replay mode, each replay result is
   used directly.
2. **Classification.** Each difference path is mapped to a code (table
   below), and the differences are grouped per (code, distribution, API).
   One finding lists the number of calls, up to three example details, up
   to 20 call ids and up to 50 caller locations.
3. **Mapping to a dependency.** A call target such as `driftlib:slugify`
   is mapped to its distribution from the tape's own package table, then
   from the installed environment.
4. **Certainty.** The tapes' package tables are compared. A difference is
   `confirmed` when the version of the call's distribution changed between
   the two sides, and `possible` when it did not (nondeterminism, inputs or
   the environment may explain it). `replay-failed` is always `unknown`.
5. **Explanation.** A finding is `explained` when a BREAK finding (any code
   except `api-added`) names the same distribution and API, and
   `unexplained` otherwise. With the BREAK report for driftlib 1.0.0 →
   2.0.0, which has one `api-deprecated` finding for `driftlib.chunk`,
   `warning-changed` on `driftlib.chunk` becomes explained. In the JSON,
   each finding has `data.explanation` and `data.explained_by` (BREAK
   finding ids).

The example, with a BREAK report for the same upgrade:

```console
$ samanta break driftlib --from 1.0.0 --to 2.0.0 --find-links ../drift-wheels --format json --output ../break.json
$ PYTHONPATH=v2 samanta regression drift-v1 drift-v2 --break-report ../break.json
SAMANTA regression: /work/version_drift/.samanta/tapes/drift-v1.json vs /work/version_drift/.samanta/tapes/drift-v2.json  (compare)
Calls compared: 5, matched 2, 0 not compared
Behaviour changes: 3 (1 explained by API changes, 2 unexplained); 2 of them are regressions (high or medium severity)
  package changed: driftlib driftlib==1.0.0 -> driftlib==2.0.0

CONFIRMED (3)
  ...the same three findings...

Explained by BREAK findings:
  driftlib.chunk (warning-changed): by d067e34a217afc5c
```

`../drift-wheels` holds wheels built from `v1/` and `v2/`; the example
does not ship them. `--fail-on unexplained` still exits 1 here, because the
parse_ratio and slugify regressions are unexplained.

## Findings

| code | severity | meaning |
| --- | --- | --- |
| `exception-changed` | high | the exception class, message or arguments differ, or the call returned on one side and raised on the other |
| `return-changed` | medium | the returned value differs |
| `effects-changed` | medium | the recorded side effects differ (by category) |
| `receiver-changed` | medium | the object's state after a method call differs |
| `stream-changed` | medium | a generator yielded different items or ended differently |
| `call-missing` | medium | a baseline call has no partner in the candidate |
| `replay-failed` | medium | with `--replay`: the call could not be re-executed (error, timeout, crash); certainty `unknown` |
| `warning-changed` | low | the emitted warnings differ (by category and message) |
| `call-new` | low | a candidate call has no partner in the baseline |
| `call-order-changed` | low | the same top-level calls happened in a different order; one finding, at the first divergence |

Certainty is `confirmed` or `possible` as described above (`unknown` for
`replay-failed`). `call-missing`, `call-new` and `call-order-changed` occur
only in compare mode. `call-new` and `call-order-changed` are low
severity, so they are reported but never count as regressions.

In replay mode, results with status `skipped`, `blocked` or
`nondeterministic` are not compared. They are counted in
`summary.not_compared`, in a note, and on the text output's second line
(`K not compared (n reason, ...)`).

Every finding uses the shared evidence model
([evidence-model.md](evidence-model.md)). Its `data` holds `calls`,
`call_ids`, `explanation`, `explained_by` (BREAK finding ids) and
`version_changed`.

## JSON document

`kind: "regression"`, `schema_version: 1`, and these fields:
* `samanta_version`, `project` (`dir`);
* `mode`: `compare` or `replay`;
* `baseline`, `candidate` (the tape paths; in replay mode the candidate is
  `"replay against the installed environment"`);
* `package_changes`: `[{package, baseline, candidate}]`, for example
  `{"package": "driftlib", "baseline": "driftlib==1.0.0", "candidate": "driftlib==2.0.0"}`;
* `summary`: `calls_compared`, `matched`, `not_compared` (counts by replay
  status), `by_distribution` (calls with behavioural evidence per
  distribution), `findings`, `regressions`, `explained`, `unexplained`, and
  counts by `certainty` and by `severity`;
* `findings`;
* `limitations`;
* `notes`. When no package version differs between the two sides, a note
  says that the differences may not come from an upgrade.

`findings`, `explained` and `unexplained` count all behaviour changes,
including low-severity ones; `regressions` counts only the high and medium
ones. The text output's third line shows the same numbers: `Behaviour
changes: 3 (0 explained by API changes, 3 unexplained); 2 of them are
regressions (high or medium severity)`.

## Python API

```python
import samanta

base = samanta.load_tape(".samanta/tapes/drift-v1.json")
cand = samanta.load_tape(".samanta/tapes/drift-v2.json")
report = samanta.analyze_regression(".", base, candidate=cand, breaks=[break_report])
for finding in report.regressions:
    print(finding.code, finding.subject, finding.data["explanation"])
report.to_dict()   # the --format json document (kind "regression")
```

```python
analyze_regression(project_dir, baseline, *, candidate=None, replay=None,
                   breaks=(), surface=None, strict=False) -> RegressionReport
```

* Give exactly one of `candidate` (a `Tape`) or `replay` (a
  `ReplayReport` from `samanta.replay(baseline)`); otherwise `ValueError`.
* `breaks`: BREAK reports, their JSON documents, or single findings.
* `surface`: a SURFACE report. When given, recorded module paths are
  mapped to the public API names the project uses; otherwise the recorded
  module path is kept (`driftlib.slugify`).
* `strict`: passed to the tape comparison (compare mode only).

## Limitations

From the report's `limitations`:
* Only recorded calls are compared. APIs the recordings did not exercise
  have no behavioural evidence (see [coverage.md](coverage.md)). No finding
  means "no difference in these recordings", never "compatible".
* A difference between two recordings can also come from nondeterminism,
  different inputs or the environment. Such differences are `possible` when
  the dependency's version did not change, but are still `confirmed` when it
  did, even if the real cause is something else.
* Calls skipped or blocked by the replay safety policy are not compared.

Also:
* A call is attributed to the distribution that owns its module, and
  certainty looks only at that distribution's version. A behaviour change
  caused by an upgraded transitive dependency is reported against the API
  the project called, as `possible` if that API's own distribution did not
  change version.
* "Explained" only means that BREAK reported something about the same API.
  It does not check that the API change causes this particular difference.
* Calls whose distribution cannot be determined from the tape or the
  environment get distribution `unknown` and a limitation saying so.
