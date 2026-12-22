# Benchmarks

There are three benchmarks, each a script in `benchmarks/`. They are
measured, not estimated, except where a number is labelled as an estimate.
The numbers below come from one machine on 2026-12-23:
- Windows 11, 12 CPUs, CPython 3.13.9;
- SAMANTA 2.0.0.dev0, the `samanta-2.0` branch working tree.

Rerun them to get numbers for your environment.

## Accuracy (BREAK)

`benchmarks/accuracy/` holds real projects whose upgrade outcomes were
established by hand from the released source code.

```console
$ python benchmarks/accuracy/accuracy.py verify --wheels DIR...   # check the ground truth against the release wheels
$ python benchmarks/accuracy/accuracy.py run --repeat 3 [--find-links DIR] [--json FILE]
```

### Ground truth

Each case is a project directory (`pyproject.toml` and `app.py`) and a
`truth.json`. Every item names:
- a usage site: an anchor text that must match exactly one line of
  `app.py`;
- the API's last name component;
- a label: `breaking` (the code fails after the upgrade), `behaviour` (the
  call still runs but a documented default or semantic it relies on
  changed) or `unchanged`;
- **evidence:** regular expressions that must be present or absent in named
  files of named release wheels.

`verify` checks every pattern by reading the wheels as zip archives. It
imports nothing and does not use SAMANTA. A label whose evidence fails is
not ground truth. All 59 evidence patterns pass.

| case | upgrades | items |
| --- | --- | --- |
| `packaging_click` | packaging 21.3 → 22.0, click 8.0.0 → 8.1.0 | 5 breaking, 6 unchanged |
| `pallets` | Flask 2.2.5 → 2.3.0, itsdangerous 2.0.1 → 2.1.0, Jinja2 3.0.3 → 3.1.0, MarkupSafe 2.0.1 → 2.1.0, Werkzeug 2.3.8 → 3.0.0 | 8 breaking, 1 behaviour, 8 unchanged |

### Scoring

- A **positive** is a BREAK finding reported as breaking: certainty
  `confirmed` or `possible`, severity `high` or `medium`.
- A finding **matches** an item when it is for the item's distribution, one
  of its locations is the item's anchor line, and its subject ends with the
  item's name.
- **TP:** a breaking or behaviour item with a matching positive.
- **FN:** such an item without one. If only an `unknown` finding matches,
  the result is shown as "FN (unknown)" and still counts as FN.
- **TN:** an unchanged item with no matching positive.
- **FP:** every positive that matches no breaking or behaviour item.
- Precision = TP/(TP+FP), recall = TP/(TP+FN), F1 = their harmonic mean.
- **Repeatability:** the identical set of finding ids in every run.

### Results (PyPI releases, 3 runs)

| case | TP | FP | FN | TN | precision | recall | F1 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| packaging_click | 4 | 0 | 1 | 6 | 1.000 | 0.800 | 0.889 |
| pallets | 9 | 0 | 0 | 8 | 1.000 | 1.000 | 1.000 |
| **total** | **13** | **0** | **1** | **14** | **1.000** | **0.929** | **0.963** |

- **Repeatable:** yes, identical finding ids in all 3 runs.
- **Unresolved analysis rate:** 0 unresolved references across the 31 APIs
  BREAK checked, 0 items with only `unknown` findings, and no used name
  missing from both releases.

These packages are pure Python with type stubs or plain source, so the
unresolved rate here says nothing about compiled packages. A compiled module
without a stub gives `api-unverifiable` (unknown), never a guess. The
synthetic suite in `tests/test_break.py` covers that case.

The remaining false negative: **`click.option(..., autocompletion=None)`**.
`option()` copies `**attrs`, picks the option class at run time
(`attrs.pop("cls", Option)`) inside a nested function, and passes the
keywords through `Option.__init__(**attrs)` and `super().__init__` to
`Parameter.__init__`, where 8.1.0 removed `autocompletion`. Seeing this
statically would mean data-flow analysis of the library's function bodies.
Flagging every keyword that a `**kwargs` parameter absorbs would make
nearly every `click.option` call "unverifiable". It is a documented false
negative ([limitations.md](limitations.md)).

