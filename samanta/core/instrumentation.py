"""Instrumentation of third-party packages by attribute wrapping.

How it works (see docs/architecture.md for the experiments behind it):

1. A ``sys.meta_path`` finder intercepts imports of the configured packages and
   instruments each module right after it finishes executing. Modules that are
   already imported when recording starts are instrumented immediately.
2. Instrumenting a module replaces its public functions, and the public
   methods / ``__init__`` / ``__call__`` of its public classes, with thin
   wrappers. Only objects *defined* in the instrumented package are wrapped;
   re-exported stdlib or other-package objects are left alone.
3. Every wrapper looks at its caller's frame. Only calls whose immediate caller
   is first-party code (inside the project roots, outside site-packages and the
   standard library) are handed to the recording handler. Internal calls made
   by the library itself pass straight through.
4. Uninstalling restores every patched attribute that still holds SAMANTA's
   wrapper. Wrappers that escaped (e.g. ``from lib import f`` during recording)
   become transparent pass-throughs once recording stops.

Known blind spots (reported in docs, not hidden): references bound before
instrumentation, objects exposed lazily via module ``__getattr__``, methods of
C extension types, properties and most dunder methods, and calls routed through
library-defined metaclasses or ``__new__``.
"""

from __future__ import annotations

import functools
import importlib.abc
import inspect
import os
import site
import sys
import sysconfig
import threading
import types
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Protocol

WRAPPED_MARKER = "__samanta_original__"

_local = threading.local()

class CallHandler(Protocol):
    """Receives first-party calls: ``before`` returns a token passed back to ``after``."""

    def before(self, original: Any, target: str, kind: str, owner: type | None, args: tuple[Any, ...], kwargs: dict[str, Any], caller: types.FrameType) -> Any: ...

    def after(self, token: Any, value: Any, error: BaseException | None, capture: Any, duration: float) -> Any:
        """Return the value handed back to the caller (``value``, or a recording proxy for generators)."""
        ...

# Dunder methods worth recording: construction and direct invocation.
_RECORDED_DUNDERS = frozenset({"__init__", "__call__"})


class suppressed:
    """Context manager: calls made in this thread inside it are never recorded."""

    def __enter__(self) -> None:
        self._previous = getattr(_local, "busy", False)
        _local.busy = True

    def __exit__(self, *exc_info: object) -> None:
        _local.busy = self._previous


def _is_suppressed() -> bool:
    return getattr(_local, "busy", False)


