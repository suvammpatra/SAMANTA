"""SURFACE: which third-party APIs does a project actually use?

``samanta surface`` reads the project's Python files (it never imports or runs
them), finds every reference to a third-party distribution and names the API
it touches: ``pandas.read_csv``, ``pandas.DataFrame.merge``, ``requests.Session``.

How names are established, statically:

* ``import pandas as pd`` / ``from requests import Session as S`` bind local
  names to dotted paths; attribute chains on them (``pd.io.json.dumps``) name
  the API;
* the result of calling a dependency class is an instance of it; so is a
  parameter or variable annotated with one, ``with X() as x`` when ``X``'s
  ``__enter__`` returns ``self``, a dependency function whose return
  annotation is a dependency class, and ``self.attr`` assigned in a class.
  Method calls on such values name the method (``pandas.DataFrame.merge``);
* ``importlib.import_module("x")``, ``__import__("x")`` and
  ``getattr(obj, "name")`` with constant strings are followed.

Everything else involving a dependency is reported as *unresolved* with its
location and reason (for example a method called on the result of a function
without a return annotation), never guessed. Each named API is then looked
up in a static index of the installed distribution (:mod:`api_index`):
``found``, ``missing`` (the installed version does not define it), or
``unknown`` (the index cannot tell: compiled module, dynamic ``__getattr__``).

Calls recorded in tapes (``--tape``) are merged in as *observed* usage.
Coverage = named references / (named + unresolved) for each dependency.
"""

from __future__ import annotations

import ast
import fnmatch
import os
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.utils import canonicalize_name

from samanta.analyzers.api_index import FOUND, MISSING, UNKNOWN, ApiIndex, Resolution, call_compatibility, installed_source
from samanta.analyzers.dependency import RUNTIME, analyze_project
from samanta.storage.metadata import import_name_index, installed_version

DEFAULT_EXCLUDED_DIRS = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", ".tox", ".nox", "node_modules", "build", "dist", "__pycache__",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".samanta", "site-packages", ".eggs", "htmlcov",
})
MAX_FILE_BYTES = 2_000_000
MAX_LOCATIONS = 20


# ---------------------------------------------------------------------------
# Result model
# ---------------------------------------------------------------------------

@dataclass
class Reference:
    """One place in the project that uses a named dependency API."""

    api: str
    kind: str  # import | attribute | call | base-class | decorator | annotation | exception
    file: str
    line: int
    positional: int = 0
    keywords: tuple[str, ...] = ()
    star_args: bool = False
    via: str | None = None  # how the receiver type was established, for methods

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind, "file": self.file, "line": self.line}
        if self.kind == "call":
            data.update(positional=self.positional, keywords=list(self.keywords), star_args=self.star_args)
        if self.via:
            data["via"] = self.via
        return data


@dataclass
class Unresolved:
    expression: str
    reason: str
    file: str
    line: int

    def to_dict(self) -> dict[str, Any]:
        return {"expression": self.expression, "reason": self.reason, "file": self.file, "line": self.line}


@dataclass
class ApiUsage:
    name: str  # public dotted name as the project uses it
    references: list[Reference] = field(default_factory=list)
    status: str = UNKNOWN  # in the installed distribution: found | missing | unknown | not-checked
    kind: str = "unknown"
    canonical: str | None = None
    reason: str | None = None
    observed: int = 0  # calls recorded in tapes
    signature_problems: list[str] = field(default_factory=list)

    @property
    def static(self) -> bool:
        return bool(self.references)

    def to_dict(self) -> dict[str, Any]:
        keywords = sorted({k for r in self.references if r.kind == "call" for k in r.keywords})
        return {
            "name": self.name,
            "kind": self.kind,
            "status": self.status,
            "canonical": self.canonical,
            "reason": self.reason,
            "static_references": len(self.references),
            "observed_calls": self.observed,
            "keywords": keywords,
            "signature_problems": self.signature_problems,
            "locations": [f"{r.file}:{r.line}" for r in self.references[:MAX_LOCATIONS]],
            "references": [r.to_dict() for r in self.references],
        }


@dataclass
class DependencySurface:
    distribution: str
    import_names: list[str]
    declared: list[dict[str, str]] = field(default_factory=list)  # [{"specifier", "group", "source"}]
    installed_version: str | None = None
    mapping: str = "installed metadata"  # how import names were tied to the distribution
    apis: dict[str, ApiUsage] = field(default_factory=dict)
    unresolved: list[Unresolved] = field(default_factory=list)
    imported_in: set[str] = field(default_factory=set)
    index_note: str | None = None

    @property
    def named_references(self) -> int:
        return sum(len(api.references) for api in self.apis.values())

    @property
    def coverage(self) -> float | None:
        total = self.named_references + len(self.unresolved)
        return None if total == 0 else self.named_references / total

    @property
    def declared_runtime(self) -> bool:
        return any(d["group"] == RUNTIME for d in self.declared)

    def to_dict(self) -> dict[str, Any]:
        coverage = self.coverage
        statuses = {s: sum(1 for a in self.apis.values() if a.status == s) for s in (FOUND, MISSING, UNKNOWN, "not-checked")}
        return {
            "distribution": self.distribution,
            "import_names": self.import_names,
            "declared": self.declared,
            "installed_version": self.installed_version,
            "mapping": self.mapping,
            "files": sorted(self.imported_in),
            "apis": [api.to_dict() for api in sorted(self.apis.values(), key=lambda a: a.name)],
            "api_count": len(self.apis),
            "index_status": statuses,
            "index_note": self.index_note,
            "named_references": self.named_references,
            "unresolved_references": len(self.unresolved),
            "unresolved": [u.to_dict() for u in self.unresolved],
            "coverage": None if coverage is None else round(coverage, 4),
        }