History. The first run of this benchmark found 12 TP, 0 FP, 2 FN. Two
changes, each with a synthetic regression test, raised it to the numbers
above:
- **Decorated functions are now bound in SURFACE.** `@click.group() def
  cli` makes `cli` a `Group`, from `group`'s `Callable[..., Group]` return
  annotation. The removed `Group.resultcallback` was previously invisible:
  not found, and not even reported as unresolved.
- **A new `keyword-absorbed` finding** (possible, medium) for calls that
  pass a keyword which the old release declared and the new one accepts only
  through `**kwargs` (Flask 2.3 `json.dumps(app=...)`). The keyword is named
  by the call and the signature change is in both releases' source, so this
  is evidence rather than a guess. It stays `possible`, because the
  library's handling of `**kwargs` is not analysed.

Both changes were motivated by the false negatives they fix. The second case
(`pallets`) was written and labelled before either change was measured on
it. This is a small, hand-picked sample of 28 labelled items in 7
distributions. It shows that BREAK handles these documented changes. **It is
not an estimate of precision or recall on arbitrary projects.**

The offline synthetic suite (`tests/test_break.py`, the `netkit` and
`clikit` series) asserts the exact expected findings for every change kind.
It is a regression test whose expectations are written to match. It is
not an accuracy measurement.

## Token efficiency

`benchmarks/tokens.py` copies a project to a temporary directory and runs
the commands an agent would use.

```console
$ python benchmarks/tokens.py benchmarks/accuracy/cases/pallets --break flask@2.2.5..2.3.0 ... [--json FILE]
```

- **Baseline:** what an agent reads without the agent layer. That is the
  standard JSON reports: `samanta break --format json` for every target,
  plus `samanta graph --format json` and `samanta coverage --format json`.
- **Tokenizer:** `tiktoken` 0.14.0 with the `cl100k_base` encoding. This is a
  public BPE tokenizer; Claude's tokenizer is not public, so absolute
  counts for Claude differ. Ratios between outputs are what matter. Without
  `tiktoken` installed, the script counts characters / 4 and labels the
  result an estimate.

Columns:
- **evidence:** evidence records in the output;
- **dup:** evidence records that are exact duplicates;
- **findings / with all locations / with evidence:** baseline findings
  present in the output, how many with their complete location list, and
  how many with their evidence.

**pallets** (5 BREAK targets, 14 findings):

| output | bytes | tokens | vs baseline | evidence | dup | findings | all locations | with evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| baseline: break ×5 + graph + coverage | 35,510 | 10,085 | 100% | 39 | 0 | 14 | 14 | 14 |
| A `agent export` (whole state) | 28,011 | 8,250 | 81.8% | 39 | 0 | 14 | 14 | 14 |
| B `agent summary` | 2,705 | 770 | 7.6% | 0 | 0 | 5 | 5 | 0 |
| C `agent findings --limit 500` (brief) | 5,359 | 1,402 | 13.9% | 0 | 0 | 14 | 14 | 0 |
| C3 `agent findings --full --evidence` | 15,279 | 4,526 | 44.9% | 39 | 0 | 14 | 14 | 14 |
| D `agent dependency flask` | 2,483 | 703 | 7.0% | 0 | 0 | 4 | 4 | 0 |
| E `agent show ID` | 861 | 229 | 2.3% | 2 | 0 | 1 | 1 | 1 |

**packaging_click** (2 BREAK targets, 5 findings):

| output | bytes | tokens | vs baseline | evidence | dup | findings | all locations | with evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| baseline | 15,590 | 4,329 | 100% | 14 | 0 | 5 | 5 | 5 |
| A export | 12,989 | 3,626 | 83.8% | 14 | 0 | 5 | 5 | 5 |
| B summary | 2,455 | 651 | 15.0% | 0 | 0 | 5 | 5 | 0 |
| C findings (brief) | 1,964 | 494 | 11.4% | 0 | 0 | 5 | 5 | 0 |
| C3 findings (full + evidence) | 5,457 | 1,522 | 35.2% | 14 | 0 | 5 | 5 | 5 |
| D dependency click | 2,026 | 550 | 12.7% | 0 | 0 | 3 | 3 | 0 |
| E show ID | 861 | 220 | 5.1% | 2 | 0 | 1 | 1 | 1 |

With 20 or fewer findings, the first page of `agent findings` is the whole
list, so it measures the same as C.

What is retained and what is omitted:
- **`export`** keeps every baseline finding, location and evidence record
  (0 missing).
