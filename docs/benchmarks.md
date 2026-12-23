# Benchmarks

There are four benchmarks, each a script in `benchmarks/`: BREAK accuracy,
SECURITY accuracy, token efficiency and performance. They are
measured, not estimated, except where a number is labelled as an estimate.
The numbers below come from one machine on 2026-12-23:
- Windows 11, 12 CPUs, CPython 3.13.9;
- SAMANTA 2.0.0rc1, the `samanta-2.0` branch working tree.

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

## Accuracy (SECURITY)

`benchmarks/accuracy/security_accuracy.py` checks SECURITY's vulnerability
verdicts against what each project's **own changelog** says a release
fixed. The labels do not come from OSV, so the benchmark measures OSV plus
SAMANTA against the vendors.

```console
$ python benchmarks/accuracy/security_accuracy.py verify --sdists DIR   # check the ground truth's evidence
$ python benchmarks/accuracy/security_accuracy.py run --repeat 3 [--offline --cache-dir DIR] [--json FILE]
```

### Ground truth

`benchmarks/accuracy/security/truth.json` holds 16 items in 3 distributions
(requests, idna, urllib3) covering 7 fixes. Each item names a
distribution, a version, the fixing release (`fixed_in`) and a label:
- **`affected`:** the changelog says so with an explicit range, or the
  version is the release immediately before the fixing release;
- **`not-affected`:** the fixing release itself, or a version the
  changelog's explicit range excludes.

`verify` checks the evidence: a regular expression per item, matched
against the changelog inside the named release sdist, whose SHA-256 prefix
is also checked. It imports and executes nothing, and does not use SAMANTA.
All 16 evidence patterns matched.

### Scoring

An item is **found** when SAMANTA reports, for that distribution and
version, a vulnerability whose fixed versions include `fixed_in`.
- `affected` items: found is TP, not found is FN.
- `not-affected` items: found is FP, not found is TN.
- Reported vulnerabilities that no item covers are listed as
  **unlabelled**. Changelogs do not mention every advisory, so they count
  neither as false positives nor as correct.

### Results (SAMANTA 2.0.0rc1, 3 runs)

| TP | FP | FN | TN | precision | recall | F1 | repeatable |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 8 | 0 | 0 | 8 | 1.000 | 1.000 | 1.000 | yes |

The run read advisories from the local store, filled from OSV
(`api.osv.dev`) for these 3 distributions before the run. OSV's data
changes over time, so a later run can differ. Every version also had
unlabelled advisories (for example `PYSEC-2026-2275` for requests 2.32.4);
`--json` lists them.

This is a small, hand-picked sample chosen because its changelogs name the
fix. It shows that SAMANTA's range evaluation agrees with the vendors on
these 16 items. **It is not an estimate of SECURITY's, or OSV's, accuracy
in general**, and it does not measure exposure (`api-referenced`,
`runtime-observed`), which has no ground truth here.

## Token efficiency

`benchmarks/tokens.py` copies a project to a temporary directory and runs
the commands an agent would use.

```console
$ python benchmarks/tokens.py benchmarks/accuracy/cases/pallets --break flask@2.2.5..2.3.0 ... [--json FILE]
```

- **Baseline:** what an agent reads without the agent layer: every engine
  report the state contains, as standard JSON.
  - `samanta break` and `samanta predict` for every target, then `graph`,
    `coverage`, `ecosystem --no-activity` and `risk`.
  - With `--upgrade-engines`, also `security`, and `advise` and `changes`
    for every target.
- **Tokenizer:** `tiktoken` 0.14.0 with the `cl100k_base` encoding. This is a
  public BPE tokenizer; Claude's tokenizer is not public, so absolute
  counts for Claude differ. Ratios between outputs are what matter. Without
  `tiktoken` installed, the script counts characters / 4 and labels the
  result an estimate.
- **`--upgrade-engines`** runs `agent inspect` with `--security --advise
  --changes` and adds the rows F to I. SECURITY reads the local advisory
  store only (`--offline`); the run cited here used a store filled
  beforehand from OSV.

Columns:
- **evidence:** evidence records in the output;
- **dup:** evidence records that are exact duplicates;
- **findings / with all locations / with evidence:** baseline findings
  present in the output, how many with their complete location list, and
  how many with their evidence.

Results for SAMANTA 2.0.0rc1:

**pallets, M2 engines (5 BREAK targets)**: 35 baseline findings, 0 missing from the export.

| output | bytes | tokens | vs baseline | evidence | dup | findings | all locations | with evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| baseline | 80,493 | 22,343 | 100.0% | 57 | 15 | 35 | 35 | 35 |
| A `agent export` (whole state) | 59,464 | 17,170 | 76.8% | 43 | 0 | 35 | 35 | 35 |
| B `agent summary` | 3,107 | 907 | 4.1% | 0 | 0 | 5 | 4 | 0 |
| C `agent findings --limit 500` (brief) | 14,295 | 3,819 | 17.1% | 0 | 0 | 35 | 34 | 0 |
| C2 `agent findings` (first page) | 7,977 | 2,177 | 9.7% | 0 | 0 | 19 | 18 | 0 |
| C3 `agent findings --full --evidence` | 34,017 | 9,614 | 43.0% | 43 | 0 | 35 | 35 | 35 |
| D `agent dependency markupsafe` | 4,407 | 1,243 | 5.6% | 0 | 0 | 7 | 7 | 0 |
| E `agent show fc06dbd6c21308f5` | 831 | 217 | 1.0% | 2 | 0 | 1 | 1 | 1 |