@dataclass
class SurfaceReport:
    project_dir: Path
    project_name: str | None
    files_analyzed: int = 0
    file_errors: list[dict[str, str]] = field(default_factory=list)
    dependencies: dict[str, DependencySurface] = field(default_factory=dict)
    unused_declared: list[dict[str, str]] = field(default_factory=list)
    undeclared: list[str] = field(default_factory=list)
    unmapped_imports: dict[str, list[str]] = field(default_factory=dict)  # import name -> locations
    stdlib_modules: set[str] = field(default_factory=set)
    first_party: set[str] = field(default_factory=set)
    tapes: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def coverage(self) -> float | None:
        named = sum(d.named_references for d in self.dependencies.values())
        unresolved = sum(len(d.unresolved) for d in self.dependencies.values())
        return None if named + unresolved == 0 else named / (named + unresolved)

    def to_dict(self) -> dict[str, Any]:
        from samanta import __version__

        coverage = self.coverage
        return {
            "kind": "surface",
            "samanta_version": __version__,
            "project_dir": str(self.project_dir),
            "project_name": self.project_name,
            "files_analyzed": self.files_analyzed,
            "file_errors": self.file_errors,
            "coverage": None if coverage is None else round(coverage, 4),
            "dependencies": [d.to_dict() for d in sorted(self.dependencies.values(), key=lambda d: d.distribution)],
            "potentially_unused_declared": self.unused_declared,
            "undeclared_imports": self.undeclared,
            "unmapped_imports": [
                {"module": name, "locations": locations[:20], "reason": "no installed distribution provides it and no declared dependency matches its name"}
                for name, locations in sorted(self.unmapped_imports.items())
            ],
            "stdlib_modules": sorted(self.stdlib_modules),
            "first_party_modules": sorted(self.first_party),
            "tapes": self.tapes,
            "notes": self.notes,
        }


# ---------------------------------------------------------------------------
# Values tracked while walking a file
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Ref:
    """A dotted path inside some top-level module (a dependency, stdlib or first-party)."""

    path: str


@dataclass(frozen=True)
class _Instance:
    cls: str  # dotted class path in a dependency
    via: str


@dataclass(frozen=True)
class _Derived:
    """A value computed by a dependency whose type is not known statically.

    ``hops`` counts derivation steps away from the dependency call: only the
    direct use of a dependency's result (hops 0) is reported as an unresolved
    reference; values derived further (items, unpacked elements, results of
    calling unknown methods) are no longer attributed to the dependency, since
    they are as likely to be the project's own objects.
    """

    source: str  # e.g. "pandas.read_csv(...)"
    top: str
    hops: int = 0

    def further(self, source: str) -> _Derived:
        return _Derived(source, self.top, self.hops + 1)


@dataclass(frozen=True)
class _Factory:
    """A callable returned by a dependency (a decorator factory such as ``click.group()``).

    Its return annotation is ``Callable[..., cls]``: calling it, or decorating
    a function with it, gives an instance of ``cls``.
    """

    cls: str
    via: str


_UNKNOWN = None
_STDLIB = frozenset(sys.stdlib_module_names)


# ---------------------------------------------------------------------------
# The analysis
# ---------------------------------------------------------------------------

