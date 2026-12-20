"""Instrumentation feasibility probe for SAMANTA.

Run with:  python docs/experiments/instrumentation_probe.py

This script answers concrete questions that decided SAMANTA's recording design.
It builds a throwaway "third-party" package in a temporary directory and
observes what each candidate technique can and cannot see. The output of a
real run is reproduced in docs/architecture.md.
"""

from __future__ import annotations

import functools
import importlib
import sys
import tempfile
import textwrap
from pathlib import Path

LIB_SOURCE = textwrap.dedent(
    '''
    import binascii
    hexlify = binascii.hexlify          # a C function re-exported by the package

    def helper(x):
        return x * 2

    def public(x):
        return helper(x) + 1            # internal call into the same package

    def returns_none():
        return None

    def raises():
        raise ValueError("boom")
    '''
)


def make_lib() -> str:
    root = Path(tempfile.mkdtemp(prefix="samanta-probe-"))
    pkg = root / "probelib"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(LIB_SOURCE, encoding="utf-8")
    sys.path.insert(0, str(root))
    return str(pkg)


def probe_setprofile(lib) -> None:
    print("== sys.setprofile ==")
    events = []

    def profiler(frame, event, arg):
        if event in ("call", "return") and frame.f_code.co_filename.startswith(LIB_DIR):
            events.append((event, frame.f_code.co_name, arg))
        elif event in ("c_call", "c_return") and getattr(arg, "__name__", "") == "hexlify":
            events.append((event, arg.__name__, "<args not provided>"))

    sys.setprofile(profiler)
    try:
        lib.returns_none()
        try:
            lib.raises()
        except ValueError:
            pass
        lib.hexlify(b"ab")
        lib.public(1)
    finally:
        sys.setprofile(None)
    for event in events:
        print("  ", event)
    print("  -> 'return' arg is None both for `return None` and for a raised exception:")
    print("     the profiler cannot tell a None result from an exception.")
    print("  -> C calls are visible but their arguments are not.")
    print("  -> internal helper() call is reported too; filtering needs caller analysis.")


def probe_monitoring(lib) -> None:
    print("== sys.monitoring (PEP 669, Python 3.12+) ==")
    monitoring = getattr(sys, "monitoring", None)
    if monitoring is None:
        print("   not available on this interpreter")
        return
    tool = monitoring.PROFILER_ID
    seen = []

    def on_call(code, offset, callable_, arg0):
        if getattr(callable_, "__name__", "") == "hexlify":
            seen.append(("CALL", callable_.__name__, "arg0=", arg0))
        return None

    monitoring.use_tool_id(tool, "samanta-probe")
    try:
        monitoring.register_callback(tool, monitoring.events.CALL, on_call)
        monitoring.set_events(tool, monitoring.events.CALL)
        lib.hexlify(b"ab", b"-")
    finally:
        monitoring.set_events(tool, 0)
        monitoring.register_callback(tool, monitoring.events.CALL, None)
        monitoring.free_tool_id(tool)
    for item in seen:
        print("  ", item)
    print("  -> CALL events expose only the first argument; full argument lists of")
    print("     C calls are not available. Requires Python 3.12+ (SAMANTA targets 3.11+).")


def probe_wrapping(lib) -> None:
    print("== attribute wrapping with caller-frame filtering ==")
    recorded = []
    early_binding = lib.public  # simulates `from probelib import public` before instrumentation

    def wrap(name):
        original = getattr(lib, name)

        @functools.wraps(original)
        def wrapper(*args, **kwargs):
            caller = sys._getframe(1).f_code.co_filename
            first_party = not caller.startswith(LIB_DIR)
            try:
                result = original(*args, **kwargs)
            except BaseException as exc:
                if first_party:
                    recorded.append((name, args, "raised", type(exc).__name__))
                raise
            if first_party:
                recorded.append((name, args, "returned", result))
            return result

        setattr(lib, name, wrapper)

    for name in ("helper", "public", "returns_none", "raises", "hexlify"):
        wrap(name)

    lib.public(1)
    lib.returns_none()
    try:
        lib.raises()
    except ValueError:
        pass
    lib.hexlify(b"ab", b"-")
    early_binding(5)
    for item in recorded:
        print("  ", item)
    print("  -> full args, return values and exceptions are captured, C functions included.")
    print("  -> internal helper() call filtered out by caller-frame check.")
    print("  -> the reference bound BEFORE wrapping (early_binding(5)) is NOT recorded.")


if __name__ == "__main__":
    LIB_DIR = make_lib()
    probelib = importlib.import_module("probelib")
    print(f"Python {sys.version.split()[0]}")
    probe_setprofile(probelib)
    probe_monitoring(probelib)
    probe_wrapping(probelib)
