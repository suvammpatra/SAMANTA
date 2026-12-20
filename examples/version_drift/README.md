# Example: detecting behaviour drift between library versions

`v1/` and `v2/` contain two releases of a small stand-in library, `driftlib`.
Version 2.0 keeps the same API but changes behaviour:

| call | 1.0 | 2.0 |
| --- | --- | --- |
| `slugify("Hello, World!")` | `"hello,-world!"` | `"hello-world"` |
| `parse_ratio("1/0")` | raises `ZeroDivisionError` | raises `ValueError` |
| `chunk(...)` | no warning | `DeprecationWarning` |

```console
cd examples/version_drift
python run_demo.py
```

The script records `app.py` against 1.0, replays that tape against 2.0
(`samanta replay` exits with code 1 and lists each changed call), records
again under 2.0 and compares the two tapes with `samanta compare`.
`slugify("Hello World")` and `parse_ratio("3/4")` behave identically in both
versions and are reported as matches.
