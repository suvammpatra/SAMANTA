# Replay safety

Replay re-executes library calls with recorded arguments. A recorded
`requests.post`, `shutil.rmtree` or `cursor.execute("DELETE ...")` would do
that again. This page explains what SAMANTA does to prevent that, the
evidence it is based on, and what it cannot see.

**Summary:** SAMANTA observes each call's side effects while recording, skips
calls with side effects during replay unless you allow them, and blocks
disallowed operations that a replayed call attempts anyway. The mechanism is
CPython's audit hooks (PEP 578). It covers what CPython itself audits. It is
a safety net for trusted tapes, **not a sandbox**: native code that does its
own I/O, and threads the library starts, are outside its view.

## Categories

| category | audit events (examples) | replay default |
| --- | --- | --- |
| `file-read` | `open` in read mode | allowed |
| `file-write` | `open` with `w`/`a`/`x`/`+` or `O_WRONLY`/`O_RDWR`/`O_CREAT`/`O_TRUNC`/`O_APPEND`; `os.remove`, `os.rename`, `os.mkdir`, `os.rmdir`, `os.chmod`, `os.truncate`, `shutil.*`, ... | blocked |
| `network` | `socket.connect`, `socket.bind`, `socket.sendto`, `socket.getaddrinfo`, `socket.gethostbyname`, `urllib.Request`, `http.client.connect`, ... | blocked |
| `subprocess` | `subprocess.Popen`, `os.system`, `os.exec*`, `os.spawn*`, `os.posix_spawn`, `os.startfile`, `os.fork`, `os.kill`, ... | blocked |
| `database` | `sqlite3.connect` | blocked |
| `environment` | `os.putenv`, `os.unsetenv` (what `os.environ[...] = ...` triggers) | blocked |

Events coming from the import system (writing `.pyc` files, reading module
sources during a lazy import) are ignored: they are not the call's
behaviour, and on Python 3.11 they otherwise showed up as file writes inside
an unrelated socket call.

## During recording

While a recorded call runs, an `EffectMonitor` collects the categories it
triggers (count and up to three scrubbed examples, e.g. `open /tmp/x (w)`).
The tape stores them per call:

```json
"effects": {"file-write": {"count": 1, "examples": ["open /tmp/out.txt (w)"]}}
```

`{}` means "observed, none". `null` means "not captured": async calls (their
effects would interleave with other tasks) or `capture_effects = false`.
Nested recorded calls (callbacks) count towards every enclosing call.
`samanta report` shows how many calls performed each category.

## During replay

1. **Policy (before running):** a call whose recorded effects include a
   category that is not allowed is skipped, with the category, an example
   and the flag to allow it:
   `side effects not allowed during replay: file-write (1x, e.g. open /tmp/out.txt (w)); use --allow file-write to replay it`.
2. **Guard (while running):** the call runs under a monitor that blocks
   every disallowed category. The audit hook raises `SideEffectBlocked`
   (a `PermissionError`) *before* the operation happens, so the file is not
   removed, the connection not attempted, the process not started, the
   database not created.
3. **Verdict:** if the recording knew the call's effects and the blocked
   category was not among them, the library now does something it did not
   do before. That is reported as `CHANGED` with an `effects` difference.
   If the recording has no effect data, the call is reported as `BLOCKED`.
4. **Comparison:** effect categories (except `file-read`) are part of the
   compared behaviour when both sides have them.

`--allow file-write --allow network` (or `--allow all`) widens the policy.
File reads are always allowed by the CLI; through the Python API,
`replay_tape(tape, allow=...)` takes the full set.

## Evidence

`docs/experiments/audit_hook_probe.py` performs each operation with a probe
hook installed, then repeats the dangerous ones with blocking enabled.
Output on CPython 3.13.9, Windows 11 (3.11.18 and 3.14.5 gave the same
events, except that 3.14 adds `os.walk` under `shutil.rmtree` and 3.11 showed
import-system `open`/`os.rename` events that are now filtered):