def analyze_surface(
    project_dir: str | os.PathLike[str],
    *,
    paths: Sequence[str | os.PathLike[str]] = (),
    exclude: Sequence[str] = (),
    tapes: Iterable[Any] = (),
    check_installed: bool = True,
    import_hints: Mapping[str, str] | None = None,
    indexes: Mapping[str, ApiIndex] | None = None,
) -> SurfaceReport:
    """Map the third-party API surface of the project in ``project_dir``.

    ``paths`` limits the analysis to these files/directories (default: the
    whole project); ``exclude`` holds ``fnmatch`` patterns of relative paths
    to skip; ``tapes`` are :class:`~samanta.storage.tape.Tape` objects whose
    recorded calls are merged in as observed usage; ``check_installed``
    looks every API up in the installed distribution's static index.
    ``import_hints`` maps top-level import names to distribution names for
    imports that neither installed metadata nor the declarations explain
    (used by BREAK, which is told the distribution's name). ``indexes``
    supplies the static index to use for some distributions instead of the
    installed one (BREAK passes the index of the baseline release).
    """
    root = Path(project_dir).resolve()
    deps = analyze_project(root)
    report = SurfaceReport(project_dir=root, project_name=deps.project_name)
    report.notes.extend(dependency_file_notes(deps))
    files = list(_discover(root, [Path(p) for p in paths], exclude))
    report.first_party = _first_party_names(root, files)
    mapper = _DependencyMapper(deps, report, import_hints or {})
    supplied = {canonicalize_name(name): index for name, index in (indexes or {}).items()}
    loaded: dict[str, ApiIndex | None] = {}

    def index_for(distribution: str) -> ApiIndex | None:
        if distribution in supplied:
            return supplied[distribution]
        if distribution not in loaded:
            source = installed_source(distribution) if check_installed else None
            loaded[distribution] = ApiIndex(source) if source is not None else None
        return loaded[distribution]

    for path in files:
        relative = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix()
        try:
            data = path.read_bytes()
            if len(data) > MAX_FILE_BYTES:
                raise ValueError(f"larger than {MAX_FILE_BYTES} bytes; skipped")
            tree = ast.parse(data, filename=relative)
        except (OSError, SyntaxError, ValueError, RecursionError, MemoryError) as exc:
            report.file_errors.append({"file": relative, "error": f"{type(exc).__name__}: {exc}"[:300]})
            continue
        report.files_analyzed += 1
        _FileAnalysis(relative, mapper, index_for, report).run(tree)

    if check_installed:
        _check_against_index(report, index_for)
    else:
        for surface in report.dependencies.values():
            surface.index_note = "--no-index: APIs were named but not looked up"
            for api in surface.apis.values():
                api.status = "not-checked"
    merged: set[Any] = set()
    for tape in tapes:
        identity = Path(tape.path).resolve() if getattr(tape, "path", None) else id(tape)
        if identity in merged:  # the same recording twice would double every observed count
            report.notes.append(f"tape {Path(tape.path).name if getattr(tape, 'path', None) else '<in-memory tape>'} was given more than once; counted once")
            continue
        merged.add(identity)
        _merge_tape(tape, mapper, report, index_for if check_installed else None)
    _finish(report, deps)
    return report


DEPENDENCY_FILE_NOTE = "dependency file "


def dependency_file_notes(deps: Any, limit: int = 10) -> list[str]:
    """Problems reading the project's dependency declarations, as report notes (never silently dropped)."""
    notes = [f"{DEPENDENCY_FILE_NOTE}{u.source}: {u.reason}" + ("" if u.text == "<whole file>" else f" ({u.text})") for u in deps.unparsed]
    if len(notes) > limit:
        notes = [*notes[:limit], f"{DEPENDENCY_FILE_NOTE}problems: {len(notes) - limit} more (samanta deps lists all)"]
    return notes


def _discover(root: Path, paths: list[Path], exclude: Sequence[str]) -> Iterator[Path]:
    starts = [p if p.is_absolute() else root / p for p in paths] or [root]
    seen: set[Path] = set()
    for start in starts:
        if start.is_file():
            if start.suffix == ".py" and start not in seen:
                seen.add(start)
                yield start
            continue
        for directory, dirnames, filenames in os.walk(start):
            here = Path(directory)
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in DEFAULT_EXCLUDED_DIRS and not d.startswith(".") and not (here / d / "pyvenv.cfg").exists()
                and not _excluded((here / d).relative_to(root).as_posix() if (here / d).is_relative_to(root) else d, exclude)
            )
            for name in sorted(filenames):
                if not name.endswith(".py"):
                    continue
                path = here / name
                relative = path.relative_to(root).as_posix() if path.is_relative_to(root) else name
                if _excluded(relative, exclude) or path in seen:
                    continue
                seen.add(path)
                yield path


def _excluded(relative: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(relative + "/", pattern) for pattern in patterns)


def _first_party_names(root: Path, files: list[Path]) -> set[str]:
    """Top-level names the project itself provides.

    Modules and packages at the project root (or under ``src/``) always count.
    Sibling scripts in plain directories (``examples/``, ``scripts/``) import
    each other by bare name, so their names count too, unless an installed
    distribution provides the same name (then ``import x`` most likely means
    the dependency).
    """
    names: set[str] = set()
    script_names: set[str] = set()
    for path in files:
        try:
            parts = list(path.relative_to(root).parts)
        except ValueError:
            continue
        if parts and parts[0] == "src" and len(parts) > 1:
            parts = parts[1:]
        first = parts[0][:-3] if parts[0].endswith(".py") else parts[0]
        if first.isidentifier():
            names.add(first)
        if len(parts) > 1 and not (path.parent / "__init__.py").exists():
            stem = parts[-1][:-3]
            if stem.isidentifier():
                script_names.add(stem)
    provided = import_name_index()
    return names | {name for name in script_names if name not in provided}


