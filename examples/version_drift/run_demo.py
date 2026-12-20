"""Record with driftlib 1.0, then replay and compare under driftlib 2.0.

Run:  python run_demo.py
The two library versions live in v1/ and v2/ (with dist-info metadata so
SAMANTA can report their versions); PYTHONPATH selects which one is "installed".
"""

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def samanta(version: str, *args: str) -> int:
    env = dict(os.environ, PYTHONPATH=str(HERE / version), PYTHONIOENCODING="utf-8")
    print(f"\n$ PYTHONPATH={version} samanta {' '.join(args)}", flush=True)
    return subprocess.run([sys.executable, "-m", "samanta", *args], cwd=HERE, env=env).returncode


samanta("v1", "record", "--tape", "driftlib-v1", "--", "python", "app.py")
code = samanta("v2", "replay", "driftlib-v1")
print(f"(replay exit code: {code})")
samanta("v2", "record", "--tape", "driftlib-v2", "--", "python", "app.py")
code = samanta("v2", "compare", "driftlib-v1", "driftlib-v2")
print(f"(compare exit code: {code})")