- **Brief findings** keep every id, code, certainty, severity, subject,
  message, next action and location (the first three plus a count).
  - They omit the evidence, the engine, `limitations` / `open_questions` and
    `versions`. `show ID` or `--evidence` retrieves them.
- **`summary`** keeps counts and the top five actionable findings only.
- **`dependency`** keeps one distribution's findings (brief), requirements,
  coverage metrics and BREAK and FLOOR results.

Deduplication. In these two projects the baseline itself has no duplicate
evidence: each BREAK finding cites its own usage record. The export's savings
come mainly from dropping repeated report framing, not from deduplication.
Before this benchmark, the export repeated the graph's and coverage's
findings inside their embedded documents: 10 duplicate records for
`pallets`. Those embedded documents now carry `finding_ids` instead. The
gains for an agent come from **asking narrower questions** (B, D, E), not
from compressing the whole.

## Performance

`benchmarks/performance.py` generates its fixtures in a temporary directory:
- a project of `--files` modules using `packaging` through 10 APIs each,
  plus one unresolved reference per file;
- a tape of `--calls` recorded calls;
- with `--environment`, a project declaring every installed distribution;
- with `--case`, `--find-links` and `--break`, BREAK through
  `agent inspect`.

It reports the minimum and median of `--repeat` runs, and the peak traced
Python allocation (tracemalloc, measured in a separate run).

```console
$ python benchmarks/performance.py --repeat 5 --environment \
      --case benchmarks/accuracy/cases/packaging_click --find-links DIR \
      --break packaging@21.3..22.0 --break click@8.0.0..8.1.0
```

Project `.venv` (10 installed distributions); 200 + 1 files, a 20,000-call
tape, 5 runs:

| step | min ms | median ms | peak MiB |
| --- | --- | --- | --- |
| SURFACE, no tapes | 167.2 | 169.2 | 3.08 |
| SURFACE + 20,000-call tape | 203.4 | 204.2 | 3.08 |
| graph (synthetic project) | 3.0 | 3.0 | 0.06 |
| coverage (surface and graph given) | 1.9 | 2.0 | 0.25 |
| `agent inspect` (no BREAK) | 260.1 | 264.8 | 5.95 |
| serialize the state (`json.dumps`, 88,733 bytes) | 0.39 | 0.46 | 0.11 |
| load the state | 0.75 | 0.77 | 0.36 |
| query: summary (includes the staleness check) | 17.0 | 17.5 | 0.34 |
| query: findings page / dependency / coverage | 0.005 / 0.027 / 0.006 | | |
| inspect + BREAK ×2, **cold** (empty snapshot cache) | 318.6 | 327.1 | 7.89 |
| inspect + BREAK ×2, **cached** snapshots, no previous state | 95.7 | 96.8 | 4.53 |
| inspect + BREAK ×2, **incremental** (previous state, unchanged: reused) | 36.2 | 36.7 | 2.94 |

Notes on these numbers:
- The staleness check (hashing the names, sizes and modification times of
  the project's files) dominates `summary`. The queries themselves take
  microseconds.
- "Cold" reads the release wheels from a local `--find-links` directory, so
  the time excludes any download.

**Large environment** (Anaconda, 415 installed distributions, same
fixtures, 3 runs, median ms). These numbers led to a fix in this milestone:
1. Every analysis cleared the import-name cache.
2. The cache was rebuilt through `importlib.metadata.packages_distributions()`,
   which stats every installed file.
3. The graph parsed the METADATA of every installed distribution, about
   five times each.

| step | before | after |
| --- | --- | --- |
| SURFACE, no tapes | 2,760 | 179 |
| graph of the synthetic project (1 declared dependency) | 3,465 | 6.1 |
| `agent inspect` (no BREAK) | 5,809 | 285 |
| graph declaring all 415 distributions (1,280 edges, 2,924 inactive requirements) | 4,731 | 2,268 |

The fix:
- the import-name index is cached per environment state (`sys.path`
  directories' modification time and entry count);
- it is built from `top_level.txt` or RECORD paths without stat-ing each
  file;
- the graph looks up only the distributions it reaches, by name, and parses
  each METADATA once.

A regression test checks that the by-name graph equals a full scan. The
last row still reads 415 distributions' metadata and parses about 4,200
requirements. That cost is inherent to a graph of that size.