class _DependencyMapper:
    """Which distribution provides a top-level import name (installed metadata, then declarations)."""

    def __init__(self, deps: Any, report: SurfaceReport, hints: Mapping[str, str]) -> None:
        self.report = report
        self.hints = {top: canonicalize_name(dist) for top, dist in hints.items()}
        self.index = import_name_index()
        self.declared: dict[str, list[dict[str, str]]] = {}
        self.declared_import_guess: dict[str, str] = {}
        for dep in deps.dependencies:
            self.declared.setdefault(dep.name, []).append({"specifier": dep.specifier, "group": dep.group, "source": dep.requirement})
            if not dep.import_names:
                self.declared_import_guess[dep.name.replace("-", "_")] = dep.name
        self._cache: dict[str, str | None] = {}

    def distribution(self, top: str) -> str | None:
        if top in self._cache:
            return self._cache[top]
        dist: str | None = None
        providers = sorted({canonicalize_name(d) for d in self.index.get(top, ())})
        if providers:
            declared = [d for d in providers if d in self.declared]
            dist = (declared or providers)[0]
            mapping = "installed metadata"
            if len(providers) > 1:
                mapping = f"installed metadata ({top} is provided by several distributions: {', '.join(providers)})"
        elif top in self.declared_import_guess:
            dist = self.declared_import_guess[top]
            mapping = "guessed from the declared name (distribution not installed)"
        elif top in self.hints:
            dist = self.hints[top]
            mapping = "named by the caller (distribution neither installed nor declared)"
        else:
            mapping = ""
        if dist is not None:
            surface = self.report.dependencies.get(dist)
            if surface is None:
                surface = self.report.dependencies[dist] = DependencySurface(
                    distribution=dist, import_names=[], declared=self.declared.get(dist, []), installed_version=installed_version(dist), mapping=mapping,
                )
            if top not in surface.import_names:
                surface.import_names.append(top)
        self._cache[top] = dist
        return dist


class _Scope:
    def __init__(self, kind: str) -> None:
        self.kind = kind  # module | function | class
        self.names: dict[str, Any] = {}