```
open read                    completed                                     events=['open']
open write                   completed                                     events=['open']
os.open O_CREAT              completed                                     events=['open']
os.remove                    completed                                     events=['os.remove']
os.rename                    completed                                     events=['os.rename']
os.mkdir                     completed                                     events=['os.mkdir']
shutil.rmtree                completed                                     events=['os.rmdir', 'os.walk', 'shutil.rmtree']
Path.unlink                  completed                                     events=['os.remove']
socket connect (refused)     failed normally (TimeoutError)                events=['open', 'socket.__new__', 'socket.connect', 'socket.getaddrinfo']
getaddrinfo                  completed                                     events=['socket.getaddrinfo']
subprocess.run               completed                                     events=['subprocess.Popen']
os.system                    completed                                     events=['os.system']
sqlite3.connect              completed                                     events=['sqlite3.connect', 'sqlite3.connect/handle']
os.putenv via environ        completed                                     events=['os.putenv']
--- with blocking enabled ---
BLOCK os.remove              ABORTED (blocked os.remove)                   events=['open', 'os.remove']
    keep.txt still exists: True
BLOCK socket connect         ABORTED (blocked socket.getaddrinfo)          events=['socket.getaddrinfo']
BLOCK subprocess.run         ABORTED (blocked subprocess.Popen)            events=['subprocess.Popen']
BLOCK sqlite3.connect        ABORTED (blocked sqlite3.connect)             events=['sqlite3.connect']
    db2.sqlite created: False
```

The test suite checks the same end to end (`tests/test_replay_safety.py`):
a library that newly connects to a socket, starts a subprocess, creates a
SQLite database or deletes a file during replay is reported as `CHANGED`
and the operation does not happen.

## What the guard cannot see

These are real gaps, not theoretical ones:

* **Native code doing its own I/O.** Audit events are raised by CPython's
  own implementations. A C extension that talks to the OS directly is
  invisible: `psycopg2`/`asyncpg`-style drivers using libpq's sockets,
  `pycurl`/libcurl, database drivers other than `sqlite3`, `grpc`, most
  cloud SDK transports built on C libraries, and anything through `ctypes`
  or `cffi` calling libc. Such calls record `{}` effects and replay
  unguarded.
* **Writes on already-open handles.** Opening is audited, writing is not:
  `os.write(fd, ...)`, `socket.send` / `sendall` on a socket connected
  before the call, `mmap` writes, a file object the library opened earlier.
  Effects show up only for the call that opened the handle.
* **Other threads and processes.** Monitors are per thread. Effects of
  threads or processes a library starts are not attributed to the call
  during recording and **not blocked** during replay. A library that does
  its I/O on a background thread (some HTTP clients, telemetry, connection
  pools) escapes the guard.
* **Async calls.** Not replayed at all; their effects are not recorded.
* **Code that catches the guard's exception.** `SideEffectBlocked` is a
  `PermissionError`. A library that catches `OSError` and carries on will
  not perform the operation, but may return a fallback result; SAMANTA
  still records that something was blocked and reports the call.
* **Not a security boundary.** A tape crafted by an attacker cannot name
  targets outside its recorded packages, cannot make decoding import or
  call anything, and is validated on load. But replay still runs library
  functions with attacker-chosen arguments in your process, and audit hooks
  can be bypassed by code that is already running. Only replay tapes you
  trust. For untrusted input, use OS-level isolation (a container or VM).

## Process isolation

`--isolate` runs replay in a child process and `--timeout` bounds each call.
It protects the SAMANTA process and its report from crashes
(`os._exit`, segfaults in C extensions), hangs and corrupted global state;
the guard above is active inside the child as well. It does **not** add a
security boundary: the child runs as the same user with the same file
system, network and environment. See "Process isolation" in
[architecture.md](architecture.md) for the protocol and measured cost.