**pallets, with `--upgrade-engines`**: 62 baseline findings, 0 missing from the export.

| output | bytes | tokens | vs baseline | evidence | dup | findings | all locations | with evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| baseline | 173,874 | 50,318 | 100.0% | 115 | 25 | 62 | 62 | 62 |
| A `agent export` (whole state) | 163,141 | 51,220 | 101.8% | 124 | 0 | 62 | 62 | 62 |
| B `agent summary` | 4,237 | 1,334 | 2.7% | 0 | 0 | 4 | 3 | 0 |
| C `agent findings --limit 500` (brief) | 38,490 | 11,031 | 21.9% | 0 | 0 | 62 | 60 | 0 |
| C2 `agent findings` (first page) | 9,986 | 2,942 | 5.8% | 0 | 0 | 14 | 13 | 0 |
| C3 `agent findings --full --evidence` | 110,064 | 34,919 | 69.4% | 124 | 0 | 62 | 62 | 62 |
| D `agent dependency werkzeug` | 14,887 | 4,389 | 8.7% | 0 | 0 | 15 | 14 | 0 |
| E `agent show fc06dbd6c21308f5` | 831 | 217 | 0.4% | 2 | 0 | 1 | 1 | 1 |
| F `agent risk` | 1,080 | 292 | 0.6% | 0 | 0 | 0 | 0 | 0 |
| F2 `agent risk werkzeug` | 9,735 | 2,891 | 5.7% | 0 | 0 | 6 | 6 | 0 |
| G `agent advice flask` | 2,657 | 847 | 1.7% | 0 | 0 | 0 | 0 | 0 |
| H `agent security` | 21,062 | 6,425 | 12.8% | 0 | 0 | 13 | 13 | 0 |
| I `agent file app.py` | 26,901 | 7,973 | 15.8% | 0 | 0 | 27 | 25 | 0 |

**packaging_click, M2 engines (2 BREAK targets)**: 12 baseline findings, 0 missing from the export.

| output | bytes | tokens | vs baseline | evidence | dup | findings | all locations | with evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| baseline | 32,218 | 8,840 | 100.0% | 20 | 3 | 12 | 12 | 12 |
| A `agent export` (whole state) | 25,376 | 6,999 | 79.2% | 17 | 0 | 12 | 12 | 12 |
| B `agent summary` | 2,770 | 765 | 8.7% | 0 | 0 | 5 | 4 | 0 |
| C `agent findings --limit 500` (brief) | 4,883 | 1,264 | 14.3% | 0 | 0 | 12 | 11 | 0 |
| C2 `agent findings` (first page) | 4,883 | 1,264 | 14.3% | 0 | 0 | 12 | 11 | 0 |
| C3 `agent findings --full --evidence` | 11,961 | 3,245 | 36.7% | 17 | 0 | 12 | 12 | 12 |
| D `agent dependency click` | 3,349 | 901 | 10.2% | 0 | 0 | 6 | 6 | 0 |
| E `agent show ca16a063433fbbd6` | 1,285 | 374 | 4.2% | 1 | 0 | 1 | 1 | 1 |

**packaging_click, with `--upgrade-engines`**: 18 baseline findings, 0 missing from the export.

| output | bytes | tokens | vs baseline | evidence | dup | findings | all locations | with evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| baseline | 49,127 | 13,847 | 100.0% | 27 | 3 | 18 | 18 | 18 |
| A `agent export` (whole state) | 40,585 | 11,434 | 82.6% | 24 | 0 | 18 | 18 | 18 |
| B `agent summary` | 3,166 | 893 | 6.4% | 0 | 0 | 5 | 4 | 0 |
| C `agent findings --limit 500` (brief) | 6,874 | 1,788 | 12.9% | 0 | 0 | 18 | 17 | 0 |
| C2 `agent findings` (first page) | 6,874 | 1,788 | 12.9% | 0 | 0 | 18 | 17 | 0 |
| C3 `agent findings --full --evidence` | 17,342 | 4,839 | 34.9% | 24 | 0 | 18 | 18 | 18 |
| D `agent dependency click` | 4,407 | 1,177 | 8.5% | 0 | 0 | 9 | 9 | 0 |
| E `agent show ca16a063433fbbd6` | 1,296 | 376 | 2.7% | 1 | 0 | 1 | 1 | 1 |
| F `agent risk` | 760 | 202 | 1.5% | 0 | 0 | 0 | 0 | 0 |
| F2 `agent risk packaging` | 2,946 | 785 | 5.7% | 0 | 0 | 5 | 5 | 0 |
| G `agent advice click` | 1,978 | 596 | 4.3% | 0 | 0 | 0 | 0 | 0 |
| H `agent security` | 1,366 | 385 | 2.8% | 0 | 0 | 0 | 0 | 0 |
| I `agent file app.py` | 3,638 | 925 | 6.7% | 0 | 0 | 6 | 5 | 0 |