class _FileAnalysis:
    def __init__(self, file: str, mapper: _DependencyMapper, index_for: Any, report: SurfaceReport) -> None:
        self.file = file
        self.mapper = mapper
        self.index_for = index_for
        self.report = report
        self.scopes: list[_Scope] = [_Scope("module")]
        self.class_attrs: list[dict[str, Any]] = []  # self.x bindings per enclosing class

    # -- classification ---------------------------------------------------------
    def _dist(self, path: str) -> str | None:
        top = path.split(".")[0]
        if top in self.report.first_party:
            return None
        if top in _STDLIB:
            self.report.stdlib_modules.add(top)
            return None
        return self.mapper.distribution(top)

    def _surface(self, dist: str) -> DependencySurface:
        return self.report.dependencies[dist]

    def _record(self, path: str, kind: str, node: ast.AST, call: ast.Call | None = None, via: str | None = None) -> None:
        dist = self._dist(path)
        if dist is None:
            return
        surface = self._surface(dist)
        surface.imported_in.add(self.file)
        reference = Reference(path, kind, self.file, getattr(node, "lineno", 0), via=via)
        if call is not None:
            reference.positional = sum(1 for a in call.args if not isinstance(a, ast.Starred))
            reference.keywords = tuple(k.arg for k in call.keywords if k.arg is not None)
            reference.star_args = any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords)
        surface.apis.setdefault(path, ApiUsage(path)).references.append(reference)

    def _mark_imported(self, name: str) -> None:
        dist = self._dist(name)
        if dist is not None:
            self._surface(dist).imported_in.add(self.file)

    def _unresolved(self, top: str, node: ast.AST, reason: str) -> None:
        dist = self._dist(top)
        if dist is None:
            return
        try:
            text = ast.unparse(node)
        except Exception:  # unparse of unusual nodes: keep the location only
            text = f"<{type(node).__name__}>"
        surface = self._surface(dist)
        surface.imported_in.add(self.file)
        surface.unresolved.append(Unresolved(text[:200], reason, self.file, getattr(node, "lineno", 0)))

    # -- scopes ---------------------------------------------------------------------
    def _lookup(self, name: str) -> Any:
        for scope in reversed(self.scopes):
            if scope.kind == "class" and scope is not self.scopes[-1]:
                continue  # class bodies are not visible from methods
            if name in scope.names:
                return scope.names[name]
        return _UNKNOWN

    def _bind(self, name: str, value: Any) -> None:
        self.scopes[-1].names[name] = value

    # -- entry ----------------------------------------------------------------------
    def run(self, tree: ast.Module) -> None:
        # Imports anywhere at module level bind names before any function body runs.
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                self._import_bindings(node, record=False)
        self._body(tree.body)

    def _body(self, body: list[ast.stmt]) -> None:
        for stmt in body:
            self._stmt(stmt)

    # -- statements -------------------------------------------------------------------
    def _stmt(self, node: ast.stmt) -> None:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            self._import_bindings(node, record=True)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._function(node)
        elif isinstance(node, ast.ClassDef):
            self._class(node)
        elif isinstance(node, ast.Assign):
            value = self._expr(node.value)
            for target in node.targets:
                self._assign_target(target, value)
        elif isinstance(node, ast.AnnAssign):
            annotated = self._annotation(node.annotation)
            value = self._expr(node.value) if node.value is not None else _UNKNOWN
            self._assign_target(node.target, annotated or value)
        elif isinstance(node, ast.AugAssign):
            self._expr(node.value)
            self._assign_target(node.target, _UNKNOWN)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                value = self._expr(item.context_expr)
                if item.optional_vars is not None:
                    self._assign_target(item.optional_vars, self._entered(value, item.context_expr))
            self._body(node.body)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            iterable = self._expr(node.iter)
            element = iterable.further(f"items of {_short(node.iter)}") if isinstance(iterable, _Derived) else _UNKNOWN
            self._assign_target(node.target, element)
            self._body(node.body)
            self._body(node.orelse)
        elif isinstance(node, ast.Try) or (hasattr(ast, "TryStar") and isinstance(node, ast.TryStar)):
            self._body(node.body)
            for handler in node.handlers:  # type: ignore[attr-defined]
                exc_value = self._exception_type(handler.type) if handler.type is not None else _UNKNOWN
                if handler.name:
                    self._bind(handler.name, exc_value)
                self._body(handler.body)
            self._body(node.orelse)  # type: ignore[attr-defined]
            self._body(node.finalbody)  # type: ignore[attr-defined]
        elif isinstance(node, (ast.If, ast.While)):
            self._expr(node.test)
            self._body(node.body)
            self._body(node.orelse)
        elif isinstance(node, ast.Match):
            self._expr(node.subject)
            for case in node.cases:
                self._body(case.body)
        else:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.expr):
                    self._expr(child)
                elif isinstance(child, ast.stmt):
                    self._stmt(child)

    def _note_unmapped(self, module: str, node: ast.AST) -> None:
        top = module.split(".")[0]
        if top and top not in self.report.first_party and top not in _STDLIB and self.mapper.distribution(top) is None:
            self.report.unmapped_imports.setdefault(top, []).append(f"{self.file}:{getattr(node, 'lineno', 0)}")

    def _import_bindings(self, node: ast.Import | ast.ImportFrom, record: bool) -> None:
        if record and isinstance(node, ast.Import):
            for alias in node.names:
                self._note_unmapped(alias.name, node)
        elif record and not node.level and node.module:
            self._note_unmapped(node.module, node)
        if isinstance(node, ast.Import):
            for alias in node.names:
                if record and "." in alias.name:
                    self._record(alias.name, "import", node)  # a submodule can be missing from some versions
                elif record:
                    self._mark_imported(alias.name)  # the top-level package itself is not an API use
                if alias.asname:
                    self._bind(alias.asname, _Ref(alias.name))
                else:
                    top = alias.name.split(".")[0]
                    self._bind(top, _Ref(top))
            return
        if node.level:  # relative import: first-party
            for alias in node.names:
                if alias.name != "*":
                    self._bind(alias.asname or alias.name, _UNKNOWN)
            return
        module = node.module or ""
        for alias in node.names:
            if alias.name == "*":
                if record:
                    self._unresolved(module, node, f"'from {module} import *' binds names that static analysis cannot list")
                continue
            path = f"{module}.{alias.name}"
            if record:
                self._record(path, "import", node)
            self._bind(alias.asname or alias.name, _Ref(path))

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        decorators = [(self._expr(decorator, kind="decorator"), decorator) for decorator in node.decorator_list]
        args = node.args
        all_args = [*args.posonlyargs, *args.args, *args.kwonlyargs] + [a for a in (args.vararg, args.kwarg) if a is not None]
        annotations = {arg.arg: self._annotation(arg.annotation) if arg.annotation is not None else _UNKNOWN for arg in all_args}
        for default in [*args.defaults, *(d for d in args.kw_defaults if d is not None)]:
            self._expr(default)
        if node.returns is not None:
            self._annotation(node.returns)
        self.scopes.append(_Scope("function"))
        for name, value in annotations.items():
            self._bind(name, value)
        self._body(node.body)
        self.scopes.pop()
        # ``def f`` binds f to the project's function, or to what its decorators turn it into (innermost first).
        value: Any = _UNKNOWN
        for decorator_value, decorator in reversed(decorators):
            value = self._decorated(decorator_value, decorator, value)
        self._bind(node.name, value)

    def _decorated(self, decorator: Any, node: ast.expr, inner: Any) -> Any:
        """Value of ``@decorator`` applied to ``inner``: the decorator's result, as far as its annotations tell."""
        source = f"@{_short(node)}"
        if isinstance(decorator, _Factory):
            return _Instance(decorator.cls, f"{source} ({decorator.via})")
        if isinstance(decorator, _Ref):
            dist = self._dist(decorator.path)
            return self._call_result(decorator.path, dist, source) if dist else inner
        if isinstance(decorator, _Member):
            dist = self._dist(decorator.cls)
            name = f"{decorator.cls}.{decorator.name}"
            return self._call_result(name, dist, source) if dist else inner
        if isinstance(decorator, _Instance):
            return _Derived(source, decorator.cls.split(".")[0])  # calling an instance: __call__'s result is not tracked
        if isinstance(decorator, _Derived):
            return _Derived(source, decorator.top, decorator.hops)
        return inner

    def _class(self, node: ast.ClassDef) -> None:
        for decorator in node.decorator_list:
            self._expr(decorator, kind="decorator")
        for base in node.bases:
            self._expr(base, kind="base-class")
        for keyword in node.keywords:
            self._expr(keyword.value)
        self.scopes.append(_Scope("class"))
        self.class_attrs.append({})  # self.<attr> bindings, filled as methods are walked in order
        self._body(node.body)
        self.class_attrs.pop()
        self.scopes.pop()

    def _assign_target(self, target: ast.expr, value: Any) -> None:
        if isinstance(target, ast.Name):
            self._bind(target.id, value)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                inner = element.value if isinstance(element, ast.Starred) else element
                derived = value.further(f"unpacked from {value.source}") if isinstance(value, _Derived) else _UNKNOWN
                self._assign_target(inner, derived)
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self" and self.class_attrs:
            self.class_attrs[-1][target.attr] = value
        else:
            self._expr(target)

    def _entered(self, value: Any, node: ast.expr) -> Any:
        """Value bound by ``with <value> as x``."""
        if isinstance(value, _Instance):
            dist = self._dist(value.cls)
            index = self.index_for(dist) if dist else None
            if index is not None:
                resolution = index.resolve(value.cls)
                if resolution.status == FOUND and resolution.symbol is not None and resolution.symbol.enter_returns_self:
                    return _Instance(value.cls, f"with {value.cls}(...) as ...")
                enter = index.resolve(f"{value.cls}.__enter__")
                returned = index.return_type(enter) if enter.status == FOUND else None
                if returned:
                    return _Instance(returned, f"{value.cls}.__enter__ return annotation")
            return _Derived(f"{value.cls}.__enter__()", value.cls.split(".")[0])
        if isinstance(value, _Derived):
            return value.further(f"context of {value.source}")
        return _UNKNOWN

    def _exception_type(self, node: ast.expr) -> Any:
        value = self._expr(node, kind="exception")
        if isinstance(value, _Ref) and self._dist(value.path):
            return _Instance(value.path, "except clause")
        return _UNKNOWN

    def _annotation(self, node: ast.expr | None) -> Any:
        if node is None:
            return _UNKNOWN
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return _UNKNOWN
        value = self._expr(node, kind="annotation")
        if isinstance(value, _Ref) and self._dist(value.path):
            return _Instance(value.path, "type annotation")
        return _UNKNOWN

    # -- expressions -------------------------------------------------------------------
    def _expr(self, node: ast.expr | None, kind: str = "attribute") -> Any:
        if node is None:
            return _UNKNOWN
        if isinstance(node, (ast.Name, ast.Attribute)):
            value = self._chain(node)
            self._note(node, value, kind)
            return value
        if isinstance(node, ast.Call):
            return self._call(node)
        if isinstance(node, ast.Await):
            return self._expr(node.value)
        if isinstance(node, (ast.Lambda,)):
            self.scopes.append(_Scope("function"))
            self._expr(node.body)
            self.scopes.pop()
            return _UNKNOWN
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            self.scopes.append(_Scope("function"))
            for generator in node.generators:
                iterable = self._expr(generator.iter)
                element = iterable.further(f"items of {_short(generator.iter)}") if isinstance(iterable, _Derived) else _UNKNOWN
                self._assign_target(generator.target, element)
                for condition in generator.ifs:
                    self._expr(condition)
            for part in ([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]):
                self._expr(part)
            self.scopes.pop()
            return _UNKNOWN
        if isinstance(node, ast.Subscript):
            base = self._expr(node.value)
            self._expr(node.slice)
            if isinstance(base, _Derived):
                return base.further(f"{_short(node.value)}[...]")
            return _UNKNOWN
        if isinstance(node, ast.NamedExpr):
            value = self._expr(node.value)
            self._bind(node.target.id, value)
            return value
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                self._expr(child)
            elif isinstance(child, ast.keyword):
                self._expr(child.value)
            elif isinstance(child, ast.comprehension):
                self._expr(child.iter)
        return _UNKNOWN

    def _chain(self, node: ast.expr) -> Any:
        """Value of a Name/Attribute chain, without recording it (the caller records the whole chain once)."""
        if isinstance(node, ast.Name):
            return self._lookup(node.id)
        assert isinstance(node, ast.Attribute)
        if isinstance(node.value, ast.Name) and node.value.id == "self" and self.class_attrs and node.attr in self.class_attrs[-1]:
            return self.class_attrs[-1][node.attr]
        if isinstance(node.value, (ast.Name, ast.Attribute)):
            base = self._chain(node.value)
        else:
            base = self._expr(node.value)
        return self._attribute(base, node.attr, node)

    def _attribute(self, base: Any, attr: str, node: ast.AST) -> Any:
        if isinstance(base, _Ref):
            return _Ref(f"{base.path}.{attr}")
        if isinstance(base, _Instance):
            return _Member(base.cls, attr, base.via)
        if isinstance(base, _Member):
            # ``obj.member.attr``: the member access is an API use; its type comes from its annotation.
            self._record(f"{base.cls}.{base.name}", "attribute", node, via=base.via)
            return self._attribute(self._member_value(base), attr, node)
        if isinstance(base, _Derived):
            return _DerivedAttr(base, attr) if base.hops == 0 else _UNKNOWN
        if isinstance(base, _DerivedAttr):
            return _DerivedAttr(base.base, f"{base.attr}.{attr}")
        return _UNKNOWN

    def _member_value(self, member: _Member) -> Any:
        """Value of ``instance.member``: an instance when the member's annotation names a dependency class."""
        name = f"{member.cls}.{member.name}"
        top = member.cls.split(".")[0]
        dist = self._dist(member.cls)
        index = self.index_for(dist) if dist else None
        if index is not None:
            resolution = index.resolve(name)
            if resolution.status == FOUND and resolution.symbol is not None and resolution.symbol.kind in ("property", "variable"):
                returned = index.return_type(resolution)
                if returned:
                    return _Instance(returned, f"annotation of {name}")
        return _Derived(name, top)

    def _note(self, node: ast.AST, value: Any, kind: str) -> None:
        if isinstance(value, _Ref):
            if isinstance(node, ast.Name) and "." not in value.path:
                return  # a bare module alias (``pd``) is not an API use by itself
            self._record(value.path, kind, node)
        elif isinstance(value, _Member):
            self._record(f"{value.cls}.{value.name}", kind, node, via=value.via)
        elif isinstance(value, _DerivedAttr):
            self._unresolved(
                value.base.top, node, f"attribute {value.attr!r} of {value.base.source}, whose type is not known statically"
            )

    def _call(self, node: ast.Call) -> Any:
        func = node.func
        special = self._special_call(node)
        if special is not None:
            return special
        if isinstance(func, (ast.Name, ast.Attribute)):
            target = self._chain(func)
        else:
            target = self._expr(func)
        for arg in node.args:
            self._expr(arg.value if isinstance(arg, ast.Starred) else arg)
        for keyword in node.keywords:
            self._expr(keyword.value)
        if isinstance(target, _Ref):
            dist = self._dist(target.path)
            if dist is None:
                return _UNKNOWN
            self._record(target.path, "call", node, call=node)
            return self._call_result(target.path, dist, f"{target.path}(...)")
        if isinstance(target, _Member):
            name = f"{target.cls}.{target.name}"
            self._record(name, "call", node, call=node, via=target.via)
            dist = self._dist(target.cls)
            return self._call_result(name, dist, f"{name}(...)") if dist else _UNKNOWN
        if isinstance(target, _DerivedAttr):
            self._unresolved(
                target.base.top, node, f"call of {target.attr!r} on {target.base.source}, whose type is not known statically"
            )
            return target.base.further(_short(node))
        if isinstance(target, _Derived):
            return target.further(_short(node))
        if isinstance(target, _Factory):
            return _Instance(target.cls, f"{_short(node)} ({target.via})")
        return _UNKNOWN

    def _call_result(self, path: str, dist: str, source: str) -> Any:
        index = self.index_for(dist)
        top = path.split(".")[0]
        if index is None:
            return _Derived(source, top)
        resolution = index.resolve(path)
        if resolution.status != FOUND or resolution.symbol is None:
            return _Derived(source, top)
        if resolution.symbol.kind == "class":
            return _Instance(path, f"{path}(...) constructs it")
        if resolution.symbol.kind == "function":
            returned = index.return_type(resolution)
            if returned:
                return _Instance(returned, f"return annotation of {path}")
            produced = index.callable_return_type(resolution)
            if produced:
                return _Factory(produced, f"return annotation of {path}")
        return _Derived(source, top)

    def _special_call(self, node: ast.Call) -> Any:
        func = node.func
        name = None
        if isinstance(func, ast.Name) and func.id in ("__import__", "getattr") and self._lookup(func.id) is _UNKNOWN:
            name = func.id
        elif isinstance(func, ast.Name) and self._lookup(func.id) == _Ref("importlib.import_module"):
            name = "import_module"
        elif (
            isinstance(func, ast.Attribute) and func.attr == "import_module" and isinstance(func.value, ast.Name)
            and self._lookup(func.value.id) == _Ref("importlib")
        ):
            name = "import_module"
        if name is None:
            return None
        args = node.args
        constant = args[1] if name == "getattr" and len(args) >= 2 else (args[0] if args and name != "getattr" else None)
        if name == "getattr":
            if len(args) < 2:
                return None
            base = self._expr(args[0])
            for extra in args[2:]:
                self._expr(extra)
            if isinstance(constant, ast.Constant) and isinstance(constant.value, str) and constant.value.isidentifier():
                value = self._attribute(base, constant.value, node)
                self._note(node, value, "attribute")
                return value
            self._expr(constant)
            top = base.path.split(".")[0] if isinstance(base, _Ref) else base.cls.split(".")[0] if isinstance(base, (_Instance, _Member)) else base.top if isinstance(base, _Derived) else None
            if top:
                self._unresolved(top, node, "getattr() with a non-constant name")
            return _UNKNOWN
        # __import__ / importlib.import_module
        for arg in args[1:]:
            self._expr(arg)
        for keyword in node.keywords:
            self._expr(keyword.value)
        if isinstance(constant, ast.Constant) and isinstance(constant.value, str) and all(p.isidentifier() for p in constant.value.split(".")):
            self._record(constant.value, "import", node)
            return _Ref(constant.value if name == "import_module" else constant.value.split(".")[0])
        self._expr(constant)
        note = f"{self.file}:{node.lineno}: dynamic import with a non-constant module name; not analysed"
        if note not in self.report.notes:
            self.report.notes.append(note)
        return _UNKNOWN


