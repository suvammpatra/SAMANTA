"""Static API index of a Python distribution: what names exist, and their signatures.

Shared by SURFACE (resolving the names a project uses against the installed
dependency) and FLOOR (checking the same names against historical releases).

Everything here is *static*: source files (``.py``, and ``.pyi`` stubs, which
win when both exist) are parsed with :mod:`ast`; no module is imported and no
code of the analysed package runs. Consequences, reported rather than hidden:

* names created at run time (``globals()[...] = ...``, ``setattr`` on
  modules, metaclass magic, ``__getattr__`` on modules) cannot be listed; a
  module with a module-level ``__getattr__`` answers ``unknown``, never
  ``missing``, for names it does not define;
* compiled extension modules without a ``.pyi`` stub are *opaque*: their
  contents are unknown;
* names defined under ``if``/``try`` are treated as defined (both branches);
* a function's signature is reported as uncertain when it is decorated with
  something other than the well-known signature-preserving decorators.

A :class:`ModuleSource` provides file texts (an installed distribution, or an
archive read by :mod:`samanta.analyzers.releases`). Modules are parsed lazily,
so indexing a large package costs only the modules actually consulted.
"""

from __future__ import annotations

import ast
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FOUND = "found"
MISSING = "missing"
UNKNOWN = "unknown"

# Parsing limits: generated sources can be huge, hostile ones deeply nested.
MAX_SOURCE_BYTES = 5_000_000
_MAX_ALIAS_HOPS = 25
_MAX_BASE_DEPTH = 12

# Decorators that keep the decorated function's signature (or are understood).
_TRANSPARENT_DECORATORS = {
    "property", "staticmethod", "classmethod", "abstractmethod", "abc.abstractmethod", "overload", "typing.overload",
    "functools.cache", "functools.lru_cache", "cache", "lru_cache", "functools.cached_property", "cached_property",
    "override", "typing.override", "typing_extensions.override", "final", "typing.final", "deprecated",
    "typing_extensions.deprecated", "warnings.deprecated", "functools.wraps", "wraps",
}
_PROPERTY_DECORATORS = {"property", "functools.cached_property", "cached_property"}
_DEPRECATED_DECORATORS = {"deprecated", "typing_extensions.deprecated", "warnings.deprecated"}
_DEPRECATION_CATEGORIES = {"DeprecationWarning", "PendingDeprecationWarning", "FutureWarning"}
MAX_DEFAULT_TEXT = 200


# ---------------------------------------------------------------------------
# Symbols
# ---------------------------------------------------------------------------

@dataclass
class Param:
    name: str
    kind: str  # "positional-only" | "positional" | "var-positional" | "keyword-only" | "var-keyword"
    has_default: bool
    default: str | None = None  # source text of the default (ast.unparse, truncated), when there is one

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "kind": self.kind, "default": self.has_default}
        if self.default is not None:
            data["default_text"] = self.default
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Param:
        text = data.get("default_text")
        return cls(data["name"], data["kind"], bool(data["default"]), text if isinstance(text, str) else None)


@dataclass
class Symbol:
    """One name in a module or class namespace."""

    kind: str  # "function" | "class" | "alias" | "variable" | "property" | "module"
    line: int = 0
    target: str | None = None  # alias: dotted name it refers to
    params: list[Param] | None = None  # functions: None = unknown signature
    signature_uncertain: bool = False
    is_async: bool = False
    method_kind: str | None = None  # "staticmethod" | "classmethod" | None
    returns: str | None = None  # dotted name of the return annotation, as written (resolved by the index)
    returns_callable: str | None = None  # X of a ``Callable[..., X]`` return annotation (decorator factories), as written
    bases: list[str] = field(default_factory=list)
    members: dict[str, Symbol] = field(default_factory=dict)
    enter_returns_self: bool = False
    overloads: list[list[Param]] = field(default_factory=list)
    deprecated: str | None = None  # how deprecation was declared, e.g. "@deprecated: use g()"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind, "line": self.line}
        if self.target is not None:
            data["target"] = self.target
        if self.params is not None:
            data["params"] = [p.to_dict() for p in self.params]
        if self.signature_uncertain:
            data["signature_uncertain"] = True
        if self.is_async:
            data["async"] = True
        if self.method_kind:
            data["method_kind"] = self.method_kind
        if self.returns:
            data["returns"] = self.returns
        if self.returns_callable:
            data["returns_callable"] = self.returns_callable
        if self.bases:
            data["bases"] = self.bases
        if self.members:
            data["members"] = {name: member.to_dict() for name, member in self.members.items()}
        if self.enter_returns_self:
            data["enter_returns_self"] = True
        if self.overloads:
            data["overloads"] = [[p.to_dict() for p in ps] for ps in self.overloads]
        if self.deprecated is not None:
            data["deprecated"] = self.deprecated
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Symbol:
        return cls(
            kind=data["kind"],
            line=int(data.get("line", 0)),
            target=data.get("target"),
            params=[Param.from_dict(p) for p in data["params"]] if "params" in data else None,
            signature_uncertain=bool(data.get("signature_uncertain")),
            is_async=bool(data.get("async")),
            method_kind=data.get("method_kind"),
            returns=data.get("returns"),
            returns_callable=data["returns_callable"] if isinstance(data.get("returns_callable"), str) else None,
            bases=list(data.get("bases", [])),
            members={name: cls.from_dict(m) for name, m in data.get("members", {}).items()},
            enter_returns_self=bool(data.get("enter_returns_self")),
            overloads=[[Param.from_dict(p) for p in ps] for ps in data.get("overloads", [])],
            deprecated=data["deprecated"] if isinstance(data.get("deprecated"), str) else None,
        )