def _norm(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def default_excluded_roots() -> list[str]:
    """Directories whose code is never first-party: stdlib, site-packages and SAMANTA itself."""
    roots: set[str] = set()
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        value = sysconfig.get_paths().get(key)
        if value:
            roots.add(value)
    try:
        roots.update(site.getsitepackages())
    except AttributeError:  # some embedded/virtualenv builds lack it
        pass
    user_site = site.getusersitepackages() if hasattr(site, "getusersitepackages") else None
    if isinstance(user_site, str):
        roots.add(user_site)
    roots.add(str(Path(__file__).resolve().parent.parent))  # the samanta package
    return sorted(_norm(root) for root in roots)


class FrameClassifier:
    """Decides whether a code file is first-party (the application under study)."""

    def __init__(self, project_roots: Iterable[str | os.PathLike[str]], excluded_roots: Iterable[str] | None = None) -> None:
        self.project_roots = [_norm(root) for root in project_roots]
        self.excluded_roots = list(default_excluded_roots() if excluded_roots is None else (_norm(r) for r in excluded_roots))
        self._cache: dict[str, bool] = {}

    def exclude(self, path: str | os.PathLike[str]) -> None:
        normalized = _norm(path)
        if normalized not in self.excluded_roots:
            self.excluded_roots.append(normalized)
            self._cache.clear()

    def is_first_party(self, filename: str) -> bool:
        cached = self._cache.get(filename)
        if cached is None:
            cached = self._cache[filename] = self._classify(filename)
        return cached

    def _classify(self, filename: str) -> bool:
        if not filename or filename.startswith("<"):
            return False  # <string>, <frozen ...>, <stdin>: no real source location
        path = _norm(filename)
        if any(_within(path, root) for root in self.excluded_roots):
            return False
        return any(_within(path, root) for root in self.project_roots)


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def module_matches(name: str, packages: Iterable[str]) -> bool:
    return any(name == pkg or name.startswith(pkg + ".") for pkg in packages)


# The instrumenter currently recording (at most one per process). Wrappers are
# process-wide (one per original function) and dispatch to whichever
# instrumenter is active, so a wrapper that escaped into user code or another
# module's namespace during one recording keeps working in later ones.
_CURRENT: list[Instrumenter | None] = [None]
_WRAPPERS: dict[int, Callable[..., Any]] = {}
_WRAPPERS_LOCK = threading.Lock()


class Instrumenter:
    """Installs and removes wrappers around the public API of selected packages."""

    def __init__(self, packages: Iterable[str], handler: CallHandler, classifier: FrameClassifier) -> None:
        self.packages = tuple(packages)
        self.handler = handler
        self.classifier = classifier
        self.active = False
        self._lock = threading.RLock()
        self._finder: _InstrumentingFinder | None = None
        self._patches: list[tuple[Any, str, Any, Any]] = []
        self._seen_classes: dict[int, type] = {}  # strong refs keep ids unique
        self._seen_modules: dict[int, types.ModuleType] = {}
        self.wrapped_targets: set[str] = set()
        self.skipped: dict[str, str] = {}
        self.instrumented_modules: list[str] = []

    def accepts(self, module_name: str) -> bool:
        return self.active and module_matches(module_name, self.packages)

    # -- lifecycle ----------------------------------------------------------
    def install(self) -> None:
        with self._lock:
            if self.active:
                raise RuntimeError("instrumentation is already installed")
            if _CURRENT[0] is not None and _CURRENT[0].active:
                raise RuntimeError("another instrumenter is active")
            self.active = True
            _CURRENT[0] = self
            self._finder = _InstrumentingFinder(self)
            sys.meta_path.insert(0, self._finder)
        try:
            for name, module in list(sys.modules.items()):
                if type(module) is types.ModuleType and module_matches(name, self.packages):
                    self.instrument_module(module)
        except BaseException:
            self.uninstall()
            raise

    def uninstall(self) -> list[str]:
        """Restore patched attributes. Returns descriptions of patches that could not be restored."""
        problems: list[str] = []
        with self._lock:
            self.active = False
            if _CURRENT[0] is self:
                _CURRENT[0] = None
            if self._finder is not None and self._finder in sys.meta_path:
                sys.meta_path.remove(self._finder)
            self._finder = None
            for owner, name, original, installed in reversed(self._patches):
                current = _raw_attribute(owner, name)
                if current is not installed:
                    problems.append(f"{_owner_name(owner)}.{name} was reassigned by other code during recording; left as is")
                    continue
                try:
                    setattr(owner, name, original)
                except Exception as exc:
                    problems.append(f"could not restore {_owner_name(owner)}.{name}: {exc}")
            self._patches.clear()
        return problems

    # -- module and class instrumentation -------------------------------------
    def instrument_module(self, module: types.ModuleType, *, executed: bool = False) -> None:
        """Wrap the module's public API. ``executed``: the module (re)ran its code just now."""
        with self._lock:
            if not self.active:
                return
            if id(module) in self._seen_modules:
                if not executed:
                    return
                # importlib.reload(): the namespace holds fresh objects; old patches are obsolete.
                self._patches = [patch for patch in self._patches if patch[0] is not module]
            else:
                self._seen_modules[id(module)] = module
                self.instrumented_modules.append(module.__name__)
            try:
                namespace = vars(module)
                location = namespace.get("__file__")
                if isinstance(location, str):
                    # Code inside instrumented packages is never first-party, even when it
                    # lives under a project root (e.g. a vendored package).
                    self.classifier.exclude(os.path.dirname(location) if "__path__" in namespace else location)
                items = list(namespace.items())
            except Exception as exc:
                self.skipped[module.__name__] = f"module namespace could not be read ({_describe(exc)})"
                return
            for name, value in items:
                if name.startswith("_"):
                    continue
                try:
                    self._instrument_attribute(module, name, value)
                except Exception as exc:  # hostile objects must never break the user's import
                    self.skipped[f"{module.__name__}:{name}"] = f"could not be inspected ({_describe(exc)}); not instrumented"

    def _instrument_attribute(self, module: types.ModuleType, name: str, value: Any) -> None:
        # Only type()-based checks here: module-level objects may be lazy proxies whose
        # attribute access (even __class__) runs code, e.g. framework settings objects.
        kind = type(value)
        if issubclass(kind, type):
            if self._belongs(value.__module__):
                self._instrument_class(value)
            return
        if kind is types.FunctionType and WRAPPED_MARKER in value.__dict__:
            original = value.__dict__[WRAPPED_MARKER]
            if self._belongs(getattr(original, "__module__", None)):
                # A re-export bound to an existing wrapper (e.g. ``from .api import get`` in a
                # package __init__): make sure it is restored to the original on uninstall.
                self._patches.append((module, name, original, value))
            return
        if kind is types.FunctionType or (kind is types.BuiltinFunctionType and type(value.__self__) in (types.ModuleType, type(None))):
            if not self._belongs(value.__module__):
                return
            self._patch(module, name, self._wrapper_for(value, _function_target(value), "function", None))
            return
        if callable(value) and kind is not types.ModuleType and self._belongs(kind.__module__) and kind is not types.BuiltinFunctionType:
            target = f"{module.__name__}:{name}"
            self.skipped.setdefault(target, f"callable of type {kind.__qualname__} is not a plain function; not instrumented")

    def _instrument_class(self, cls: type) -> None:
        if id(cls) in self._seen_classes:
            return
        self._seen_classes[id(cls)] = cls
        class_target = f"{cls.__module__}:{cls.__qualname__}"
        planned = 0
        patched = 0
        for name, raw in list(cls.__dict__.items()):
            if name.startswith("_") and name not in _RECORDED_DUNDERS:
                continue
            target = f"{class_target}.{name}"
            raw_kind = type(raw)
            if raw_kind is staticmethod:
                replacement: Any = staticmethod(self._wrapper_for(raw.__func__, target, "staticmethod", cls))
            elif raw_kind is classmethod:
                replacement = classmethod(self._wrapper_for(raw.__func__, target, "classmethod", cls))
            elif raw_kind is types.FunctionType:
                if WRAPPED_MARKER in raw.__dict__:
                    continue
                kind = "constructor" if name == "__init__" else "method"
                replacement = self._wrapper_for(raw, target, kind, cls)
            elif issubclass(raw_kind, type):
                if self._belongs(raw.__module__):
                    self._instrument_class(raw)
                continue
            else:
                continue  # properties, descriptors, plain attributes
            planned += 1
            try:
                self._patch(cls, name, replacement)
                patched += 1
            except Exception as exc:  # read-only C types, metaclasses refusing __setattr__
                self.wrapped_targets.discard(target)
                self.skipped[class_target] = f"class attributes cannot be replaced ({_describe(exc)}); {patched} of {planned}+ methods instrumented"
                return

    def _belongs(self, module_name: Any) -> bool:
        return isinstance(module_name, str) and module_matches(module_name, self.packages)

    def _patch(self, owner: Any, name: str, replacement: Any) -> None:
        original = _raw_attribute(owner, name)
        setattr(owner, name, replacement)
        self._patches.append((owner, name, original, replacement))

    def _wrapper_for(self, original: Callable[..., Any], target: str, kind: str, owner: type | None) -> Callable[..., Any]:
        with _WRAPPERS_LOCK:
            wrapper = _WRAPPERS.get(id(original))
            if wrapper is None or wrapper.__dict__.get(WRAPPED_MARKER) is not original:
                wrapper = _make_wrapper(original, target, kind, owner)
                _WRAPPERS[id(original)] = wrapper  # the wrapper keeps `original` alive, so the id stays unique
        self.wrapped_targets.add(target)
        return wrapper


def _describe(exc: BaseException) -> str:
    try:
        return f"{type(exc).__name__}: {exc}"
    except Exception:
        return type(exc).__name__


# ---------------------------------------------------------------------------
# The wrapper trampoline
#
# Wrapper frames sit between the caller and the library. A library warning
# issued with ``warnings.warn(..., stacklevel=2)`` would then be attributed to
# SAMANTA's frame instead of the caller, changing which filters apply (e.g.
# DeprecationWarning visibility in ``__main__``) and where the warning points.
# CPython's warnings machinery skips frames whose code filename contains both
# "importlib" and "_bootstrap" when walking ``stacklevel`` (this is how it
# hides the import system). The wrapper code is compiled under such a filename
# and calls the library directly from that frame, so attribution is unchanged.
# Verified by tests/test_recorder.py::test_warning_stacklevel_points_at_caller.
# The source is registered with linecache so tracebacks stay readable.
# ---------------------------------------------------------------------------

TRAMPOLINE_FILENAME = "<samanta-wrapper (importlib._bootstrap-style frame: skipped by warnings stacklevel)>"

_TRAMPOLINE_SOURCE = '''
def make_wrapper(original, target, kind, owner, target_module, current, is_suppressed, getframe, WarningCapture, perf_counter):
    def wrapper(*args, **kwargs):
        instrumenter = current[0]
        if instrumenter is not None and instrumenter.accepts(target_module) and not is_suppressed():
            caller = getframe(1)
            if instrumenter.classifier.is_first_party(caller.f_code.co_filename):
                handler = instrumenter.handler
                token = handler.before(original, target, kind, owner, args, kwargs, caller)
                if token.is_async:
                    return run_async(handler, token, original, args, kwargs, perf_counter)
                capture = WarningCapture(token.capture_warnings, keep_errors=True)
                value = error = None
                start = perf_counter()
                with capture:
                    try:
                        value = original(*args, **kwargs)  # the library call, made from this frame
                    except BaseException as exc:
                        error = exc
                value = handler.after(token, value, error, capture, perf_counter() - start)
                if error is not None:
                    try:
                        raise error
                    finally:
                        error = None
                return value
        return original(*args, **kwargs)
    return wrapper


async def run_async(handler, token, original, args, kwargs, perf_counter):
    start = perf_counter()
    try:
        value = await original(*args, **kwargs)
    except BaseException as exc:
        handler.after(token, None, exc, None, perf_counter() - start)
        raise
    return handler.after(token, value, None, None, perf_counter() - start)


# Generator proxies: forward next/send/throw/close to the library generator and
# report each step to ``stream``. They live in this file so that warnings
# raised inside the generator body keep pointing at the consuming code.
def proxy_generator(gen, stream):
    sent = None
    thrown = None
    while True:
        stream.resume()
        try:
            if thrown is not None:
                exc, thrown = thrown, None
                value = gen.throw(exc)
            else:
                value = gen.send(sent)
        except StopIteration as stop:
            stream.finish("returned", stop.value)
            return stop.value
        except BaseException as exc:
            stream.finish("raised", exc)
            raise
        stream.pause(value)
        try:
            sent = yield value
        except GeneratorExit:
            stream.closed()
            gen.close()
            raise
        except BaseException as exc:
            stream.interaction("throw", exc)
            thrown = exc
        else:
            if sent is not None:
                stream.interaction("send", sent)


async def proxy_async_generator(agen, stream):
    sent = None
    thrown = None
    while True:
        stream.resume()
        try:
            if thrown is not None:
                exc, thrown = thrown, None
                value = await agen.athrow(exc)
            else:
                value = await agen.asend(sent)
        except StopAsyncIteration:
            stream.finish("returned", None)
            return
        except BaseException as exc:
            stream.finish("raised", exc)
            raise
        stream.pause(value)
        try:
            sent = yield value
        except GeneratorExit:
            stream.closed()
            await agen.aclose()
            raise
        except BaseException as exc:
            stream.interaction("throw", exc)
            thrown = exc
        else:
            if sent is not None:
                stream.interaction("send", sent)
'''


def _load_trampoline() -> dict[str, Any]:
    import linecache

    namespace: dict[str, Any] = {"__name__": "samanta._wrapper"}
    exec(compile(_TRAMPOLINE_SOURCE, TRAMPOLINE_FILENAME, "exec"), namespace)
    lines = _TRAMPOLINE_SOURCE.splitlines(keepends=True)
    linecache.cache[TRAMPOLINE_FILENAME] = (len(_TRAMPOLINE_SOURCE), None, lines, TRAMPOLINE_FILENAME)
    return namespace


_TRAMPOLINE = _load_trampoline()
_make_trampoline = _TRAMPOLINE["make_wrapper"]
proxy_generator: Callable[..., Any] = _TRAMPOLINE["proxy_generator"]
proxy_async_generator: Callable[..., Any] = _TRAMPOLINE["proxy_async_generator"]


def _make_wrapper(original: Callable[..., Any], target: str, kind: str, owner: type | None) -> Callable[..., Any]:
    import time

    from samanta.core.outcome import WarningCapture

    wrapper = _make_trampoline(
        original, target, kind, owner, target.partition(":")[0], _CURRENT,
        _is_suppressed, sys._getframe, WarningCapture, time.perf_counter,
    )
    try:
        functools.update_wrapper(wrapper, original)
    except (AttributeError, TypeError):
        wrapper.__name__ = getattr(original, "__name__", "wrapper")
    setattr(wrapper, WRAPPED_MARKER, original)
    if inspect.iscoroutinefunction(original) and hasattr(inspect, "markcoroutinefunction"):
        inspect.markcoroutinefunction(wrapper)  # Python 3.12+: keep iscoroutinefunction() truthful
    return wrapper


_ATTRIBUTION_CHECK: list[str | None] = []


def warning_attribution_problem() -> str | None:
    """Check, once per process, that wrappers keep warning attribution intact.

    The trampoline relies on a CPython implementation detail (see above). If
    an interpreter stops skipping its frame, warnings raised by wrapped
    library code with ``stacklevel=2`` would point at SAMANTA and be filtered
    as if raised there. Returns a description of the problem, or ``None``.
    """
    if _ATTRIBUTION_CHECK:
        return _ATTRIBUTION_CHECK[0]
    import warnings

    def library_function() -> None:
        warnings.warn("samanta attribution probe", UserWarning, stacklevel=2)

    wrapper = _make_wrapper(library_function, "samanta.probe:library_function", "function", None)
    expected = warning_attribution_problem.__code__.co_filename
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        wrapper()  # this line is the "caller" the warning must point at
    found = caught[0].filename if caught else None
    problem = None
    if found != expected:
        problem = (
            f"this interpreter ({sys.implementation.name} {sys.version.split()[0]}) attributes library warnings to "
            f"{found!r} instead of the calling code; warnings filters keyed on the caller's module may behave "
            "differently while recording"
        )
    _ATTRIBUTION_CHECK.append(problem)
    return problem


def _function_target(func: Callable[..., Any]) -> str:
    return f"{getattr(func, '__module__', '?')}:{getattr(func, '__qualname__', getattr(func, '__name__', '?'))}"


def _raw_attribute(owner: Any, name: str) -> Any:
    namespace = owner.__dict__ if isinstance(owner, type) else vars(owner)
    return namespace.get(name)


def _owner_name(owner: Any) -> str:
    if isinstance(owner, type):
        return f"{owner.__module__}.{owner.__qualname__}"
    return getattr(owner, "__name__", repr(owner))


class _InstrumentingFinder(importlib.abc.MetaPathFinder):
    """Meta path finder that instruments matching modules after they execute."""

    def __init__(self, instrumenter: Instrumenter) -> None:
        self._instrumenter = instrumenter
        self._local = threading.local()

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        instrumenter = self._instrumenter
        if not instrumenter.active or not module_matches(fullname, instrumenter.packages):
            return None
        if getattr(self._local, "searching", False):
            return None
        self._local.searching = True
        try:
            spec = self._find_with_other_finders(fullname, path, target)
        finally:
            self._local.searching = False
        if spec is None or spec.loader is None:
            return spec
        loader = spec.loader
        original_exec = getattr(loader, "exec_module", None)
        if original_exec is None:
            instrumenter.skipped[fullname] = f"loader {type(loader).__name__} has no exec_module(); module not instrumented"
            return spec

        def exec_module(module: types.ModuleType) -> None:
            try:
                del loader.exec_module  # one-shot: restore the class method
            except AttributeError:
                pass
            original_exec(module)
            try:
                instrumenter.instrument_module(module, executed=True)
            except Exception as exc:  # never let SAMANTA break the user's import
                instrumenter.skipped[fullname] = f"instrumentation failed ({_describe(exc)}); module not instrumented"

        try:
            loader.exec_module = exec_module
        except (AttributeError, TypeError) as exc:
            instrumenter.skipped[fullname] = f"loader {type(loader).__name__} cannot be hooked ({exc}); module not instrumented"
        return spec

    def _find_with_other_finders(self, fullname: str, path: Any, target: Any) -> Any:
        for finder in sys.meta_path:
            if finder is self:
                continue
            find_spec = getattr(finder, "find_spec", None)
            if find_spec is None:
                continue
            spec = find_spec(fullname, path, target)
            if spec is not None:
                return spec
        return None
