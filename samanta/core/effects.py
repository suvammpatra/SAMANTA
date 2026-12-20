"""Side-effect observation and blocking via Python audit hooks (PEP 578).

Recording: every recorded call notes which kinds of side effects happened
while it ran (in the same thread): file reads, file writes, network access,
subprocesses, databases, environment changes.

Replay: calls whose recording shows disallowed side effects are skipped, and
a guard aborts disallowed operations attempted during replay by raising
:class:`SideEffectBlocked` from the audit hook (the triggering operation does
not happen). Evidence: docs/experiments/audit_hook_probe.py.

Threads: during recording, effects are attributed to the call running in
the same thread; threads a call starts are counted (``threads_started``) but
their effects are not attributed. Thread starts come from the
``_thread.start_new_thread`` / ``start_joinable_thread`` audit events
(3.12+); on 3.11, which has none, ``threading`` is made to raise the 3.12
event (see :func:`_add_thread_start_event`). During replay a *background guard*
(:func:`background_guard`) also polices every other thread of the process
for the whole replay, so a library thread cannot perform a blocked operation
either; threads still running after replay ends are reported.

``native`` is informational: loading or calling C code through ``ctypes``
is noted (never blocked), because effects of native code are invisible here.

Coverage limits (documented in docs/replay-safety.md): only operations that
raise audit events are seen, i.e. those going through CPython's standard
library (``open``, ``os``, ``shutil``, ``socket``, ``subprocess``, ``sqlite3``,
...). Native code doing its own I/O (e.g. a C database driver such as libpq,
or libcurl) is invisible, as are writes on files and sockets that were already
open. This is a safety net, not a security sandbox.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable, Iterable
from typing import Any

FILE_READ = "file-read"
FILE_WRITE = "file-write"
NETWORK = "network"
SUBPROCESS = "subprocess"
DATABASE = "database"
ENVIRONMENT = "environment"
NATIVE = "native"

CATEGORIES = (FILE_READ, FILE_WRITE, NETWORK, SUBPROCESS, DATABASE, ENVIRONMENT, NATIVE)
# Categories noted but never blocked or compared: file reads happen incidentally
# (imports, caches); native = ctypes use, reported so users know effects may be invisible.
INFORMATIONAL = frozenset({FILE_READ, NATIVE})
DEFAULT_REPLAY_ALLOW = frozenset({FILE_READ, NATIVE})
MAX_EXAMPLES = 3

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def _describe_path(value: Any) -> str:
    try:
        return os.fsdecode(value) if not isinstance(value, int) else f"fd {value}"
    except (TypeError, ValueError):
        return repr(value)


def _open(args: tuple[Any, ...]) -> tuple[str, str] | None:
    path = args[0] if args else None
    mode = args[1] if len(args) > 1 else None
    flags = args[2] if len(args) > 2 else 0
    if isinstance(path, int):
        return None  # wrapping an existing file descriptor: no new access
    if isinstance(mode, str):
        writes = any(ch in mode for ch in "wax+")
    else:
        writes = isinstance(flags, int) and bool(flags & _WRITE_FLAGS)
    return (FILE_WRITE if writes else FILE_READ), f"open {_describe_path(path)} ({mode or 'flags'})"


def _first_arg(category: str) -> Callable[[str, tuple[Any, ...]], tuple[str, str]]:
    def describe(event: str, args: tuple[Any, ...]) -> tuple[str, str]:
        detail = _describe_path(args[0]) if args and isinstance(args[0], (str, bytes, os.PathLike)) else repr(args[:2])[:200]
        return category, f"{event} {detail}"

    return describe


def _network(event: str, args: tuple[Any, ...]) -> tuple[str, str]:
    shown = args[1:] if event.startswith("socket.") and args and not isinstance(args[0], (str, bytes)) else args
    return NETWORK, f"{event} {repr(shown[:2])[:200]}"


_FILE_WRITE_EVENTS = (
    "os.remove", "os.rmdir", "os.rename", "os.mkdir", "os.chmod", "os.chown", "os.link", "os.symlink",
    "os.truncate", "os.utime", "os.chflags", "os.lchflags", "os.setxattr", "os.removexattr",
    "shutil.rmtree", "shutil.move", "shutil.copyfile", "shutil.copymode", "shutil.copystat",
    "shutil.copytree", "shutil.chown", "shutil.make_archive", "shutil.unpack_archive",
)
_NETWORK_EVENTS = (
    "socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg", "socket.getaddrinfo",
    "socket.gethostbyname", "socket.gethostbyname_ex", "socket.gethostbyaddr", "socket.getnameinfo",
    "urllib.Request", "http.client.connect", "ftplib.connect", "smtplib.connect", "poplib.connect",
    "imaplib.open", "nntplib.connect", "telnetlib.Telnet.open", "webbrowser.open",
)
_SUBPROCESS_EVENTS = (
    "subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.startfile",
    "os.fork", "os.forkpty", "os.kill", "os.killpg", "pty.spawn",
)

_CLASSIFIERS: dict[str, Callable[[str, tuple[Any, ...]], tuple[str, str] | None]] = {"open": lambda e, a: _open(a)}
_CLASSIFIERS.update({event: _first_arg(FILE_WRITE) for event in _FILE_WRITE_EVENTS})
_CLASSIFIERS.update({event: _network for event in _NETWORK_EVENTS})
_CLASSIFIERS.update({event: _first_arg(SUBPROCESS) for event in _SUBPROCESS_EVENTS})
_CLASSIFIERS.update({"sqlite3.connect": _first_arg(DATABASE)})
_CLASSIFIERS.update({event: _first_arg(ENVIRONMENT) for event in ("os.putenv", "os.unsetenv")})
_CLASSIFIERS.update({
    event: (lambda e, a: (NATIVE, f"{e} {repr(a[:2])[:200]}"))
    for event in ("ctypes.dlopen", "ctypes.dlsym", "ctypes.dlsym/handle", "ctypes.call_function", "ctypes.string_at", "ctypes.wstring_at", "ctypes.cdata")
})


class SideEffectBlocked(PermissionError):
    """Raised inside a replayed call when it attempts a side effect that is not allowed."""


class EffectMonitor:
    """Collects side effects observed while active; optionally blocks some categories."""

    def __init__(self, block: Iterable[str] = ()) -> None:
        self.block = frozenset(block)
        self.observed: dict[str, dict[str, Any]] = {}
        self.blocked: list[str] = []
        self.threads_started = 0  # from audit events (Python 3.12+ raise them)

    def note(self, category: str, detail: str) -> None:
        entry = self.observed.setdefault(category, {"count": 0, "examples": []})
        entry["count"] += 1
        if len(entry["examples"]) < MAX_EXAMPLES and detail not in entry["examples"]:
            entry["examples"].append(detail)

    def categories(self) -> set[str]:
        return set(self.observed)


_local = threading.local()
_install_lock = threading.Lock()
_installed = False


# The background guard (at most one): (owner thread id, monitor). It applies
# to every thread except its owner while no thread-local monitor is active there.
_BACKGROUND: list[tuple[int, EffectMonitor] | None] = [None]


# Thread creation: 3.12 raises _thread.start_new_thread, 3.13+ _thread.start_joinable_thread, 3.11 neither.
_THREAD_EVENTS = frozenset({"_thread.start_new_thread", "_thread.start_joinable_thread"})


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if event in _THREAD_EVENTS:
        for monitor in getattr(_local, "stack", None) or ():
            monitor.threads_started += 1
        return
    classify = _CLASSIFIERS.get(event)
    if classify is None:
        return
    stack = getattr(_local, "stack", None)
    if not stack:
        background = _BACKGROUND[0]
        if background is None or background[0] == threading.get_ident():
            return
        stack = [background[1]]
    if getattr(_local, "in_hook", False):
        return
    _local.in_hook = True
    try:
        if _from_import_system():
            return  # bytecode caching, module loading: not the library's behaviour
        found = classify(event, args)
        if found is None:
            return
        category, detail = found
        for monitor in stack:
            monitor.note(category, detail)
        innermost = stack[-1]
        if category in innermost.block:
            innermost.blocked.append(f"{category}: {detail}")
            raise SideEffectBlocked(f"SAMANTA replay blocked a side effect ({category}): {detail}")
    finally:
        _local.in_hook = False


def _from_import_system() -> bool:
    frame = sys._getframe(2)  # 0: this function, 1: _hook, 2: code that triggered the event
    filename = frame.f_code.co_filename if frame is not None else ""
    return filename.startswith("<frozen importlib")


def ensure_installed() -> None:
    """Install the process-wide audit hook once (audit hooks cannot be removed)."""
    global _installed
    with _install_lock:
        if not _installed:
            sys.addaudithook(_hook)
            _add_thread_start_event()
            _installed = True


def _add_thread_start_event() -> None:
    """Python 3.11 raises no audit event when a thread starts (3.12 added
    ``_thread.start_new_thread``). Make ``threading`` raise that event, so a
    thread started *and joined* inside a call is still counted. Threads
    started through ``_thread`` directly remain uncounted on 3.11.
    """
    if sys.version_info >= (3, 12):
        return
    original = getattr(threading, "_start_new_thread", None)
    if original is None or getattr(original, "__samanta_audited__", False):
        return

    def start_new_thread(function: Any, args: Any, kwargs: Any = None) -> Any:
        sys.audit("_thread.start_new_thread", function, args, kwargs)
        return original(function, args) if kwargs is None else original(function, args, kwargs)

    start_new_thread.__samanta_audited__ = True  # type: ignore[attr-defined]
    threading._start_new_thread = start_new_thread  # type: ignore[attr-defined]


class monitoring:
    """Context manager: observe (and optionally block) side effects in this thread."""

    def __init__(self, monitor: EffectMonitor) -> None:
        self.monitor = monitor

    def __enter__(self) -> EffectMonitor:
        ensure_installed()
        stack = getattr(_local, "stack", None)
        if stack is None:
            stack = _local.stack = []
        stack.append(self.monitor)
        return self.monitor

    def __exit__(self, *exc_info: object) -> None:
        pop(self.monitor)


def push(monitor: EffectMonitor) -> None:
    ensure_installed()
    stack = getattr(_local, "stack", None)
    if stack is None:
        stack = _local.stack = []
    stack.append(monitor)


def pop(monitor: EffectMonitor) -> None:
    stack = getattr(_local, "stack", None)
    if stack and stack[-1] is monitor:
        stack.pop()
    elif stack and monitor in stack:
        stack.remove(monitor)


class background_guard:
    """Context manager: observe and block ``monitor.block`` in every *other* thread.

    Used for the duration of a replay so threads started by replayed library
    code are policed too. Only one background guard can be active.
    """

    def __init__(self, monitor: EffectMonitor) -> None:
        self.monitor = monitor

    def __enter__(self) -> EffectMonitor:
        ensure_installed()
        with _install_lock:
            if _BACKGROUND[0] is not None:
                raise RuntimeError("a SAMANTA replay is already guarding this process")
            _BACKGROUND[0] = (threading.get_ident(), self.monitor)
        return self.monitor

    def __exit__(self, *exc_info: object) -> None:
        with _install_lock:
            if _BACKGROUND[0] is not None and _BACKGROUND[0][1] is self.monitor:
                _BACKGROUND[0] = None


def summarize(monitor: EffectMonitor) -> dict[str, dict[str, Any]]:
    return {category: dict(monitor.observed[category]) for category in CATEGORIES if category in monitor.observed}


def describe_effects(effects: dict[str, Any] | None, categories: Iterable[str]) -> str:
    parts = []
    for category in categories:
        entry = (effects or {}).get(category) or {}
        example = (entry.get("examples") or ["?"])[0]
        parts.append(f"{category} ({entry.get('count', '?')}x, e.g. {example})")
    return "; ".join(parts)


def validate_categories(values: Iterable[str]) -> frozenset[str]:
    result = set()
    for value in values:
        if value == "all":
            result.update(CATEGORIES)
        elif value in CATEGORIES:
            result.add(value)
        else:
            raise ValueError(f"unknown side-effect category {value!r}; choose from {', '.join(CATEGORIES)} or 'all'")
    return frozenset(result)