@dataclass
class ModuleInfo:
    name: str
    is_package: bool
    names: dict[str, Symbol] = field(default_factory=dict)
    all_names: list[str] | None = None
    star_imports: list[str] = field(default_factory=list)
    dynamic: bool = False  # defines a module-level __getattr__
    stub: bool = False
    error: str | None = None  # source could not be parsed

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "is_package": self.is_package,
            "names": {name: symbol.to_dict() for name, symbol in self.names.items()},
            "all": self.all_names,
            "star_imports": self.star_imports,
            "dynamic": self.dynamic,
            "stub": self.stub,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModuleInfo:
        return cls(
            name=data["name"],
            is_package=bool(data["is_package"]),
            names={name: Symbol.from_dict(s) for name, s in data["names"].items()},
            all_names=data.get("all"),
            star_imports=list(data.get("star_imports", [])),
            dynamic=bool(data.get("dynamic")),
            stub=bool(data.get("stub")),
            error=data.get("error"),
        )


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------

class ModuleSource:
    """Provides module source texts by module name.

    ``modules``: module name -> (relative file path of the .py, relative path of the .pyi or None)
    ``opaque``: modules present only as compiled extensions (no source, no stub)
    ``read(path)``: the text of a relative path
    """

    def __init__(self, modules: dict[str, tuple[str | None, str | None]], opaque: Iterable[str], read: Callable[[str], bytes], label: str) -> None:
        self.modules = modules
        self.opaque = set(opaque)
        self._read = read
        self.label = label

    def read(self, path: str) -> bytes:
        return self._read(path)

    @classmethod
    def from_paths(cls, paths: Iterable[str], read: Callable[[str], bytes], label: str, roots: Iterable[str] = ()) -> ModuleSource:
        """Build from relative file paths (wheel members, RECORD entries, sdist members after stripping a prefix)."""
        modules: dict[str, list[str | None]] = {}
        opaque: set[str] = set()
        wanted = set(roots)
        for path in paths:
            normalized = path.replace("\\", "/")
            parts = normalized.split("/")
            if not parts or ".." in parts or normalized.startswith("/"):
                continue
            if any(part.endswith((".dist-info", ".egg-info", ".data")) or part == "__pycache__" for part in parts[:-1]):
                continue
            filename = parts[-1]
            stem, dot, extension = filename.rpartition(".")
            if not dot:
                continue
            if extension in ("py", "pyi"):
                module_parts = parts[:-1] + ([] if stem == "__init__" else [stem])
            elif extension in ("so", "pyd"):
                module_parts = parts[:-1] + [stem.split(".")[0]]  # mod.cpython-312-x86_64-linux-gnu.so
            else:
                continue
            if not module_parts or not all(p.isidentifier() for p in module_parts):
                continue
            if wanted and module_parts[0] not in wanted:
                continue
            name = ".".join(module_parts)
            if extension in ("so", "pyd"):
                opaque.add(name)
                continue
            entry = modules.setdefault(name, [None, None])
            entry[0 if extension == "py" else 1] = normalized
        return cls({name: (py, pyi) for name, (py, pyi) in modules.items()}, opaque - set(modules), read, label)


