"""Side-effect detection probe: which audit events (PEP 578) do common operations raise,
and does raising inside an audit hook abort the operation?

Run with:  python docs/experiments/audit_hook_probe.py
Output from real runs is summarised in docs/replay-safety.md.
"""

from __future__ import annotations

import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

INTERESTING = (
    "open", "os.", "shutil.", "socket.", "subprocess.", "sqlite3.", "ctypes.", "urllib.", "http.",
)
seen: list[tuple[str, str]] = []
blocking = threading.local()


class Blocked(PermissionError):
    pass


def hook(event: str, args: tuple) -> None:
    if not event.startswith(INTERESTING) or event in ("os.listdir", "os.scandir"):
        return
    label = getattr(blocking, "label", None)
    if label is not None:
        seen.append((label, event))
        if getattr(blocking, "block", False) and event != "open":
            raise Blocked(f"blocked {event}")


sys.addaudithook(hook)


def observe(label: str, func, block: bool = False) -> None:
    blocking.label, blocking.block = label, block
    try:
        func()
        outcome = "completed"
    except Blocked as exc:
        outcome = f"ABORTED ({exc})"
    except OSError as exc:
        outcome = f"failed normally ({type(exc).__name__})"
    finally:
        blocking.label = None
    events = sorted({event for who, event in seen if who == label})
    print(f"{label:<28} {outcome:<45} events={events}")


tmp = Path(tempfile.mkdtemp(prefix="samanta-audit-"))
print(f"Python {sys.version.split()[0]} on {sys.platform}")
observe("open read", lambda: (tmp / "r.txt").write_text("x") and open(tmp / "r.txt").read())
observe("open write", lambda: open(tmp / "w.txt", "w").close())
observe("os.open O_CREAT", lambda: os.close(os.open(tmp / "o.txt", os.O_CREAT | os.O_WRONLY)))
observe("os.remove", lambda: os.remove(tmp / "w.txt"))
observe("os.rename", lambda: os.rename(tmp / "o.txt", tmp / "o2.txt"))
observe("os.mkdir", lambda: os.mkdir(tmp / "d"))
observe("shutil.rmtree", lambda: shutil.rmtree(tmp / "d"))
observe("Path.unlink", lambda: (tmp / "o2.txt").unlink())
observe("socket connect (refused)", lambda: socket.create_connection(("127.0.0.1", 9), timeout=0.5))
observe("getaddrinfo", lambda: socket.getaddrinfo("localhost", 80))
observe("subprocess.run", lambda: subprocess.run([sys.executable, "-c", "pass"], check=True))
observe("os.system", lambda: os.system("exit 0"))
observe("sqlite3.connect", lambda: sqlite3.connect(tmp / "db.sqlite").close())
observe("os.putenv via environ", lambda: os.environ.__setitem__("SAMANTA_PROBE", "1"))
print("--- with blocking enabled ---")
observe("BLOCK os.remove", lambda: (tmp / "keep.txt").write_text("x") and os.remove(tmp / "keep.txt"), block=True)
print("    keep.txt still exists:", (tmp / "keep.txt").exists())
observe("BLOCK socket connect", lambda: socket.create_connection(("127.0.0.1", 9), timeout=0.5), block=True)
observe("BLOCK subprocess.run", lambda: subprocess.run([sys.executable, "-c", "pass"], check=True), block=True)
observe("BLOCK sqlite3.connect", lambda: sqlite3.connect(tmp / "db2.sqlite"), block=True)
print("    db2.sqlite created:", (tmp / "db2.sqlite").exists())
