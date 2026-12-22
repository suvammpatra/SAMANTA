# SURFACE: which third-party APIs does the project use?

`samanta surface` reads your project's Python files and lists, per
dependency, every API your code names, such as `requests.Session.get`,
`pandas.DataFrame.merge` or `packaging.version.Version`. Each entry comes with
its file:line locations and whether the installed version actually provides
it. It is static analysis: it never imports or runs your code or the
dependency's code.

```console
$ cd examples/basic_recording
$ samanta surface
SAMANTA surface: basic_recording (/home/you/SAMANTA/examples/basic_recording)
Files analysed: 1
Coverage: 100.0% of references to dependencies were resolved to a named API

packaging 26.4  declared: NOT DECLARED
  APIs: 7 (7 found, 0 missing, 0 unknown in the installed version); coverage 100.0%
    API                                         kind      static  observed  first use
----------------------------------------------  --------  ------  --------  ---------
    packaging.specifiers.SpecifierSet           class     2 refs            app.py:6
    packaging.specifiers.SpecifierSet.contains  method    1 refs            app.py:18
    packaging.utils.canonicalize_name           function  2 refs            app.py:7
    packaging.version.InvalidVersion            class     2 refs            app.py:8
    packaging.version.Version                   class     3 refs            app.py:8
    packaging.version.Version.release           property  1 refs            app.py:18
    packaging.version.parse                     function  2 refs            app.py:8

Imported but not declared as dependencies: packaging
```

## Usage

```console
samanta surface                         # the whole project (the directory with samanta.toml / pyproject.toml)
samanta surface src/                    # only these files or directories
samanta surface --exclude "tests/*"     # skip paths (fnmatch on the path relative to the project; repeatable)
samanta surface -d requests             # only this dependency (repeatable)
samanta surface --tape run1             # also count calls recorded in a tape as observed usage
samanta surface --format json           # machine-readable report on stdout
samanta surface --output surface.json   # also write the JSON report to a file
samanta surface --no-index              # name APIs without looking them up in the installed packages
samanta surface -v                      # every location and every unresolved reference
```

Directories that never contain project code are skipped: `.git`, `.venv`,
`venv`, `.tox`, `.nox`, `node_modules`, `build`, `dist`, `__pycache__`, tool
caches, `.samanta`, `site-packages`. Add your own with `analysis_exclude` in
the configuration ([configuration.md](configuration.md)).

The exit code is 0 unless the command itself fails (2 for usage errors).
SURFACE reports facts and does not gate anything. FLOOR is the gate.

## How names are established

| Your code | API named |
| --- | --- |
| `import pandas as pd; pd.read_csv(...)` | `pandas.read_csv` |
| `from requests import Session as S; S()` | `requests.Session` |
| `import a.b.c; a.b.c.f()` | the module `a.b.c`, and `a.b.c.f` |
| `pd.io.json.dumps(...)` (attribute chain) | `pandas.io.json.dumps` |
| `df = pd.DataFrame(); df.merge(...)` | `pandas.DataFrame.merge` (the result of calling a class is an instance of it) |
| `def f(df: pd.DataFrame): df.merge(...)` | `pandas.DataFrame.merge` (parameter annotations) |
| `x = lib.load(...)` where `load` is annotated `-> Frame` | methods on `x` resolve on `lib.Frame` |
| `with Session() as s: s.get(...)` | `Session.get` when `Session.__enter__` returns `self` |
| `self.client = lib.Client()` in a class, then `self.client.send()` | `lib.Client.send` |
| `obj.attr.method()` where `attr`'s type is known from an annotation or `self.attr = Cls(...)` in the library | `Cls.method` |
| `importlib.import_module("lib.sub")`, `__import__("lib")`, `getattr(lib, "name")` with constant strings | followed |
| `class Mine(lib.Base)`, `@lib.decorator`, `except lib.Error`, annotations | named, with their kind |
| `@lib.group() def cli(): ...` then `cli.command()` | `lib.Group.command` when `group` is annotated `-> Callable[..., Group]` (the decorated name is what the decorator returns, innermost decorator first). With 2.0 |

Names follow Python's scoping rules: a parameter or local variable that
shadows an imported module is not the module, and a class body's names are
not visible inside its methods. Imports inside functions, `try`/`except
ImportError` blocks and `if TYPE_CHECKING:` blocks count. Relative imports
and modules in the project itself are first-party and are never reported.

**What is not guessed.** When a value's type cannot be established
statically, uses of it are reported as **unresolved**, with the file, the
line, the expression and the reason. Examples are the result of a function
without a return annotation, an item of a list returned by a library, a
`getattr` with a computed name, or an import with a non-constant module
name. Only the direct use of a dependency's result is counted as an
unresolved reference to that dependency. Values derived further from it are
dropped, because they are as likely to be your own objects.