def installed_source(distribution: str) -> ModuleSource | None:
    """Source files of an installed distribution, from its RECORD (no import)."""
    from importlib import metadata

    try:
        dist = metadata.distribution(distribution)
    except metadata.PackageNotFoundError:
        return None
    files = dist.files
    if files is None:
        return None
    by_path = {str(f).replace("\\", "/"): f for f in files}

    def read(path: str) -> bytes:
        located = Path(str(dist.locate_file(by_path[path])))
        if located.stat().st_size > MAX_SOURCE_BYTES:
            raise ValueError(f"{path} is larger than {MAX_SOURCE_BYTES} bytes")
        return located.read_bytes()

    return ModuleSource.from_paths(by_path, read, f"installed {dist.metadata['Name']} {dist.version}")


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def parse_module(name: str, is_package: bool, text: bytes, stub: bool) -> ModuleInfo:
    info = ModuleInfo(name=name, is_package=is_package, stub=stub)
    if len(text) > MAX_SOURCE_BYTES:
        info.error = f"source larger than {MAX_SOURCE_BYTES} bytes"
        return info
    try:
        tree = ast.parse(text, filename=f"<{name}>", type_comments=False, feature_version=None)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        info.error = f"{type(exc).__name__}: {exc}"[:300]
        return info
    _Collector(info).visit_body(tree.body, info.names, class_scope=False)
    return info


def _dotted(node: ast.AST) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _annotation_name(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):  # "Foo" forward reference
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return None
    if isinstance(node, ast.Subscript):  # Optional[X] / Self / list[X]: only Optional-like unwrapping
        base = _dotted(node.value)
        if base is not None and base.rsplit(".", 1)[-1] == "Optional":  # Optional, typing.Optional, t.Optional
            return _annotation_name(node.slice)
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):  # X | None
        left, right = _annotation_name(node.left), _annotation_name(node.right)
        if right in (None, "None"):
            return left
        if left in (None, "None"):
            return right
        return None
    return _dotted(node)


