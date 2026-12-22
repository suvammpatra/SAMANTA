"""API DIFF: what changed in a distribution's static API between two releases.

This module compares two :class:`~samanta.analyzers.releases.Snapshot`
objects (or any two :class:`~samanta.analyzers.api_index.ApiIndex`) and
describes the changes as data. It knows nothing about the project being
analysed; :mod:`samanta.analyzers.breaking` maps changes onto the project's
usage.

Everything here is static: names and signatures as written in the source
(or stubs) of each release. A name in a compiled module without a stub is
*unknown*, never "removed".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from collections.abc import Iterable

from samanta.analyzers.api_index import FOUND, MISSING, ApiIndex, Param, Resolution

# ApiChange kinds
REMOVED = "removed"
ADDED = "added"
KIND_CHANGED = "kind-changed"
SIGNATURE_CHANGED = "signature-changed"
DEPRECATED = "deprecated"
UNDETERMINED = "undetermined"  # present before, cannot be resolved now (compiled, dynamic, unreadable)
CHANGE_KINDS = (REMOVED, ADDED, KIND_CHANGED, SIGNATURE_CHANGED, DEPRECATED, UNDETERMINED)

# ParamChange codes
PARAM_REMOVED = "param-removed"
PARAM_ABSORBED = "param-absorbed"  # removed, but a new **kwargs still accepts it by keyword
PARAM_ADDED_REQUIRED = "param-added-required"
PARAM_ADDED_OPTIONAL = "param-added-optional"
PARAM_NOW_REQUIRED = "param-now-required"
PARAM_KEYWORD_ONLY = "param-now-keyword-only"
PARAM_POSITIONAL_ONLY = "param-now-positional-only"
PARAM_MOVED = "param-moved"
DEFAULT_CHANGED = "default-changed"
VARARGS_REMOVED = "var-positional-removed"
VARKW_REMOVED = "var-keyword-removed"

_POSITIONAL = ("positional-only", "positional")


@dataclass(frozen=True)
class ParamChange:
    code: str
    param: str
    detail: str
    breaking: bool  # can make an existing, correct call fail


@dataclass
class ApiChange:
    """One change to one public dotted name."""

    kind: str
    api: str
    old: str | None = None  # short description in the old release, e.g. "function (a, b=3)"
    new: str | None = None
    params: list[ParamChange] = field(default_factory=list)
    detail: str | None = None

    @property
    def breaking(self) -> bool:
        return self.kind in (REMOVED, KIND_CHANGED) or any(p.breaking for p in self.params)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind, "api": self.api, "breaking": self.breaking, "old": self.old, "new": self.new}
        if self.params:
            data["params"] = [{"code": p.code, "param": p.param, "detail": p.detail, "breaking": p.breaking} for p in self.params]
        if self.detail:
            data["detail"] = self.detail
        return data


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

def signature_of(index: ApiIndex, resolution: Resolution) -> tuple[list[Param] | None, str | None]:
    """Parameters of a resolved function, or of a class's ``__init__``.

    Returns ``(params, None)`` or ``(None, reason)`` when the signature is not
    statically comparable.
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
        return None, f"a {symbol.kind} has no call signature"
    if symbol.signature_uncertain:
        return None, "decorated with a decorator that may change the signature"
    if symbol.overloads:
        return None, "overloaded; compared per call only"
    return symbol.params, None


def format_params(params: list[Param] | None) -> str:
    if params is None:
        return "(?)"
    out: list[str] = []
    keyword_marker_done = False
    for index, param in enumerate(params):
        if param.kind == "keyword-only" and not keyword_marker_done:
            if not any(p.kind == "var-positional" for p in params[:index]):
                out.append("*")
            keyword_marker_done = True
        prefix = "*" if param.kind == "var-positional" else "**" if param.kind == "var-keyword" else ""
        default = f"={param.default}" if param.has_default and param.default is not None else "=..." if param.has_default else ""
        out.append(f"{prefix}{param.name}{default}")
        if param.kind == "positional-only" and (index + 1 == len(params) or params[index + 1].kind != "positional-only"):
            out.append("/")
    return "(" + ", ".join(out) + ")"


def describe(index: ApiIndex, resolution: Resolution) -> str:
    kind = resolution.kind
    if kind in ("function", "method", "class"):
        params, _ = signature_of(index, resolution)
        return f"{kind} {format_params(params)}"
    return kind


