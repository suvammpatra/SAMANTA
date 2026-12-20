"""Using SAMANTA from Python instead of the CLI.

Run from the repository root:  python examples/programmatic_api.py
"""

from pathlib import Path

import samanta

here = Path(__file__).resolve().parent

# 1. Record a block of code. Calls are recorded when made from project_roots.
with samanta.record(["packaging"], project_roots=[here]) as recorder:
    from packaging.version import Version, parse

    parse("2.1")
    Version("1.0.0")

tape = recorder.tape
print(f"recorded {len(tape.calls)} calls:")
for call in tape.calls:
    print(f"  #{call['id']} {call['target']} args={call['args']} -> {call['outcome']['status']}")

# 2. Save and load it like any JSON file.
path = tape.save(here / ".samanta" / "programmatic.json")
loaded = samanta.load_tape(path)

# 3. Replay against the installed library and inspect the result.
report = samanta.replay(loaded)
for result in report.results:
    print(f"  replay #{result.call_id}: {result.status}")

# 4. Compare two tapes (here: a tape with itself).
comparison = samanta.compare(loaded, loaded)
print(f"comparison: {comparison.matched} matched, differences: {comparison.has_differences}")