@dataclass(frozen=True)
class _Member:
    cls: str
    name: str
    via: str


@dataclass(frozen=True)
class _DerivedAttr:
    base: _Derived
    attr: str


def _short(node: ast.AST) -> str:
    try:
        text = ast.unparse(node)
    except Exception:
        return f"<{type(node).__name__}>"
    return text if len(text) <= 60 else text[:57] + "..."


# ---------------------------------------------------------------------------
# Tapes, index checks, totals
# ---------------------------------------------------------------------------

def _merge_tape(tape: Any, mapper: _DependencyMapper, report: SurfaceReport, index_for: Any) -> None:
    """Count recorded calls as observed usage, matched to static APIs by their defining-module name."""
    label = str(tape.path or "<in-memory tape>")
    report.tapes.append(label)
    dropped = tape.metadata.get("dropped_calls") if isinstance(tape.metadata, dict) else None
    if isinstance(dropped, int) and not isinstance(dropped, bool) and dropped > 0:
        report.notes.append(
            f"tape {Path(label).name}: {dropped} call(s) were not recorded (max_calls limit); observed counts from it are lower bounds "
            "and an API it did not record may still have run"
        )
    unfinished = sum(1 for c in tape.calls if isinstance(c.get("outcome"), dict) and c["outcome"].get("status") == "incomplete")
    if unfinished:
        report.notes.append(f"tape {Path(label).name}: {unfinished} call(s) were still running when recording stopped; they count as observed")
    for call in tape.calls:
        target = call.get("target")
        if not isinstance(target, str) or ":" not in target:
            continue
        module, _, qualname = target.partition(":")
        if "<" in qualname or not module:
            continue
        name = f"{module}.{qualname}"
        if name.endswith(".__init__"):
            name = name[: -len(".__init__")]
        dist = mapper.distribution(module.split(".")[0])
        if dist is None:
            continue
        surface = report.dependencies[dist]
        api = next((a for a in surface.apis.values() if a.canonical == name or a.name == name), None)
        if api is None:
            api = surface.apis[name] = ApiUsage(name, canonical=name, status="not-checked")
            index = index_for(dist) if index_for is not None else None
            if index is not None:
                _apply(api, index.resolve(name))
                if api.status == MISSING:  # it ran, so it exists: provided dynamically
                    api.status, api.reason = UNKNOWN, "observed at run time but not found statically (created dynamically?)"
        api.observed += 1


