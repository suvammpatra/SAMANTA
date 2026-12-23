"""Smoke-test an installed SAMANTA wheel from outside the source tree.

Run with the Python of a clean environment where the wheel (and pytest) are
installed:  <env-python> -I scripts/wheel_smoke.py <repo-root>

Checks, against the *installed* package: import location, console script,
record / report / replay / replay --isolate / compare / surface / floor on the
basic example, break on two local wheels, graph / coverage / agent (inspect,
findings, show, schema, structured errors), the 2.0 upgrade engines (security
from an imported OSV file, upgrade / risk / fix plans, agent risk and security,
an MCP stdio exchange), and the pytest plugin (``pytest --samanta-record``) plus
per-test replay (``--context``) on the pytest example. ``floor`` reads a local,
empty release directory, ``break``/``upgrade``/``risk`` two wheels written here
and ``security`` a local advisory file, so the smoke test never contacts PyPI
or OSV.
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


def upgrade_engines(samanta_cmd: list[str], work: Path, wheels: Path) -> None:
    """SECURITY, upgrade, RISK, AUTO-FIX (plan only), the agent queries and MCP, offline."""
    project = work / "upgrade"
    project.mkdir()
    (project / "app.py").write_text("import smokekit\nimport packaging.version\nsmokekit.old(1)\npackaging.version.parse('1')\n", encoding="utf-8")
    (project / "pyproject.toml").write_text('[project]\nname = "smoke"\nversion = "0"\ndependencies = ["smokekit>=1.0,<2", "packaging>=20.0"]\n',
                                            encoding="utf-8")
    osv = work / "osv.json"
    osv.write_text(json.dumps([{"id": "SMOKE-2000-1", "summary": "synthetic advisory", "affected": [{
        "package": {"ecosystem": "PyPI", "name": "packaging"}, "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "99.0"}]}],
        "ecosystem_specific": {"affected_functions": ["packaging.version.parse"]}}]}]), encoding="utf-8")
    cache = ["--cache-dir", str(work / "cache")]
    pyproject = (project / "pyproject.toml").read_bytes()

    out = run([*samanta_cmd, "security", "--import-advisories", str(osv), "--offline", *cache, "--format", "json"], project, expect=1).stdout
    found = [(f["code"], f["data"]["exposure"], f["data"]["remediation"]) for f in json.loads(out)["findings"]]
    if found != [("vulnerable-dependency", "api-referenced", {"action": "upgrade", "to": ">=99.0"})]:
        raise SystemExit(f"FAILED: unexpected security findings {found}")

    release = ["--from", "1.0", "--to", "2.0", "--find-links", str(wheels), "--offline", *cache, "--no-security", "--format", "json"]
    plan = json.loads(run([*samanta_cmd, "upgrade", "smokekit", *release], project).stdout)
    risk = json.loads(run([*samanta_cmd, "risk", "smokekit", *release], project).stdout)["dependencies"][0]
    if (plan["risk"]["band"], plan["risk"]["score"]) != (risk["band"], risk["score"]) or risk["band"] != "MEDIUM":
        raise SystemExit(f"FAILED: upgrade and risk disagree: {plan['risk']['explanation']} / {risk['explanation']}")
    fixes = [f["title"] for f in plan["fix_plan"]["fixes"]]
    if fixes != ["pyproject.toml [project.dependencies]: smokekit>=1.0,<2 -> smokekit>=1.0,<3"] or not plan["fix_plan"]["manual"]:
        raise SystemExit(f"FAILED: unexpected fix plan {plan['fix_plan']}")
    plan = json.loads(run([*samanta_cmd, "fix", "--security", "--import-advisories", str(osv), "--offline", *cache, "--format", "json"], project).stdout)
    if [f["title"] for f in plan["fixes"]] != ["pyproject.toml [project.dependencies]: packaging>=20.0 -> packaging>=99.0"]:
        raise SystemExit(f"FAILED: unexpected security fix plan {plan['fixes']}")
    if (project / "pyproject.toml").read_bytes() != pyproject:
        raise SystemExit("FAILED: planning a fix changed pyproject.toml")
    run([*samanta_cmd, "fix", "--apply", plan["id"]], project, expect=2)  # no --yes and no terminal: refused
    if (project / "pyproject.toml").read_bytes() != pyproject:
        raise SystemExit("FAILED: an unconfirmed fix changed pyproject.toml")

    run([*samanta_cmd, "agent", "inspect", "--break", "smokekit@1.0..2.0", "--find-links", str(wheels), *cache, "--no-tapes",
         "--security", "--import-advisories", str(osv), "--quiet"], project)
    agent = json.loads(run([*samanta_cmd, "agent", "risk", "smokekit"], project).stdout)["dependency"]
    if agent["score"] != risk["score"]:
        raise SystemExit(f"FAILED: agent risk {agent['explanation']} differs from samanta risk {risk['explanation']}")
    security = json.loads(run([*samanta_cmd, "agent", "security"], project).stdout)
    if security["summary"]["vulnerabilities"] != 1:
        raise SystemExit(f"FAILED: unexpected agent security summary {security['summary']}")

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "samanta_risk", "arguments": {"dependency": "smokekit"}}},
    ]
    stdin = "".join(json.dumps(r) + "\n" for r in requests)
    print("$", *samanta_cmd, "mcp", "(4 requests)", flush=True)
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTEST_ADDOPTS")}
    result = subprocess.run([*samanta_cmd, "mcp"], cwd=project, env=env, input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=120)
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    if result.returncode != 0 or [r["id"] for r in replies] != [1, 2, 3]:
        raise SystemExit(f"FAILED: unexpected MCP exchange (exit {result.returncode}): {result.stdout} {result.stderr}")
    tools = {t["name"] for t in replies[1]["result"]["tools"]}
    called = replies[2]["result"]
    if "samanta_inspect" in tools or "samanta_risk" not in tools or called["isError"] or called["structuredContent"]["dependency"]["score"] != risk["score"]:
        raise SystemExit(f"FAILED: unexpected MCP tools or result: {sorted(tools)} {called}")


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

        upgrade_engines(samanta_cmd, work, wheels)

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
