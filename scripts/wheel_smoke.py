"""Smoke-test an installed SAMANTA wheel from outside the source tree.

Run with the Python of a clean environment where the wheel (and pytest) are
installed:  <env-python> -I scripts/wheel_smoke.py <repo-root>

Checks, against the *installed* package: import location, console script,
record / report / replay / replay --isolate / compare / surface / floor on the
basic example, break on two local wheels, graph / coverage / agent (inspect,
findings, show, schema, structured errors), and the pytest plugin (``pytest --samanta-record``) plus
per-test replay (``--context``) on the pytest example. ``floor`` reads a local,
empty release directory and ``break`` two wheels written here, so the smoke
test never contacts PyPI.
Exits non-zero with a message on the first failure.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import zipfile
from pathlib import Path


def run(cmd: list[str], cwd: Path, expect: int = 0) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTEST_ADDOPTS")}
    env["PYTHONIOENCODING"] = "utf-8"
    print("$", " ".join(cmd), flush=True)
    result = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=300)
    print(result.stdout, result.stderr, sep="\n", flush=True)
    if result.returncode != expect:
        raise SystemExit(f"FAILED: exit code {result.returncode}, expected {expect}: {' '.join(cmd)}")
    return result


def write_wheel(directory: Path, name: str, version: str, source: str) -> None:
    with zipfile.ZipFile(directory / f"{name}-{version}-py3-none-any.whl", "w") as archive:
        archive.writestr(f"{name}/__init__.py", source)
        info = f"{name}-{version}.dist-info"
        archive.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        archive.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr(f"{info}/RECORD", "")


def main() -> int:
    repo = Path(sys.argv[1]).resolve()
    import samanta

    location = Path(samanta.__file__).resolve()
    if repo in location.parents:
        raise SystemExit(f"FAILED: samanta was imported from the source tree ({location}), not the installed wheel")
    print(f"samanta {samanta.__version__} imported from {location}")

    scripts = Path(sysconfig.get_path("scripts"))
    exe = shutil.which("samanta", path=str(scripts))
    if exe is None:
        raise SystemExit(f"FAILED: the samanta console script is not installed in {scripts}")
    samanta_cmd = [exe]

    with tempfile.TemporaryDirectory(prefix="samanta-smoke-") as scratch:
        work = Path(scratch)
        basic = work / "basic_recording"
        shutil.copytree(repo / "examples" / "basic_recording", basic, ignore=shutil.ignore_patterns(".samanta", "__pycache__"))
        run([*samanta_cmd, "--version"], basic)
        run([*samanta_cmd, "record", "--tape", "smoke", "--", "python", "app.py"], basic)
        run([*samanta_cmd, "report", "smoke"], basic)
        out = run([*samanta_cmd, "replay", "smoke", "--format", "json"], basic).stdout
        report = json.loads(out)
        if report["has_differences"] or not report["summary"]["match"]:
            raise SystemExit(f"FAILED: unexpected replay summary {report['summary']}")
        run([*samanta_cmd, "replay", "smoke", "--isolate", "--timeout", "60", "--junit", "replay.xml"], basic)
        if not (basic / "replay.xml").is_file():
            raise SystemExit("FAILED: --junit wrote no file")
        run([*samanta_cmd, "compare", "smoke", "smoke"], basic)
        run([*samanta_cmd, "surface", "--format", "json", "--output", "surface.json"], basic)
        surface = json.loads((basic / "surface.json").read_text(encoding="utf-8"))
        if "packaging" not in {d["distribution"] for d in surface["dependencies"]}:
            raise SystemExit("FAILED: surface did not find the packaging dependency")
        (basic / "pyproject.toml").write_text('[project]\nname = "smoke"\nversion = "0"\ndependencies = ["packaging>=20.0"]\n', encoding="utf-8")
        (work / "no-releases").mkdir()
        out = run([*samanta_cmd, "floor", "--find-links", str(work / "no-releases"), "--no-cache", "--format", "json"], basic).stdout
        floor = json.loads(out)
        statuses = {d["distribution"]: d["status"] for d in floor["dependencies"]}
        if statuses != {"packaging": "UNKNOWN"}:
            raise SystemExit(f"FAILED: unexpected floor result {statuses}")

        wheels = work / "smokekit-wheels"
        wheels.mkdir()
        write_wheel(wheels, "smokekit", "1.0", "def old(x):\n    return x\n\ndef keep(x, y=1):\n    return x\n")
        write_wheel(wheels, "smokekit", "2.0", "def keep(x, y=1):\n    return x\n")
        breaking = work / "breaking"
        breaking.mkdir()
        (breaking / "app.py").write_text("import smokekit\nsmokekit.old(1)\nsmokekit.keep(2)\n", encoding="utf-8")
        out = run([*samanta_cmd, "break", "smokekit", "--from", "1.0", "--find-links", str(wheels), "--no-cache", "--format", "json"], breaking, expect=1).stdout
        found = [(f["code"], f["subject"]) for f in json.loads(out)["findings"]]
        if found != [("api-removed", "smokekit.old")]:
            raise SystemExit(f"FAILED: unexpected break findings {found}")

        out = run([*samanta_cmd, "graph", "--format", "json"], basic).stdout
        graph = json.loads(out)
        if graph.get("kind") != "graph" or "nodes" not in graph:
            raise SystemExit(f"FAILED: unexpected graph document {sorted(graph)}")
        out = run([*samanta_cmd, "coverage", "--tape", "smoke", "--format", "json"], basic).stdout
        coverage = json.loads(out)
        if coverage.get("kind") != "coverage" or not coverage["totals"]["dynamic_apis"]:
            raise SystemExit(f"FAILED: coverage saw no runtime observations from the smoke tape: {coverage.get('totals')}")

        run([*samanta_cmd, "agent", "inspect", "--break", "smokekit@1.0..2.0", "--find-links", str(wheels),
             "--no-cache", "--no-tapes", "--quiet"], breaking)
        page = json.loads(run([*samanta_cmd, "agent", "findings", "--engine", "break"], breaking).stdout)
        removed = [f for f in page["findings"] if f["code"] == "api-removed"]
        if [f["subject"] for f in removed] != ["smokekit.old"] or page["stale"]:
            raise SystemExit(f"FAILED: unexpected agent findings {page}")
        shown = json.loads(run([*samanta_cmd, "agent", "show", removed[0]["id"]], breaking).stdout)
        if shown["finding"]["id"] != removed[0]["id"] or not shown["evidence"]:
            raise SystemExit(f"FAILED: agent show returned no evidence: {shown}")
        error = json.loads(run([*samanta_cmd, "agent", "show", "ffffffffffff"], breaking, expect=2).stdout)
        if error.get("kind") != "error" or error["error"]["code"] != "unknown-finding":
            raise SystemExit(f"FAILED: unexpected agent error document {error}")
        schema = json.loads(run([*samanta_cmd, "agent", "schema", "agent-findings"], breaking).stdout)
        if schema.get("type") != "object":
            raise SystemExit(f"FAILED: agent schema is not a JSON Schema object: {sorted(schema)}")

        tests = work / "pytest_recording"
        shutil.copytree(repo / "examples" / "pytest_recording", tests, ignore=shutil.ignore_patterns(".samanta", "__pycache__"))
        run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--samanta-record", "--samanta-tape", "plugin"], tests)
        tape = json.loads((tests / ".samanta" / "tapes" / "plugin.json").read_text(encoding="utf-8"))
        contexts = {call["context"] for call in tape["calls"]}
        if not tape["calls"] or None in contexts:
            raise SystemExit(f"FAILED: the pytest plugin recorded no labelled calls ({len(tape['calls'])} calls, contexts {contexts})")
        first = sorted(contexts)[0]
        run([*samanta_cmd, "replay", "plugin", "--context", first], tests)
    print("wheel smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