def _check_against_index(report: SurfaceReport, index_for: Any) -> None:
    for dist, surface in report.dependencies.items():
        index = index_for(dist)
        if index is None:
            surface.index_note = "not installed here: APIs were named but not checked" if surface.installed_version is None else "installed files are not listed (no RECORD): APIs not checked"
            for api in surface.apis.values():
                api.status = "not-checked"
            continue
        for api in surface.apis.values():
            resolution = index.resolve(api.name)
            _apply(api, resolution)
            for reference in api.references:
                if reference.kind != "call" or resolution.symbol is None:
                    continue
                problem = _signature_problem(index, resolution, reference)
                if problem and problem not in api.signature_problems:
                    api.signature_problems.append(problem)
        if index.parse_errors:
            surface.index_note = f"{len(index.parse_errors)} module(s) of the installed distribution could not be parsed"


def _apply(api: ApiUsage, resolution: Resolution) -> None:
    api.status = resolution.status
    api.reason = resolution.reason
    api.canonical = resolution.canonical or api.canonical
    api.kind = resolution.kind if resolution.status == FOUND else api.kind


def _signature_problem(index: ApiIndex, resolution: Resolution, reference: Reference) -> str | None:
    fits, reason = call_compatibility(index, resolution, reference.positional, reference.keywords, reference.star_args)
    if fits is False:
        return f"{reference.file}:{reference.line}: {reason} in the installed version"
    return None


def _finish(report: SurfaceReport, deps: Any) -> None:
    used = {dist for dist, s in report.dependencies.items() if s.named_references or s.unresolved or s.imported_in}
    seen_declared: set[str] = set()
    for dep in deps.dependencies:
        if dep.name in seen_declared:
            continue
        seen_declared.add(dep.name)
        if dep.name not in used and dep.group == RUNTIME:
            reason = "no import of it was found in the analysed files"
            if dep.installed_version is None:
                reason += " (not installed, so its import names are unknown)"
            report.unused_declared.append({"distribution": dep.name, "group": dep.group, "reason": reason})
    declared_names = {d.name for d in deps.dependencies}
    report.undeclared = sorted(d for d in used if d not in declared_names)
    for dist in list(report.dependencies):
        if not report.dependencies[dist].imported_in and not any(a.observed for a in report.dependencies[dist].apis.values()):
            del report.dependencies[dist]
    if report.unused_declared:
        report.notes.append(
            "'potentially unused' means no import was found statically: plugins, CLI tools, optional backends and "
            "packages imported by name at run time can still be needed"
        )