def param_changes(old: list[Param], new: list[Param]) -> list[ParamChange]:
    """Parameter-level differences between two signatures, in old-parameter order."""
    changes: list[ParamChange] = []
    old_by_name = {p.name: p for p in old if p.kind not in ("var-positional", "var-keyword")}
    new_by_name = {p.name: p for p in new if p.kind not in ("var-positional", "var-keyword")}
    old_positional = [p.name for p in old if p.kind in _POSITIONAL]
    new_positional = [p.name for p in new if p.kind in _POSITIONAL]
    new_varkw = any(p.kind == "var-keyword" for p in new)
    old_varargs = any(p.kind == "var-positional" for p in old)
    for name, before in old_by_name.items():
        after = new_by_name.get(name)
        if after is None:
            if new_varkw and before.kind != "positional-only":
                changes.append(ParamChange(PARAM_ABSORBED, name, f"parameter {name!r} removed; **kwargs still accepts it by keyword", before.kind in _POSITIONAL))
            else:
                changes.append(ParamChange(PARAM_REMOVED, name, f"parameter {name!r} removed", True))
            continue
        if before.kind in _POSITIONAL and after.kind == "keyword-only":
            changes.append(ParamChange(PARAM_KEYWORD_ONLY, name, f"parameter {name!r} became keyword-only", True))
        elif before.kind in ("positional", "keyword-only") and after.kind == "positional-only":
            changes.append(ParamChange(PARAM_POSITIONAL_ONLY, name, f"parameter {name!r} became positional-only", True))
        elif before.kind in _POSITIONAL and after.kind in _POSITIONAL and old_positional.index(name) != new_positional.index(name):
            changes.append(ParamChange(
                PARAM_MOVED, name, f"parameter {name!r} moved from position {old_positional.index(name) + 1} to {new_positional.index(name) + 1}", True,
            ))
        if before.has_default and not after.has_default:
            changes.append(ParamChange(PARAM_NOW_REQUIRED, name, f"parameter {name!r} lost its default and is now required", True))
        elif before.has_default and after.has_default and before.default != after.default and before.default is not None and after.default is not None:
            changes.append(ParamChange(DEFAULT_CHANGED, name, f"default of {name!r} changed from {before.default} to {after.default}", False))
    for name, after in new_by_name.items():
        if name in old_by_name:
            continue
        if after.has_default:
            changes.append(ParamChange(PARAM_ADDED_OPTIONAL, name, f"new optional parameter {name!r}", False))
        elif old_varargs and after.kind in _POSITIONAL:
            # def f(*args) -> def f(cmd, *args): positional callers still bind; only calls with no positional argument fail
            changes.append(ParamChange(PARAM_ADDED_REQUIRED, name, f"new required parameter {name!r} (previously taken by *args)", False))
        else:
            changes.append(ParamChange(PARAM_ADDED_REQUIRED, name, f"new required parameter {name!r}", True))
    if any(p.kind == "var-positional" for p in old) and not any(p.kind == "var-positional" for p in new):
        changes.append(ParamChange(VARARGS_REMOVED, "*", "no longer accepts extra positional arguments (*args removed)", True))
    if any(p.kind == "var-keyword" for p in old) and not new_varkw:
        changes.append(ParamChange(VARKW_REMOVED, "**", "no longer accepts arbitrary keyword arguments (**kwargs removed)", True))
    return changes


def missing_required(params: list[Param], positional: int, keywords: Iterable[str], star_args: bool) -> str | None:
    """The first required parameter a call with this shape does not supply, if it can be told."""
    if star_args:
        return None
    supplied = set(keywords)
    position = 0
    for param in params:
        if param.kind in _POSITIONAL:
            covered = position < positional or (param.kind == "positional" and param.name in supplied)
            position += 1
        elif param.kind == "keyword-only":
            covered = param.name in supplied
        else:
            continue
        if not covered and not param.has_default:
            return f"missing required argument {param.name!r}"
    return None


# ---------------------------------------------------------------------------
# Public API enumeration and snapshot diff
# ---------------------------------------------------------------------------

def _private(dotted: str) -> bool:
    return any(part.startswith("_") for part in dotted.split("."))