def _callable_result(node: ast.AST | None) -> str | None:
    """``X`` of a ``Callable[[...], X]`` / ``Callable[..., X]`` annotation: what calling the returned callable gives."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return None
    if not isinstance(node, ast.Subscript):
        return None
    base = _dotted(node.value)
    if base is None or base.rsplit(".", 1)[-1] != "Callable":
        return None
    if not isinstance(node.slice, ast.Tuple) or len(node.slice.elts) != 2:
        return None
    return _annotation_name(node.slice.elts[1])


def _default_text(node: ast.expr | None) -> str | None:
    if node is None:
        return None
    try:
        text = ast.unparse(node)
    except (ValueError, TypeError, RecursionError):  # unparse cannot render every tree; the default stays unknown
        return None
    return text if len(text) <= MAX_DEFAULT_TEXT else text[: MAX_DEFAULT_TEXT - 3] + "..."


def _params(args: ast.arguments) -> list[Param]:
    result: list[Param] = []
    positional = list(args.posonlyargs) + list(args.args)
    defaults_start = len(positional) - len(args.defaults)
    for index, arg in enumerate(positional):
        kind = "positional-only" if index < len(args.posonlyargs) else "positional"
        default = args.defaults[index - defaults_start] if index >= defaults_start else None
        result.append(Param(arg.arg, kind, default is not None, _default_text(default)))
    if args.vararg is not None:
        result.append(Param(args.vararg.arg, "var-positional", False))
    for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=False):
        result.append(Param(arg.arg, "keyword-only", default is not None, _default_text(default)))
    if args.kwarg is not None:
        result.append(Param(args.kwarg.arg, "var-keyword", False))
    return result


def _message(node: ast.Call) -> str | None:
    first = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "message"), None)
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        text = " ".join(first.value.split())
        return text if len(text) <= MAX_DEFAULT_TEXT else text[: MAX_DEFAULT_TEXT - 3] + "..."
    return None


def _deprecation(decorators: list[ast.expr], body: list[ast.stmt]) -> str | None:
    """How a function or class declares its deprecation, if it does so statically.

    Recognised: a ``@deprecated(...)`` decorator (PEP 702, ``warnings`` or
    ``typing_extensions``), and ``warnings.warn(msg, DeprecationWarning |
    PendingDeprecationWarning | FutureWarning)`` as a top-level statement of
    the body (not nested in a branch, which would be conditional).
    """
    for decorator in decorators:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if _dotted(target) in _DEPRECATED_DECORATORS:
            message = _message(decorator) if isinstance(decorator, ast.Call) else None
            return "@deprecated" + (f": {message}" if message else "")
    for statement in body:
        call = statement.value if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call) else None
        if call is None or _dotted(call.func) not in ("warnings.warn", "warn"):
            continue
        category = call.args[1] if len(call.args) > 1 else next((k.value for k in call.keywords if k.arg == "category"), None)
        name = _dotted(category) if category is not None else None
        if name is not None and name.rsplit(".", 1)[-1] in _DEPRECATION_CATEGORIES:
            message = _message(call)
            return f"warns {name.rsplit('.', 1)[-1]}" + (f": {message}" if message else "")
    return None


class _Collector:
    def __init__(self, info: ModuleInfo) -> None:
        self.info = info

    def _relative(self, level: int, module: str | None) -> str | None:
        if level == 0:
            return module
        # "from . import x" in package a.b (a/b/__init__.py) or in module a.b.c means a.b.
        parts = self.info.name.split(".")
        if not self.info.is_package:
            parts = parts[:-1]
        drop = level - 1
        if drop >= len(parts):
            return None  # more dots than package levels
        base = parts[: len(parts) - drop]
        return ".".join(base + ([module] if module else []))

    def visit_body(self, body: list[ast.stmt], names: dict[str, Symbol], class_scope: bool, owner: Symbol | None = None) -> None:
        for node in body:
            self.visit_stmt(node, names, class_scope, owner)

    def visit_stmt(self, node: ast.stmt, names: dict[str, Symbol], class_scope: bool, owner: Symbol | None) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self._function(node, names, class_scope, owner)
        elif isinstance(node, ast.ClassDef):
            names[node.name] = self._class(node)
        elif isinstance(node, ast.Import) and not class_scope:
            for alias in node.names:
                if alias.asname:
                    names[alias.asname] = Symbol("alias", node.lineno, target=alias.name)
                else:
                    top = alias.name.split(".")[0]
                    names.setdefault(top, Symbol("alias", node.lineno, target=top))
        elif isinstance(node, ast.ImportFrom) and not class_scope:
            base = self._relative(node.level, node.module)
            if base is None:
                return
            for alias in node.names:
                if alias.name == "*":
                    self.info.star_imports.append(base)
                    continue
                names[alias.asname or alias.name] = Symbol("alias", node.lineno, target=f"{base}.{alias.name}")
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            self._assign(node, names, class_scope)
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.AsyncWith)) or (hasattr(ast, "TryStar") and isinstance(node, ast.TryStar)):
            for block in _blocks(node):
                self.visit_body(block, names, class_scope, owner)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            for target in ast.walk(node.target) if isinstance(node, (ast.For, ast.AsyncFor)) else ():
                if isinstance(target, ast.Name):
                    names.setdefault(target.id, Symbol("variable", node.lineno))
            self.visit_body(node.body, names, class_scope, owner)
            self.visit_body(node.orelse, names, class_scope, owner)
        elif hasattr(ast, "TypeAlias") and isinstance(node, ast.TypeAlias) and isinstance(node.name, ast.Name):
            names[node.name.id] = Symbol("variable", node.lineno)

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef, names: dict[str, Symbol], class_scope: bool, owner: Symbol | None) -> None:
        decorators = [_dotted(d.func if isinstance(d, ast.Call) else d) or "<expr>" for d in node.decorator_list]
        if not class_scope and node.name == "__getattr__":
            self.info.dynamic = True
        if any(d in _PROPERTY_DECORATORS for d in decorators) or any(d.endswith((".setter", ".getter", ".deleter")) for d in decorators):
            names.setdefault(node.name, Symbol("property", node.lineno, returns=_annotation_name(node.returns)))
            return
        method_kind = "staticmethod" if "staticmethod" in decorators else "classmethod" if "classmethod" in decorators else None
        params = _params(node.args)
        if class_scope and method_kind != "staticmethod" and params and params[0].kind in ("positional", "positional-only"):
            params = params[1:]  # self / cls
        uncertain = any(d not in _TRANSPARENT_DECORATORS for d in decorators)
        symbol = Symbol(
            "function", node.lineno, params=params, signature_uncertain=uncertain, is_async=isinstance(node, ast.AsyncFunctionDef),
            method_kind=method_kind, returns=_annotation_name(node.returns), returns_callable=_callable_result(node.returns), deprecated=_deprecation(node.decorator_list, node.body),
        )
        if any(d in ("overload", "typing.overload") for d in decorators):
            existing = names.get(node.name)
            if existing is not None and existing.kind == "function":
                existing.overloads.append(params)
                return
            symbol.overloads.append(params)
        previous = names.get(node.name)
        if previous is not None and previous.kind == "function" and previous.overloads:
            symbol.overloads = previous.overloads  # the implementation after @overload stubs
        names[node.name] = symbol
        if class_scope and owner is not None:
            _collect_self_attributes(node, owner)
        if class_scope and owner is not None and node.name == "__enter__":
            owner.enter_returns_self = any(
                isinstance(n, ast.Return) and isinstance(n.value, ast.Name) and n.value.id == "self" for n in ast.walk(node)
            ) or _annotation_name(node.returns) in ("Self", "typing.Self", "typing_extensions.Self")

    def _class(self, node: ast.ClassDef) -> Symbol:
        symbol = Symbol(
            "class", node.lineno, bases=[b for b in (_dotted(base) for base in node.bases) if b], deprecated=_deprecation(node.decorator_list, []),
        )
        self.visit_body(node.body, symbol.members, class_scope=True, owner=symbol)
        return symbol

    def _assign(self, node: ast.Assign | ast.AnnAssign | ast.AugAssign, names: dict[str, Symbol], class_scope: bool) -> None:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value = node.value
        for target in targets:
            for name_node in _target_names(target):
                name = name_node.id
                if not class_scope and name == "__all__":
                    self._all(value, isinstance(node, ast.AugAssign))
                dotted = _dotted(value) if value is not None and isinstance(target, ast.Name) else None
                if isinstance(node, ast.AnnAssign) and class_scope:
                    names[name] = Symbol("variable", node.lineno, returns=_annotation_name(node.annotation))
                elif dotted is not None and not class_scope:
                    names[name] = Symbol("alias", node.lineno, target=self._qualify(dotted, names))
                elif dotted is not None and class_scope and dotted in names:
                    names[name] = names[dotted]  # method alias inside a class: __call__ = run
                else:
                    names.setdefault(name, Symbol("variable", node.lineno))

    def _qualify(self, dotted: str, names: dict[str, Symbol]) -> str:
        head, _, rest = dotted.partition(".")
        symbol = names.get(head)
        if symbol is not None and symbol.kind == "alias" and symbol.target:
            return symbol.target + (f".{rest}" if rest else "")
        return f"{self.info.name}.{dotted}"

    def _all(self, value: ast.AST | None, extend: bool) -> None:
        if isinstance(value, (ast.List, ast.Tuple)) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in value.elts):
            items = [e.value for e in value.elts]  # type: ignore[attr-defined]
            self.info.all_names = (self.info.all_names or []) + items if extend else items


def _collect_self_attributes(function: ast.FunctionDef | ast.AsyncFunctionDef, owner: Symbol) -> None:
    """``self.x = ...`` / ``self.x: T = ...`` inside a method define instance attribute ``x``."""
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            targets: list[ast.expr] = list(node.targets)
            annotation = None
        elif isinstance(node, ast.AnnAssign):
            targets, annotation = [node.target], node.annotation
        else:
            continue
        # The attribute's type: its annotation, else the class it is constructed from (self.x = Cls(...)).
        kind_name = _annotation_name(annotation) if annotation is not None else None
        if kind_name is None and isinstance(node.value, ast.Call):
            kind_name = _dotted(node.value.func)
        for target in targets:
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
                existing = owner.members.get(target.attr)
                if existing is None or (existing.kind == "variable" and existing.returns is None and kind_name is not None):
                    owner.members[target.attr] = Symbol("variable", node.lineno, returns=kind_name)


def _target_names(target: ast.AST) -> list[ast.Name]:
    if isinstance(target, ast.Name):
        return [target]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [n for elt in target.elts for n in _target_names(elt)]
    return []


def _blocks(node: ast.stmt) -> list[list[ast.stmt]]:
    if isinstance(node, ast.If):
        if _is_type_checking(node.test):
            return [node.body, node.orelse]
        return [node.body, node.orelse]
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return [node.body]
    handlers = [h.body for h in getattr(node, "handlers", [])]
    return [node.body, *handlers, node.orelse, node.finalbody]  # type: ignore[attr-defined]


def _is_type_checking(test: ast.AST) -> bool:
    return _dotted(test) in ("TYPE_CHECKING", "typing.TYPE_CHECKING")


# ---------------------------------------------------------------------------
# The index
# ---------------------------------------------------------------------------

@dataclass
class Resolution:
    """Answer to "does ``name`` exist in this distribution, and what is it?"."""

    status: str  # FOUND | MISSING | UNKNOWN
    name: str
    symbol: Symbol | None = None
    canonical: str | None = None  # where it is defined (after following re-exports)
    reason: str | None = None
    owner_class: str | None = None  # for members: the class that defines it

    @property
    def kind(self) -> str:
        if self.symbol is None:
            return "unknown"
        if self.symbol.kind == "function" and self.owner_class:
            return "method"
        return self.symbol.kind


class ApiIndex:
    """Lazily parsed static index over one :class:`ModuleSource`."""

    def __init__(self, source: ModuleSource, cache: dict[str, ModuleInfo] | None = None) -> None:
        self.source = source
        self._modules: dict[str, ModuleInfo | None] = dict(cache or {})
        self.parse_errors: dict[str, str] = {}

    # -- modules ---------------------------------------------------------------
    def has_module(self, name: str) -> bool:
        return name in self.source.modules or name in self.source.opaque

    def is_opaque(self, name: str) -> bool:
        return name in self.source.opaque

    def module(self, name: str) -> ModuleInfo | None:
        if name in self._modules:
            return self._modules[name]
        files = self.source.modules.get(name)
        info: ModuleInfo | None = None
        if files is not None:
            py, pyi = files
            path = pyi or py
            assert path is not None
            is_package = path.rsplit("/", 1)[-1].startswith("__init__.")
            try:
                text = self.source.read(path)
            except (OSError, ValueError, KeyError) as exc:
                info = ModuleInfo(name, is_package, error=f"could not read {path}: {exc}")
            else:
                info = parse_module(name, is_package, text, stub=pyi is not None)
            if info.error:
                self.parse_errors[name] = info.error
        self._modules[name] = info
        return info

    def parsed_modules(self) -> dict[str, ModuleInfo]:
        return {name: info for name, info in self._modules.items() if info is not None}

    # -- resolution ---------------------------------------------------------------
    def resolve(self, dotted: str) -> Resolution:
        """Resolve a public dotted name such as ``pkg.Client.close``."""
        parts = dotted.split(".")
        for split in range(len(parts), 0, -1):
            module_name = ".".join(parts[:split])
            if self.has_module(module_name):
                shadowed = self._shadowing_package(parts, split)
                if shadowed is not None:  # ``pkg.x`` is what pkg/__init__ binds to x, not the submodule pkg.x
                    return self._resolve_in_module(".".join(parts[:shadowed]), parts[shadowed:], dotted, hops=0)
                return self._resolve_in_module(module_name, parts[split:], dotted, hops=0)
        return Resolution(MISSING, dotted, reason=f"no module {parts[0]!r} in {self.source.label}")

    def _shadowing_package(self, parts: list[str], split: int) -> int | None:
        """The outermost package in ``parts[:split]`` whose namespace binds the next part to something other than that submodule.

        ``from pkg.render import render`` in ``pkg/__init__.py`` replaces the
        submodule attribute ``pkg.render`` with the function, so ``pkg.render``
        names the function. A binding that is the submodule itself
        (``from . import render``) does not shadow it.
        """
        for k in range(1, split):
            package = ".".join(parts[:k])
            if not self.has_module(package) or self.is_opaque(package):
                continue
            info = self.module(package)
            if info is None or info.error:
                continue
            symbol = info.names.get(parts[k])
            if symbol is None or symbol.kind == "module":
                continue
            submodule = f"{package}.{parts[k]}"
            if symbol.kind == "alias" and symbol.target == submodule:
                continue
            return k
        return None

    def _resolve_in_module(self, module_name: str, rest: list[str], full: str, hops: int) -> Resolution:
        if not rest:
            return Resolution(FOUND, full, Symbol("module"), canonical=module_name)
        if self.is_opaque(module_name):
            return Resolution(UNKNOWN, full, reason=f"{module_name} is a compiled module without a type stub")
        info = self.module(module_name)
        if info is None:
            return Resolution(UNKNOWN, full, reason=f"{module_name} could not be read")
        if info.error:
            return Resolution(UNKNOWN, full, reason=f"{module_name} could not be parsed ({info.error})")
        head, tail = rest[0], rest[1:]
        symbol = info.names.get(head)
        if symbol is None:
            sub = f"{module_name}.{head}"
            if self.has_module(sub):
                return self._resolve_in_module(sub, tail, full, hops)
            for star in info.star_imports:
                found = self._lookup_star(star, head, hops)
                if found is not None:
                    return self._continue(found, tail, full, hops + 1)
            if info.dynamic:
                return Resolution(UNKNOWN, full, reason=f"{module_name} provides names dynamically (module __getattr__)")
            if info.star_imports and any(not self.has_module(s) for s in info.star_imports):
                return Resolution(UNKNOWN, full, reason=f"{module_name} star-imports a module outside this distribution")
            return Resolution(MISSING, full, reason=f"{head!r} is not defined in {module_name}")
        return self._follow(symbol, f"{module_name}.{head}", tail, full, hops)

    def _lookup_star(self, module_name: str, name: str, hops: int) -> tuple[Symbol, str] | None:
        if hops > _MAX_ALIAS_HOPS or not self.has_module(module_name) or self.is_opaque(module_name):
            return None
        info = self.module(module_name)
        if info is None or info.error:
            return None
        if info.all_names is not None and name not in info.all_names:
            return None
        if info.all_names is None and name.startswith("_"):
            return None
        symbol = info.names.get(name)
        if symbol is not None:
            return symbol, f"{module_name}.{name}"
        for star in info.star_imports:
            found = self._lookup_star(star, name, hops + 1)
            if found is not None:
                return found
        return None

    def _continue(self, found: tuple[Symbol, str], tail: list[str], full: str, hops: int) -> Resolution:
        symbol, where = found
        return self._follow(symbol, where, tail, full, hops)

    def _follow(self, symbol: Symbol, where: str, tail: list[str], full: str, hops: int) -> Resolution:
        if hops > _MAX_ALIAS_HOPS:
            return Resolution(UNKNOWN, full, reason="too many re-export hops")
        if symbol.kind == "alias" and symbol.target:
            target = symbol.target
            if target == where:
                return Resolution(UNKNOWN, full, reason=f"{where} refers to itself")
            resolution = self.resolve_from(target, hops + 1)
            if resolution.status != FOUND:
                if resolution.status == MISSING and not self.has_module(target.split(".")[0]):
                    return Resolution(UNKNOWN, full, reason=f"{where} comes from {target}, outside this distribution")
                return Resolution(resolution.status, full, reason=resolution.reason)
            if not tail:
                return Resolution(FOUND, full, resolution.symbol, resolution.canonical, owner_class=resolution.owner_class)
            canonical = resolution.canonical or target
            if resolution.symbol is not None and resolution.symbol.kind == "module":
                return self._resolve_in_module(canonical, tail, full, hops + 1)
            if resolution.symbol is not None and resolution.symbol.kind == "class":
                return self._member(resolution.symbol, canonical, tail, full, hops + 1)
            return Resolution(UNKNOWN, full, reason=f"{canonical} is a {resolution.kind}; its attributes are not indexed")
        if not tail:
            return Resolution(FOUND, full, symbol, where)
        if symbol.kind == "class":
            return self._member(symbol, where, tail, full, hops)
        return Resolution(UNKNOWN, full, reason=f"{where} is a {symbol.kind}; its attributes are not indexed")

    def resolve_from(self, target: str, hops: int) -> Resolution:
        parts = target.split(".")
        for split in range(len(parts), 0, -1):
            module_name = ".".join(parts[:split])
            if self.has_module(module_name):
                return self._resolve_in_module(module_name, parts[split:], target, hops)
        return Resolution(MISSING, target, reason=f"{target} is outside {self.source.label}")

    def _member(self, cls: Symbol, cls_name: str, tail: list[str], full: str, hops: int) -> Resolution:
        name, rest = tail[0], tail[1:]
        found = self._find_member(cls, cls_name, name, depth=0, seen=set())
        if isinstance(found, Resolution):
            return Resolution(found.status, full, reason=found.reason)
        member, owner = found
        if not rest:
            return Resolution(FOUND, full, member, f"{owner}.{name}", owner_class=owner)
        if member.kind == "class":
            return self._member(member, f"{owner}.{name}", rest, full, hops + 1)
        return Resolution(UNKNOWN, full, reason=f"{owner}.{name} is a {member.kind}; its attributes are not indexed")

    def _find_member(self, cls: Symbol, cls_name: str, name: str, depth: int, seen: set[str]) -> tuple[Symbol, str] | Resolution:
        if cls_name in seen or depth > _MAX_BASE_DEPTH:
            return Resolution(UNKNOWN, cls_name, reason="class hierarchy too deep or cyclic")
        seen.add(cls_name)
        if name in cls.members:
            return cls.members[name], cls_name
        unknown_reason: str | None = None
        module_of_class = cls_name.rsplit(".", 1)[0]
        for base in cls.bases:
            if base in ("object", "Generic", "typing.Generic", "Protocol", "typing.Protocol"):
                continue
            base_target = self._qualify_base(base, module_of_class)
            resolution = self.resolve_from(base_target, 0)
            if resolution.status != FOUND or resolution.symbol is None or resolution.symbol.kind != "class":
                unknown_reason = f"base class {base} of {cls_name} is not indexed ({resolution.reason or resolution.status})"
                continue
            found = self._find_member(resolution.symbol, resolution.canonical or base_target, name, depth + 1, seen)
            if not isinstance(found, Resolution):
                return found
            if found.status == UNKNOWN:
                unknown_reason = found.reason
        if unknown_reason:
            return Resolution(UNKNOWN, f"{cls_name}.{name}", reason=unknown_reason)
        return Resolution(MISSING, f"{cls_name}.{name}", reason=f"{name!r} is not defined on {cls_name} or its indexed base classes")

    def _qualify_base(self, base: str, module_name: str) -> str:
        info = self.module(module_name) if self.has_module(module_name) else None
        head, _, rest = base.partition(".")
        if info is not None and head in info.names:
            symbol = info.names[head]
            if symbol.kind == "alias" and symbol.target:
                return symbol.target + (f".{rest}" if rest else "")
            return f"{module_name}.{base}"
        return base

    def return_type(self, resolution: Resolution) -> str | None:
        """Dotted class name a function returns (its annotation), resolved in its module, if that is a class here."""
        symbol = resolution.symbol
        return self._annotated_class(resolution, symbol.returns if symbol is not None else None)

    def callable_return_type(self, resolution: Resolution) -> str | None:
        """For a function annotated ``-> Callable[..., X]`` (a decorator factory): the class ``X``, if it is a class here."""
        symbol = resolution.symbol
        return self._annotated_class(resolution, symbol.returns_callable if symbol is not None else None)

    def _annotated_class(self, resolution: Resolution, annotation: str | None) -> str | None:
        if not annotation or resolution.canonical is None:
            return None
        module_name = _defining_module(self, resolution.canonical)
        if module_name is None:
            return None
        if annotation in ("Self", "typing.Self", "typing_extensions.Self") and resolution.owner_class:
            return resolution.owner_class
        candidate = self._qualify_base(annotation, module_name)
        result = self.resolve_from(candidate, 0)
        if result.status == FOUND and result.symbol is not None and result.symbol.kind == "class":
            return result.canonical
        return None


def _defining_module(index: ApiIndex, dotted: str) -> str | None:
    parts = dotted.split(".")
    for split in range(len(parts), 0, -1):
        candidate = ".".join(parts[:split])
        if index.has_module(candidate):
            return candidate
    return None


# ---------------------------------------------------------------------------
# Signature checks (used by FLOOR, and by SURFACE to flag calls that do not fit)
# ---------------------------------------------------------------------------

def call_fits(params: list[Param] | None, positional: int, keywords: Iterable[str], star_args: bool = False) -> tuple[bool | None, str | None]:
    """Can a call with ``positional`` arguments and these keyword names bind to ``params``?

    Returns ``(True, None)``, ``(False, reason)``, or ``(None, reason)`` when it
    cannot be told (unknown signature, or ``*args``/``**kwargs`` at the call site
    making the count unknowable).
    """
    if params is None:
        return None, "signature unknown"
    names = {p.name for p in params if p.kind in ("positional", "keyword-only")}
    accepts_any_keyword = any(p.kind == "var-keyword" for p in params)
    for keyword in keywords:
        if keyword not in names and not accepts_any_keyword:
            return False, f"no parameter named {keyword!r}"
    if star_args:
        return None, "positional count unknown (*args at the call site)"
    positional_capacity = sum(1 for p in params if p.kind in ("positional-only", "positional"))
    if positional > positional_capacity and not any(p.kind == "var-positional" for p in params):
        return False, f"takes at most {positional_capacity} positional argument(s), {positional} given"
    return True, None


def call_compatibility(
    index: ApiIndex, resolution: Resolution, positional: int, keywords: Iterable[str], star_args: bool = False
) -> tuple[bool | None, str | None]:
    """Does a call with this shape fit the resolved function or class constructor?

    ``(True, None)`` fits (some overload fits), ``(False, reason)`` cannot bind,
    ``(None, reason)`` cannot be told: the signature is not indexed (a class
    without an indexed ``__init__``, a dataclass, a decorated function).
    """
    symbol = resolution.symbol
    if resolution.status != FOUND or symbol is None:
        return None, "not resolved"
    if symbol.kind == "class":
        if not resolution.canonical:
            return None, "constructor not indexed"
        init = index.resolve(f"{resolution.canonical}.__init__")
        if init.status != FOUND or init.symbol is None or init.symbol.kind != "function":
            return None, "the constructor's signature is not indexed (no __init__ found, e.g. a dataclass)"
        symbol = init.symbol
    if symbol.kind != "function":
        return None, f"a {symbol.kind} has no call signature to check"
    if symbol.signature_uncertain:
        return None, "decorated with a decorator that may change the signature"
    keywords = list(keywords)
    candidates = symbol.overloads or [symbol.params]
    results = [call_fits(params, positional, keywords, star_args) for params in candidates]
    if any(ok is True for ok, _ in results):
        return True, None
    if all(ok is False for ok, _ in results):
        return False, results[0][1]
    return None, next(reason for ok, reason in results if ok is None)


def module_files_from_directory(root: str | os.PathLike[str]) -> list[str]:
    """Relative paths of source files below ``root`` (used for tests and local source trees)."""
    base = Path(root)
    return [path.relative_to(base).as_posix() for path in base.rglob("*") if path.is_file()]
