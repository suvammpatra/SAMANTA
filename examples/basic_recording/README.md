# Example: recording a script

`app.py` uses the real third-party library [`packaging`](https://pypi.org/project/packaging/)
(installed with SAMANTA, since SAMANTA depends on it).

```console
cd examples/basic_recording
samanta record --tape baseline -- python app.py
samanta report baseline
samanta replay baseline --verbose
```

What you should see:

* `record` runs the script normally and writes `.samanta/tapes/baseline.json`.
* `report` lists every call the script made into `packaging`: `parse()`,
  `Version.__init__` (constructor), `canonicalize_name()`, `SpecifierSet.__init__`
  and `SpecifierSet.contains` (an instance method). The failing
  `parse("not-a-version")` is recorded with its `InvalidVersion` exception.
* `replay` re-executes the recorded calls against the installed `packaging`
  and reports `MATCH` for all of them, including the instance-method call
  `SpecifierSet.contains`: its receiver is rebuilt from the recorded
  constructor arguments (see "Method calls" in `docs/replay-safety.md`).
* `Version("1.0") < Version("1.0.post1")` records the two constructors but not
  the `<` comparison: operator dunder methods are not instrumented.

To see a behavioural difference, replay the same tape in an environment with
an old `packaging` (e.g. 21.3, where `parse("not-a-version")` returned a
`LegacyVersion` instead of raising). See `docs/architecture.md` for the output
of that experiment.