def public_names(index: ApiIndex, modules: Iterable[str], roots: Iterable[str]) -> list[str]:
    """Public dotted names defined or re-exported by ``modules``, plus public class members.

    A module's public names are its ``__all__`` when it has one, otherwise the
    names without a leading underscore. Imports of other packages (``import
    os``) and submodule references are not part of a module's API, and in a
    plain module (not a package ``__init__``) without ``__all__`` neither are
    names it imports from sibling modules: by convention (PEP 8, type
    checkers' re-export rules) those are implementation details.
    """
    roots = tuple(roots)
    names: set[str] = set()
    for module in sorted(modules):
        if _private(module):
            continue
        info = index.module(module)
        if info is None or info.error:
            continue
        if info.all_names is not None:
            candidates = [n for n in info.all_names if isinstance(n, str)]
        else:
            candidates = [n for n in info.names if not n.startswith("_")]
        for name in candidates:
            symbol = info.names.get(name)
            if symbol is not None and symbol.kind == "alias" and symbol.target and symbol.target.split(".")[0] not in roots:
                continue  # import of another package
            if symbol is not None and symbol.kind == "alias" and info.all_names is None and not info.is_package:
                continue  # implicit import in a plain module, not a deliberate re-export
            if symbol is not None and symbol.kind == "module":
                continue
            dotted = f"{module}.{name}"
            resolution = index.resolve(dotted)
            if resolution.status == FOUND and resolution.kind == "module":
                continue
            names.add(dotted)
            if resolution.status == FOUND and resolution.symbol is not None and resolution.symbol.kind == "class":
                for member in resolution.symbol.members:
                    if not member.startswith("_"):
                        names.add(f"{dotted}.{member}")
    return sorted(names)


def compare_name(old: ApiIndex, new: ApiIndex, api: str) -> ApiChange | None:
    """The change to one dotted name between two indexes, or ``None`` if unchanged."""
    before = old.resolve(api)
    after = new.resolve(api)
    if before.status != FOUND:
        if before.status == MISSING and after.status == FOUND:
            return ApiChange(ADDED, api, None, describe(new, after))
        return None
    if after.status == MISSING:
        return ApiChange(REMOVED, api, describe(old, before), None, detail=after.reason)
    if after.status != FOUND:
        return ApiChange(UNDETERMINED, api, describe(old, before), None, detail=after.reason)
    if before.kind != after.kind and {before.kind, after.kind} != {"function", "method"}:
        return ApiChange(KIND_CHANGED, api, describe(old, before), describe(new, after))
    change: ApiChange | None = None
    old_params, _ = signature_of(old, before)
    new_params, _ = signature_of(new, after)
    if old_params is not None and new_params is not None:
        params = param_changes(old_params, new_params)
        if params:
            change = ApiChange(SIGNATURE_CHANGED, api, describe(old, before), describe(new, after), params)
    deprecated_now = after.symbol is not None and after.symbol.deprecated and not (before.symbol and before.symbol.deprecated)
    if deprecated_now:
        assert after.symbol is not None
        if change is None:
            return ApiChange(DEPRECATED, api, describe(old, before), describe(new, after), detail=after.symbol.deprecated)
        change.detail = f"also deprecated: {after.symbol.deprecated}"
    return change


def diff_indexes(old: ApiIndex, new: ApiIndex, old_modules: Iterable[str], new_modules: Iterable[str], roots: Iterable[str]) -> list[ApiChange]:
    """Every change to the public API between two indexes, sorted by name."""
    roots = tuple(roots)
    names = set(public_names(old, old_modules, roots)) | set(public_names(new, new_modules, roots))
    changes = [change for name in sorted(names) if (change := compare_name(old, new, name)) is not None]
    return changes


def change_counts(changes: list[ApiChange]) -> dict[str, int]:
    counts = {kind: 0 for kind in CHANGE_KINDS}
    for change in changes:
        counts[change.kind] += 1
    return counts


__all__ = [
    "ADDED",
    "CHANGE_KINDS",
    "DEPRECATED",
    "KIND_CHANGED",
    "REMOVED",
    "SIGNATURE_CHANGED",
    "UNDETERMINED",
    "ApiChange",
    "ParamChange",
    "change_counts",
    "compare_name",
    "describe",
    "diff_indexes",
    "format_params",
    "missing_required",
    "param_changes",
    "public_names",
    "signature_of",
]