A function decorated by a dependency whose result type has no usable
annotation is such a direct result. With 2.0, `name.attr` on it is reported
as unresolved (reason: "... of @lib.deco(), whose type is not known
statically"); before 2.0 it was silently dropped. A decorator from the
standard library or the project leaves the name as the project's own
function.

**Coverage** per dependency (and overall) is *named references / (named +
unresolved references)*. 100% means every use SAMANTA saw was resolved to a
name, not that every possible runtime use was seen.

## Checking names against the installed distribution

Each named API is looked up in a static index of the installed version. The
index reads the distribution's own files, listed in its `RECORD`, with `ast`
and never imports them:

* **found**: defined there. Re-exports are followed to the defining module
  (`canonical`), and so are class inheritance and `from x import *` with
  `__all__`. As in Python, a name a package binds in its `__init__` wins
  over a submodule of the same name: after `from pkg.render import render`,
  `pkg.render` is the function, not the module (2.0). The result includes the API's kind (function, class, method,
  property, variable, module).
* **missing**: the installed version does not define it. This is often a
  typo, an API removed in this version, or a name created at run time.
* **unknown**: the index cannot tell. Causes include a compiled module
  without a `.pyi` stub, a module with `__getattr__`, a class whose base
  comes from another distribution, or a name assigned through a decorator.
* **not-checked**: the distribution is not installed, or has no `RECORD`.

For calls, the positional count and keyword names are checked against the
signature (including `@overload`s). A call that cannot bind is reported
under the API as a `signature_problems` entry. Functions whose decorators may
change their signature are not checked.

## Distribution names and import names

`import yaml` belongs to the distribution `PyYAML`. The mapping comes from
the installed packages' metadata (`importlib.metadata.packages_distributions`).
For a declared dependency that is not installed, the import name is guessed
from the distribution name, and the report says so (`mapping`). An import
that matches neither is listed under `unmapped_imports`, with its locations.

The report also lists:

* **Imported but not declared**: imports of installed third-party
  distributions that your `pyproject.toml` / requirements files do not
  declare.
* **Declared but no import found (potentially unused)**: runtime
  dependencies with no import in the analysed files. "Potentially" because
  a dependency can be used without being imported by name: plugins, entry
  points, `-m` tools, or packages imported only by other dependencies.

## Observed usage from tapes

`--tape NAME` merges recorded calls into the report as **observed** usage:
`observed_calls` counts how often each API ran during the recording. Calls
are matched to static entries by their defining-module name. An API that
was only observed (for example, called through a variable SAMANTA could not
type) is added with `static_references: 0`. So the JSON distinguishes:

* `static_references > 0`: named in the source;
* `observed_calls > 0`: actually ran under the recording;
* `unresolved`: dependency uses that could not be named;
* `potentially_unused_declared`: declared, never imported.

Since 2.0:
- The same tape given twice (same file, or the same in-memory tape) is
  merged once, with a note.
- A tape that stopped at its `max_calls` limit (`dropped_calls` in its
  metadata) gets a note: its observed counts are lower bounds.
- Calls still running when recording stopped are counted, also with a
  note.

## JSON report

`samanta surface --format json` prints one object with `"kind": "surface"`:

```json
{
  "kind": "surface",
  "samanta_version": "1.0.0",
  "project_dir": "...", "project_name": "...",
  "files_analyzed": 35, "file_errors": [{"file": "bad.py", "error": "SyntaxError: ..."}],
  "coverage": 0.93,
  "dependencies": [{
    "distribution": "packaging", "import_names": ["packaging"], "installed_version": "26.4",
    "declared": [{"specifier": ">=23.0", "group": "runtime", "source": "packaging>=23.0"}],
    "mapping": "installed metadata",
    "api_count": 14, "index_status": {"found": 14, "missing": 0, "unknown": 0, "not-checked": 0},
    "coverage": 1.0, "unresolved_references": 0, "index_note": null,
    "apis": [{
      "name": "packaging.version.Version", "kind": "class", "status": "found",
      "canonical": "packaging.version.Version", "reason": null,
      "static_references": 10, "observed_calls": 0,
      "locations": ["samanta/x.py:12"], "keywords": [], "via": [], "signature_problems": []
    }],
    "unresolved": [{"expression": "...", "reason": "...", "file": "...", "line": 3}]
  }],
  "potentially_unused_declared": [], "undeclared_imports": [], "unmapped_imports": [],
  "stdlib_modules": ["json", "os"], "first_party_modules": ["samanta"],
  "tapes": [], "notes": []
}
```

## Python API

```python
from samanta.analyzers.api_surface import analyze_surface   # also: samanta.analyze_surface

report = analyze_surface(".", exclude=["tests/*"], tapes=[samanta.load_tape("run")])
for name, dependency in report.dependencies.items():
    print(name, dependency.coverage, sorted(dependency.apis))
data = report.to_dict()
```

## Limitations

* Static analysis cannot follow every dynamic expression. Typical misses are
  values passed through containers, results of unannotated functions, names
  built at run time, `eval`, monkey-patching, and plugins loaded by entry
  points. These show up as unresolved references, notes, or nothing at all
  when the dependency is not visible in the expression. Use `--tape` to add
  what actually ran.
* Receiver types come from the *installed* version's annotations. An
  unannotated library gives fewer resolved method calls.
* Conditional definitions count as defined: both branches of an `if`/`try`
  in the library's source are treated as present.
* Only `.py` files are analysed. Notebooks, templates and code in strings
  are not.
* The index reads the installed distribution's `RECORD`. Editable installs
  and distributions without `RECORD` report `not-checked`.
