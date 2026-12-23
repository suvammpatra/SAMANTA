# BREAK: what does an upgrade break in this project?

> Status: new in the 2.0 development line (not in 1.0.0). Command, Python
> API and JSON fields may still change before 2.0.0 is released.

`samanta break` compares two releases of one dependency and reports the
changes that affect *this project's* usage of it, with the file:line of
every affected use. It answers questions like these:

* Upgrading from 1.0 to 2.0: does any function the code calls disappear?
* Does any call stop binding: a removed keyword, a new required argument,
  a parameter that became keyword-only?
* Does the code rely on a default that changed?
* Which used APIs become deprecated?

```console
$ samanta break netkit --from 1.0 --to 2.0 --find-links ../wheels
SAMANTA break: proj (/work/proj)
netkit 1.0 -> 2.0  (netkit-1.0-py3-none-any.whl -> netkit-2.0-py3-none-any.whl)
Releases from: /work/wheels
APIs used: 14 checked, 4 unaffected

CONFIRMED (5)
  high    call-incompatible   call to netkit.connect no longer binds in 2.0: missing required argument 'tls'
          at app.py:11
  high    call-incompatible   call to netkit.fetch no longer binds in 2.0: no parameter named 'verify'
          at app.py:8
  high    api-removed         netkit.legacy_get does not exist in 2.0
          at app.py:12
  low     api-deprecated      netkit.Client.get is deprecated in 2.0 (warns DeprecationWarning: Client.get is deprecated; use Client.request)
          at app.py:6
  info    api-added           netkit.upload does not exist in 1.0 but does in 2.0
          at app.py:18

POSSIBLE (3)
  medium  default-changed     netkit.fetch: default of 'timeout' changed from 30 to 10; the project relies on the default
          at app.py:8, app.py:9
  medium  signature-changed   netkit.on_event's signature changed in 2.0 and the project refers to it without a visible call
          at app.py:17
  medium  kind-changed        netkit.parse changed from a function to a class
          at app.py:13

UNKNOWN (2)
  medium  api-unverifiable    netkit.accel cannot be analysed in 2.0: netkit._speedups is a compiled module without a type stub
          at app.py:15
  medium  call-unverifiable   call to netkit.retry_policy cannot be checked against 2.0: decorated with a decorator that may change the signature
          at app.py:14

Not assessed:
  used names found in neither release: netkit.ghost

Summary: 6 breaking (3 confirmed, 3 possible), 2 unknown, 10 finding(s) in total
```

A real example: run against the published `packaging` releases, a file using
`LegacyVersion` and `LegacySpecifier` gets two `api-removed` findings for
21.3 → 22.0, which matches packaging's changelog.

## Usage

```console
samanta break DIST                         # installed version -> newest stable release
samanta break DIST --from 1.4 --to 2.0     # any two published versions
samanta break DIST --to 3.0rc1             # pre-releases only when named
samanta break DIST --all-changes           # also every public API change, used or not
samanta break DIST --fail-on possible      # exit 1 on possible breaks too (default: confirmed)
samanta break DIST --format json --output break.json
samanta break DIST --offline               # cached release data only
samanta break DIST --find-links ./wheels   # releases from a local directory
samanta break DIST -v                      # show the evidence of every finding
```

Options shared with `samanta floor`:
* `--index-url`, `--find-links`, `--cache-dir`, `--no-cache`, `--refresh`;
* `--exclude` and `--tape`;
* positional paths that limit the analysis.

Both commands use the same release cache. A release downloaded for one is
not downloaded again for the other.

**Exit codes:**
* `0`: no breaking finding at the `--fail-on` level;
* `1`: at least one breaking finding (severity high or medium) at that
  certainty;
* `2`: BREAK could not run. Examples: unknown version, no release list,
  `--offline` without cached data, or the same version for both ends.
  Unknown findings never fail the run. They are reported so that you can
  decide.

## How it works

1. **Usage:** SURFACE maps the project's references to the dependency,
   resolved against the `--from` release, not against whatever is installed.
   So receiver types (`client = Client(); client.get()`) and re-exports are
   those of the version you are upgrading from. A dependency that is neither
   installed nor declared is still found by its import name.
2. **Releases:** both releases are read from the index or `--find-links`,
   verified, parsed in memory with `ast`, and cached. Nothing from either
   release is executed.
3. **Per used API:** the name is resolved in both releases. Each reference
   is checked as follows:
   - every **call** is checked against both signatures, with the number of
     positional arguments and the keyword names it passes;
   - a call that bound before and does not bind after is
     `call-incompatible`;
   - a parameter whose default changed is reported when a call does not
     pass it and therefore relies on the default.
4. **Everything else** is listed instead of being guessed:
   - names found in neither release ("Not assessed");
   - references SURFACE could not resolve (counted, with examples);
   - modules that cannot be analysed (`unknown` findings).

## Findings

Every finding uses the shared evidence model ([evidence-model.md](evidence-model.md)).
Certainty and severity are fixed per code:

| code | certainty | severity | meaning |
| --- | --- | --- | --- |
| `api-removed` | confirmed | high | the used name does not exist in the target release |
| `call-incompatible` | confirmed | high | a call that bound in the baseline does not bind in the target (unknown keyword, too many positional arguments, missing required argument) |
| `kind-changed` | possible | medium | e.g. function → class; whether the use still works depends on run-time use |
| `signature-changed` | possible | medium | breaking signature change of an API the project refers to without a visible call (callback, alias) |
| `default-changed` | possible | medium | a default the project relies on changed (old and new source text shown) |
| `keyword-absorbed` | possible | medium | a call passes a keyword the baseline declared as a parameter and the target accepts only through `**kwargs`. The call still binds; whether the library still uses, ignores or rejects the keyword further down is not analysed. Only the calls that pass the keyword are listed |
| `api-deprecated` | confirmed | low | newly deprecated in the target: `@deprecated(...)` (PEP 702) or a top-level `warnings.warn(..., DeprecationWarning / PendingDeprecationWarning / FutureWarning)` |
| `api-unverifiable` | unknown | medium | the name cannot be analysed in one release (compiled module without stub, dynamic `__getattr__`, unparsable source) |
| `call-unverifiable` | unknown | medium | the call's binding cannot be decided (signature-changing decorator, `*args`/`**kwargs` at the call site, overloads) |
| `api-added` | confirmed | info | the project uses a name the baseline does not have (the baseline was already incompatible; see FLOOR) |

"Breaking" means severity high or medium, with certainty confirmed or
possible. Every finding carries:
* the baseline and target evidence, with each release file named;
* the parameter-level diff, when there is one;
* the project usage;
* the limitations that apply.

## The library diff (`--all-changes`)

`--all-changes` also lists every change to the dependency's public API,
used or not:
* `removed`, `added`, `kind-changed`;
* `signature-changed`, with each parameter change;
* `deprecated`;
* `undetermined`: present before, not analysable after.

In the text output, `!` marks breaking changes.

A module's public names are:
* its `__all__`, if it has one;
* otherwise its names without a leading underscore, plus one level of public
  class members.

These are not counted as public API:
* imports of other packages;
* in a plain module without `__all__`, names imported from sibling modules.
  By convention those are implementation details.

A package `__init__` that re-exports names does count.

A new positional parameter that `*args` used to absorb (`f(*args)` →
`f(cmd, *args)`) is shown but not marked breaking, because positional
callers still bind.

## Python API

```python
from samanta.analyzers.breaking import analyze_break

report = analyze_break(".", "netkit", from_version="1.0", to_version="2.0")
for finding in report.findings:
    print(finding.certainty, finding.code, finding.subject, [str(loc) for loc in finding.locations])
report.fails("confirmed")      # True when a confirmed breaking finding exists
report.to_dict()               # the --format json document (kind "break")
```

It takes the same keyword arguments as `analyze_floor` (`history`,
`find_links`, `index_url`, `offline`, `cache_dir`, `paths`, `exclude`,
`tapes`), plus `from_version`, `to_version`, `all_changes` and a precomputed
`surface`. It raises `BreakError` when the analysis cannot run.

`remap` decides which receiver types are used. With `True` (the default when
no `surface` is given), the project's usage is mapped again against the
baseline release, so receiver types and re-exports come from the version
being upgraded from, even when the dependency is not installed. With
`False`, the given `surface` is checked as it is. `samanta agent inspect`
passes its SURFACE report with `remap=True`, so the agent and `samanta
break` give the same findings.

`analyze_break` is also exported as `samanta.analyze_break`.

## JSON document

`kind: "break"`, `schema_version: 1`, and these fields:
* `project`, `distribution`, `import_names`;
* `from` / `to` (`version`, `file`);
* `source`, `offline`, `cache`;
* `summary`: `apis_checked`, `apis_unchanged`, `findings`, `breaking`, and
  counts by `certainty` and by `severity`;
* `findings`: see [evidence-model.md](evidence-model.md);
* `unassessed`: `unresolved_references`, `unresolved_examples`,
  `not_in_either_release`;
* `downloads`, the release files this run read (empty when the cache
  answered);
* `notes`;
* with `--all-changes`, `library_changes` (`counts`, `changes`).

The output is deterministic. The same inputs and cache give the same
document, apart from `downloads`.

## Limitations

* **Static only.** BREAK compares names and signatures. Behaviour changes
  inside an unchanged signature are not visible: a function that now
  returns something different is not reported. Recording and replay show
  those (`samanta record` → `samanta replay` with the new version
  installed).
* **Compiled code.** Modules shipped only as compiled extensions, with no
  `.pyi` stub in the wheel, are `unknown`, never "removed". This matters for
  packages that are largely compiled (numpy, pandas internals).
* **Defaults** are compared by their source text. `None` vs `None` is
  unchanged, and `DEFAULT` vs `_DEFAULT` counts as changed even if both name
  the same value. Defaults longer than 200 characters are truncated.
* **Deprecations** are only those declared statically, as described above.
  Deprecations raised conditionally or through helper functions are not
  seen.
* **Usage** is SURFACE's: dynamic access (`getattr` with computed names,
  untyped receivers) is unresolved. It is counted under "Not assessed", not
  hidden. Calls seen only in tapes are checked for existence, not for call
  shape.
* **Subclassing:** methods the project overrides or inherits are not
  checked against the new base class signatures.
* **Keywords passed through `**kwargs`** are not followed into the
  library. A call to `f(**attrs)` binds whatever keywords it gets, so
  removing a keyword further down (`option(**attrs)` → `Option(**attrs)` →
  `Parameter.__init__`) is invisible. Known real case: click 8.1 removed
  `autocompletion=`, which `click.option(...)` passes through this way
  ([benchmarks.md](benchmarks.md#accuracy-break)). When the baseline itself
  declared the keyword, the call is reported as `keyword-absorbed`.
* **Decorated functions** take the type the decorator's annotations give
  them. `@click.group() def cli` makes `cli` a `Group`, because `group()`
  returns `Callable[..., Group]`. A decorator without a usable annotation
  makes attribute uses of the decorated name unresolved, not guessed.
