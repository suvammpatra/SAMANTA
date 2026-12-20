"""Executing a call while capturing its result, exception and warnings.

Warnings semantics
------------------
SAMANTA records *every* warning a third-party call raises, including ones the
active filters would hide, so recordings and replays are comparable no matter
how the program configured its filters.

* While a recorded call runs, filters with action ``"error"`` stay in force
  (so a warning that would raise still raises inside the library, exactly as
  without SAMANTA) and every other filter action is turned into ``"always"``.
* After the call, each captured warning is re-issued at its original
  location under the program's real filters (see :class:`WarningDisplay` for
  how once-per-location semantics are kept). What the user sees, and how
  often, is therefore what they would have seen without SAMANTA.
* Filters that the library itself installs during the call (e.g. while lazily
  importing a submodule) are kept.

``warnings`` state is process-global: only one thread captures at a time;
calls in other threads during that window run uncaptured and are marked
``"warnings": null`` in the tape. Warnings that *other* threads raise while a
call is being captured are not attributed to that call: they are handed back
as :attr:`WarningCapture.foreign` and re-issued under the real filters.
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from samanta.core.serializer import Encoder, qualified_name, safe_str

_WARNINGS_LOCK = threading.RLock()


@dataclass
class CallResult:
    value: Any
    exception: BaseException | None
    warnings: list[warnings.WarningMessage] | None  # None = not captured
    duration: float


class WarningCapture:
    """Context manager capturing all warnings raised inside it.

    ``keep_errors=True`` (recording) preserves ``"error"`` filters; replay uses
    ``keep_errors=False`` so every warning is captured and none raises.
    """

    def __init__(self, enabled: bool, keep_errors: bool) -> None:
        self.enabled = enabled
        self.keep_errors = keep_errors
        self.captured: list[warnings.WarningMessage] | None = None
        self.foreign: list[warnings.WarningMessage] = []
        self.added_filters: list[tuple[Any, ...]] = []
        self._acquired = False

    def __enter__(self) -> WarningCapture:
        if not self.enabled or not _WARNINGS_LOCK.acquire(blocking=False):
            return self
        self._acquired = True
        try:
            # Not record=True: that would collect warnings from every thread. A
            # showwarning hook (public API, restored by catch_warnings) lets us
            # tell this thread's warnings from those of other threads.
            self._manager = warnings.catch_warnings()
            self._manager.__enter__()
            self._log: list[warnings.WarningMessage] = []
            owner = threading.get_ident()
            log, foreign = self._log, self.foreign

            def collect(message: Any, category: Any, filename: Any, lineno: Any, file: Any = None, line: Any = None) -> None:
                item = warnings.WarningMessage(message, category, filename, lineno, file, line)
                (log if threading.get_ident() == owner else foreign).append(item)

            warnings.showwarning = collect
            if self.keep_errors:
                rewritten = [f if f[0] == "error" else ("always", *f[1:]) for f in warnings.filters]
                warnings.filters[:] = rewritten
                warnings.simplefilter("always", append=True)  # catch-all; also refreshes filter caches
            else:
                warnings.simplefilter("always")
            self._installed = list(warnings.filters)
        except BaseException:
            _WARNINGS_LOCK.release()
            self._acquired = False
            raise
        return self

    def __exit__(self, *exc_info: object) -> None:
        if not self._acquired:
            return
        try:
            current = list(warnings.filters)
            self.added_filters = [f for f in current if f not in self._installed]
            self._manager.__exit__(*exc_info)
            self.captured = list(self._log)
            for item in reversed(self.added_filters):
                _add_filter(item)
        finally:
            _WARNINGS_LOCK.release()


def _add_filter(item: tuple[Any, ...]) -> None:
    """Re-install a filter the library added during a captured call."""
    action, message, category, module, lineno = item
    warnings.filterwarnings(
        action,
        message=message.pattern if isinstance(message, re.Pattern) else (message or ""),
        category=category,
        module=module.pattern if isinstance(module, re.Pattern) else (module or ""),
        lineno=lineno,
    )


def invoke(
    func: Callable[..., Any],
    args: tuple[Any, ...] | list[Any],
    kwargs: dict[str, Any],
    capture_warnings: bool,
    then: Callable[[Any], Any] | None = None,
) -> CallResult:
    """Call ``func`` (used by replay) capturing every warning. Never raises the call's exception.

    ``then`` post-processes the returned value inside the same capture (e.g.
    awaiting a coroutine); an exception it raises is the call's outcome.
    """
    capture = WarningCapture(capture_warnings, keep_errors=False)
    start = time.perf_counter()
    value: Any = None
    error: BaseException | None = None
    with capture:
        try:
            value = func(*args, **kwargs)
            if then is not None:
                value = then(value)
        except BaseException as exc:  # recorded as the outcome
            error = exc
    return CallResult(value, error, capture.captured, time.perf_counter() - start)


class WarningDisplay:
    """Re-issues captured warnings as the program's real filters dictate.

    Entering a capture changes the warnings filters, which makes CPython reset
    every module's ``__warningregistry__``. The "default", "module" and "once"
    actions (show once per location / module / process) are therefore applied
    here, with registries owned by this object, before handing the warning to
    :func:`warnings.warn_explicit` for display. "error" raises, "ignore" drops,
    "always" shows, as usual.
    """

    def __init__(self, on_error: Callable[[BaseException], None] | None = None) -> None:
        self._seen: set[tuple[Any, ...]] = set()
        self._lock = threading.Lock()
        self._on_error = on_error

    def show(self, captured: list[warnings.WarningMessage] | None) -> None:
        if not captured:
            return
        for message in captured:
            self._show_one(message)

    def _show_one(self, message: warnings.WarningMessage) -> None:
        category = message.category
        try:
            text = str(message.message)
            module_name, _ = _module_for_file(message.filename)
            module = module_name or _module_from_filename(message.filename)
            action = _filter_action(text, category, module, message.lineno)
        except Exception as exc:  # SAMANTA bug: report it, and show the warning rather than lose it
            if self._on_error is not None:
                self._on_error(exc)
            warnings.warn_explicit(message.message, category, message.filename, message.lineno)
            return
        if action == "ignore":
            return
        if action in ("default", "module", "once"):
            if action == "default":
                key: tuple[Any, ...] = ("default", module, text, category, message.lineno)
            elif action == "module":
                key = ("module", module, text, category)
            else:
                key = ("once", text, category)
            with self._lock:
                if key in self._seen:
                    return
                self._seen.add(key)
        # The filters decide again inside warn_explicit; with registry=None the
        # dedup actions display unconditionally, which is what we decided above.
        warnings.warn_explicit(
            message.message, category, message.filename, message.lineno,
            module=module, registry=None, source=getattr(message, "source", None),
        )


def _filter_action(text: str, category: type[Warning], module: str, lineno: int) -> str:
    for action, message_re, filter_category, module_re, filter_lineno in warnings.filters:
        if (
            _field_matches(message_re, text)
            and issubclass(category, filter_category)
            and _field_matches(module_re, module)
            and (filter_lineno == 0 or filter_lineno == lineno)
        ):
            return action
    return getattr(warnings, "defaultaction", "default")


def _field_matches(pattern: Any, value: str) -> bool:
    # Filters hold None (match all), a compiled regex (filterwarnings) or a plain
    # string requiring an exact match (CPython's built-in default filters).
    if pattern is None:
        return True
    if isinstance(pattern, str):
        return pattern == value
    return pattern.match(value) is not None


def _module_from_filename(filename: str) -> str:
    # Mirrors warnings.warn_explicit's fallback when the module is unknown.
    module = filename or "<unknown>"
    return module[:-3] if module[-3:].lower() == ".py" else module


def _module_for_file(filename: str) -> tuple[str | None, dict[str, Any] | None]:
    """The imported module whose source is ``filename`` (``__main__`` first), if any."""
    try:
        target = os.path.normcase(os.path.abspath(filename))
    except (TypeError, ValueError):
        return None, None
    main = sys.modules.get("__main__")
    candidates = [("__main__", main)] if main is not None else []
    candidates += list(sys.modules.items())
    for name, module in candidates:
        location = getattr(module, "__file__", None)
        if isinstance(location, str):
            try:
                if os.path.normcase(os.path.abspath(location)) == target:
                    return name, vars(module)
            except (TypeError, ValueError):
                continue
    return None, None


def encode_outcome(result: CallResult, encoder: Encoder, *, value: Any = None, use_value: bool = False) -> dict[str, Any]:
    if result.exception is not None:
        return {"status": "raised", "exception": encoder.encode(result.exception)}
    return {"status": "returned", "value": encoder.encode(value if use_value else result.value)}


def encode_warnings(captured: list[warnings.WarningMessage] | None, encoder: Encoder) -> list[dict[str, Any]] | None:
    if captured is None:
        return None
    return [
        {
            "category": qualified_name(item.category),
            "message": encoder.scrub(safe_str(item.message, encoder.limits.max_repr)),
            "filename": str(item.filename),
            "lineno": item.lineno,
        }
        for item in captured
    ]
