# Example: SURFACE and FLOOR

A small service, [`project/app.py`](project/app.py), declares
`tinyhttp>=1.0`. `tinyhttp` is a stand-in library with three versions in
[`releases/`](releases):

| version | what changed |
| --- | --- |
| 1.0 | `get(url)`, `Session` with `get(url)` |
| 1.1 | `get(..., timeout=)`, `Session.close()` |
| 2.0 | `Session.post(...)`, `Response.json()` |

The project calls `tinyhttp.get(..., timeout=2)`, `Session().post(...)` and
`response.json()`. Its true minimum is therefore 2.0, not 1.0.

```console
python run_demo.py
```

The demo builds a wheel for each version into a temporary directory, which
plays the role of an index. It installs 2.0 by putting it on `PYTHONPATH`
together with its metadata, then runs from `project/`:

1. `samanta surface` lists the five `tinyhttp` APIs the project names, each
   found in the installed 2.0, with file:line locations. It also reports
   one unresolved reference, `getattr(tinyhttp, name)` with a computed name,
   which is not guessed. Coverage is 83.3%.
2. `samanta floor --find-links WHEELS --no-cache` reports `TOO_LOW` with an
   inferred floor of 2.0. The evidence: `Session.post` and `Response.json`
   are missing in 1.1, and the `timeout=` keyword of `get` does not exist in
   1.0. The exit code is 1.
3. `samanta floor ... --explain tinyhttp` shows the introduction version of
   every API and what each release says about it.

Nothing contacts the network: `--find-links` reads the local wheels, and
`--no-cache` keeps the demo from writing to your user cache directory. In
a real project, omit both, and FLOOR reads releases from PyPI and caches
them.

See [docs/surface.md](../../docs/surface.md) and [docs/floor.md](../../docs/floor.md).
