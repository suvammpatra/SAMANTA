# Example: recording a pytest session

Two equivalent ways:

```console
cd examples/pytest_recording
samanta record --tape tests -- pytest -p no:cacheprovider tests
# or
pytest -p no:cacheprovider --samanta-record --samanta-tape tests tests
```

Every recorded call carries a `context` field with the node id of the test
that made it, e.g. `tests/test_versions.py::test_ordering`.

`samanta record -- pytest` starts recording before pytest loads `conftest.py`
files; `--samanta-record` starts in `pytest_configure`, after the initial
conftests, so `from lib import name` bindings made by conftests are not seen.