With 20 or fewer findings, the first page of `agent findings` is the whole
list, so it measures the same as C.

What is retained and what is omitted:
- **`export`** keeps every baseline finding, location and evidence record
  (0 missing in all four runs).
- **Brief findings** keep every id, code, certainty, severity, subject,
  message, next action and location (the first three plus a count).
  - They omit the evidence, the engine, `limitations` / `open_questions` and
    `versions`. `show ID` or `--evidence` retrieves them.
- **`summary`** keeps counts and the top five actionable findings only.
- **`dependency`** keeps one distribution's findings (brief), requirements,
  coverage metrics and BREAK and FLOOR results.
- **`risk`** keeps the band, score and top factors per dependency;
  **`risk DIST`** keeps every factor with the finding ids it cites.
- **`advice DIST`** keeps the recommendation, the candidates and the
  reasons for rejecting each.

How to read these numbers:
- **The whole export is not much smaller than the engine reports.** With
  the M2 engines it is 77–79% of the baseline. With `--upgrade-engines` it
  is 83% for packaging_click and 102% for pallets, because the state holds
  more than the reports print (ids, next actions, evidence tables, the
  per-dependency risk and advice documents). Use the export to archive a
  state, not as agent context.
- **Deduplication:** the baseline repeats evidence across reports (15, 3
  and 25 duplicate records). The agent layer stores each record once (0
  duplicates in every output).
- **Narrower questions save tokens, not compression.** A summary is 2.7–8.7%
  of the baseline, one dependency 5.6–10.2%, one finding with its evidence
  0.4–4.2%, and the risk overview 0.6–1.5%.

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
tape, 2,000 synthetic advisories for `packaging`, 5 runs, SAMANTA 2.0.0rc1:

| step | min ms | median ms | peak MiB |
| --- | --- | --- | --- |
| SURFACE, no tapes | 182.3 | 186.5 | 3.08 |
| SURFACE + 20,000-call tape | 215.1 | 250.9 | 3.08 |
| graph (synthetic project) | 4.4 | 4.6 | 0.06 |
| coverage (surface and graph given) | 3.2 | 3.7 | 0.25 |
| `agent inspect` (no BREAK) | 272.6 | 281.1 | 5.95 |
| serialize the state (`json.dumps`, 90,594 bytes) | 0.4 | 0.4 | 0.11 |
| load the state | 0.8 | 0.9 | 0.36 |
| query: summary (includes the staleness check) | 17.6 | 18.0 | 0.34 |
| query: findings page / dependency / coverage / risk DIST / file (median) | 0.010 / 0.050 / 0.014 / 0.003 / 0.536 | | |
| SECURITY: import 2,000 OSV records | 102.9 | 105.1 | 5.17 |
| SECURITY: check installed packages, offline (569 vulnerabilities) | 149.4 | 151.6 | 5.57 |
| ECOSYSTEM (graph only, no release data) | 0.2 | 0.2 | 0.00 |
| RISK over 569 SECURITY findings | 61.5 | 62.7 | 5.91 |
| MCP `tools/call samanta_summary` (loads the state) | 19.6 | 21.0 | 0.62 |
| MCP `tools/call samanta_findings` (20) | 18.9 | 22.1 | 0.62 |
| graph of every installed distribution (10) | 27.0 | 27.9 | 0.41 |
| inspect + BREAK ×2, **cold** (empty snapshot cache) | 356.9 | 378.5 | 8.35 |
| inspect + BREAK ×2, **cached** snapshots, no previous state | 101.3 | 107.8 | 5.12 |
| inspect + BREAK ×2, **incremental** (previous state, unchanged: reused) | 42.8 | 43.0 | 2.94 |

Notes on these numbers:
- The staleness check (hashing the names, sizes and modification times of
  the project's files) dominates `summary`. The queries themselves take
  microseconds.
- "Cold" reads the release wheels from a local `--find-links` directory, so
  the time excludes any download.
- The SECURITY rows use `--advisories N` synthetic OSV records (default
  2,000), each affecting `packaging`, imported into an empty store. 153 of
  the 569 vulnerabilities are `runtime-observed` because the tape calls the
  functions the records name.
- Two fixes came from this benchmark:
  - The SECURITY check computed the import locations once per advisory
    instead of once per package: 1,450 ms before, 160 ms after.
  - Bounded reads (`read(limit + 1)`) allocated their whole limit up front.
    Importing 2,000 records peaked at 954 MiB; it now peaks at 5.17 MiB.
    The same pattern made every release download allocate 200 MB; this
    predates 2.0 and is fixed too.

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
