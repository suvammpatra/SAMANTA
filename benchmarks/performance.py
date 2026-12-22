"""Performance benchmark: time and peak Python memory of the M2 engines and the agent layer.

Everything runs on fixtures generated here (repeatable) in a temporary
directory; nothing is written into the repository.

* a synthetic project of ``--files`` modules, each using ``packaging`` (which
  every SAMANTA installation has) through ten APIs, one unresolved reference,
  and a synthetic tape of ``--calls`` recorded calls;
* the dependency graph of that project, and of a project that declares every
  distribution installed in the running interpreter (``--environment``), which
  shows how graph construction scales with the environment;
* with ``--find-links DIR`` and ``--break DIST@FROM..TO``: BREAK through
  ``agent inspect`` cold (empty snapshot cache), cached (warm cache, no
  previous state) and incremental (previous state, unchanged inputs: reused);
* the 2.0 upgrade engines on the synthetic project: SECURITY against a
  generated store of ``--advisories`` OSV records for ``packaging`` (import
  and check), ECOSYSTEM (graph only), RISK over the state's findings, the
  agent's risk and file queries, and MCP requests answered in process.

Each measurement is repeated ``--repeat`` times; the table shows the minimum
and the median wall time and the peak traced allocation (tracemalloc) of the
first run. tracemalloc slows Python code down, so times are measured in
separate runs without it.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
import tracemalloc
from importlib import metadata
from pathlib import Path
from typing import Any

MODULE = '''\
from packaging.version import Version, parse
from packaging.specifiers import SpecifierSet
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
import packaging.markers

v{n} = Version("1.{n}")
p{n} = parse("2.{n}")
ok{n} = SpecifierSet(">=1").contains(v{n})
r{n} = Requirement("demo>={n}")
name{n} = canonicalize_name("Demo_{n}")
m{n} = packaging.markers.Marker("python_version >= '3'")
later{n} = v{n}.release
dyn{n} = getattr(packaging.version, "Ver" + "sion")
'''

TAPE_TARGETS = ["packaging.version:Version", "packaging.version:parse", "packaging.specifiers:SpecifierSet.contains",
                "packaging.utils:canonicalize_name", "packaging.requirements:Requirement"]


def make_project(root: Path, files: int, calls: int) -> None:
    from samanta.storage.tape import Tape

    root.mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "perf"\nversion = "0"\ndependencies = ["packaging>=21"]\n', encoding="utf-8")
    package = root / "perf"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    for n in range(files):
        (package / f"mod{n}.py").write_text(MODULE.format(n=n), encoding="utf-8")
    tape = Tape(
        metadata={"packages": {"packaging": {}}, "limits": {}},
        calls=[{"id": i, "target": TAPE_TARGETS[i % len(TAPE_TARGETS)], "kind": "function", "args": [], "kwargs": {},
                "outcome": {"status": "returned", "value": None}} for i in range(1, calls + 1)],
    )
    tape.save(root / ".samanta" / "tapes" / "perf.json")


def environment_project(root: Path) -> int:
    names = sorted({d.metadata["Name"] for d in metadata.distributions() if d.metadata["Name"]})
    root.mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "env"\nversion = "0"\ndependencies = [' + ", ".join(json.dumps(n) for n in names) + "]\n", encoding="utf-8")
    return len(names)


def measure(label: str, func: Any, repeat: int, setup: Any = None) -> dict[str, Any]:
    times = []
    for _ in range(repeat):
        if setup is not None:
            setup()
        began = time.perf_counter()
        func()
        times.append(time.perf_counter() - began)
    if setup is not None:
        setup()
    tracemalloc.start()
    func()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {"step": label, "min_ms": round(1000 * min(times), 3), "median_ms": round(1000 * statistics.median(times), 3),
            "peak_mib": round(peak / 2**20, 2)}


def _osv_records(count: int) -> list[dict[str, Any]]:
    """Deterministic OSV records for packaging: every 7th affects the installed version, a third name affected functions."""
    records = []
    for i in range(count):
        fixed = f"{1 + i % 30}.{i % 10}"
        record = {"id": f"PYSEC-2000-{i}", "aliases": [f"CVE-2000-{i}"], "summary": f"synthetic advisory {i}",
                  "affected": [{"package": {"ecosystem": "PyPI", "name": "packaging"},
                                "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "999" if i % 7 == 0 else fixed}]}]}]}
        if i % 3 == 0:
            record["affected"][0]["ecosystem_specific"] = {"affected_functions": ["packaging.version.parse"]}
        records.append(record)
    return records


def _upgrade_engines(rows: list[dict[str, Any]], facts: dict[str, Any], base: Path, project: Path, surface: Any, graph: Any,
                     state: dict[str, Any], options: argparse.Namespace) -> None:
    from samanta.agent import query
    from samanta.agent.mcp import McpServer
    from samanta.analyzers.advisories import AdvisoryStore
    from samanta.upgrade.ecosystem import analyze_ecosystem
    from samanta.upgrade.risk import assess_risk
    from samanta.upgrade.security import analyze_security

    export = base / "osv.json"
    export.write_text(json.dumps(_osv_records(options.advisories)), encoding="utf-8")
    counter = iter(range(10**6))

    def fresh_import() -> None:
        with AdvisoryStore(base / f"store-{next(counter)}") as store:
            store.import_osv(export)

    rows.append(measure(f"security: import {options.advisories} OSV records", fresh_import, options.repeat))
    store = AdvisoryStore(base / "store")
    store.import_osv(export)
    rows.append(measure("security: check installed packages (offline)",
                        lambda: analyze_security(project, graph=graph, surface=surface, store=store, offline=True), options.repeat))
    sec = analyze_security(project, graph=graph, surface=surface, store=store, offline=True)
    facts["security"] = sec.to_dict()["summary"] | {"advisories_stored": options.advisories}
    store.close()
    rows.append(measure("ecosystem (graph only, no release data)", lambda: analyze_ecosystem(project, graph=graph, activity=False), options.repeat))
    scored = [*sec.findings]
    rows.append(measure(f"risk over {len(scored)} SECURITY findings",
                        lambda: assess_risk(scored, assessed={"packaging": {"api", "constraints", "security"}}), options.repeat))
    rows.append(measure("query risk packaging", lambda: query.risk(state, "packaging"), options.repeat))
    first_file = "perf/mod0.py"  # every module uses packaging (coverage), whether or not it has findings
    rows.append(measure(f"query file {first_file}", lambda: query.file(state, first_file), options.repeat))
    server = McpServer(project)
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "samanta_summary", "arguments": {}}}
    rows.append(measure("mcp tools/call samanta_summary (loads the state)", lambda: server.handle(call), options.repeat))
    page = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "samanta_findings", "arguments": {"limit": 20}}}
    rows.append(measure("mcp tools/call samanta_findings (20)", lambda: server.handle(page), options.repeat))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--files", type=int, default=200)
    parser.add_argument("--calls", type=int, default=20000)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--environment", action="store_true", help="also build the graph of every installed distribution")
    parser.add_argument("--case", type=Path, help="project for the BREAK measurements (e.g. benchmarks/accuracy/cases/pallets)")
    parser.add_argument("--find-links", type=Path, help="directory with the release files of the --break targets")
    parser.add_argument("--break", dest="breaks", action="append", default=[])
    parser.add_argument("--json", type=Path)
    parser.add_argument("--advisories", type=int, default=2000, help="synthetic OSV records for the SECURITY measurements")
    options = parser.parse_args(argv)

    import samanta
    from samanta.agent import inspect_project, load_state, query, save_state
    from samanta.analyzers.api_surface import analyze_surface
    from samanta.analyzers.graph import build_graph
    from samanta.storage.tape import load_tape
    from samanta.upgrade.coverage import analyze_coverage

    rows: list[dict[str, Any]] = []
    facts: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="samanta-perf-") as temp:
        base = Path(temp)
        project = base / "perf"
        make_project(project, options.files, options.calls)
        tape = load_tape(project / ".samanta" / "tapes" / "perf.json")
        facts["synthetic_project"] = {"files": options.files + 1, "tape_calls": options.calls}

        rows.append(measure(f"surface ({options.files} files, no tapes)", lambda: analyze_surface(project), options.repeat))
        rows.append(measure(f"surface + tape ({options.calls} calls)", lambda: analyze_surface(project, tapes=[tape]), options.repeat))
        surface = analyze_surface(project, tapes=[tape])
        rows.append(measure("graph (synthetic project)", lambda: build_graph(project, surface=surface), options.repeat))
        graph = build_graph(project, surface=surface)
        rows.append(measure("coverage (surface and graph given)", lambda: analyze_coverage(project, surface=surface, graph=graph), options.repeat))
        rows.append(measure("agent inspect (no BREAK)", lambda: inspect_project(project, tapes=[tape]), options.repeat))
        state = inspect_project(project, tapes=[tape])
        facts["synthetic_state"] = {"findings": len(state["findings"]), "apis": state["engines"]["coverage"]["identified_apis"],
                                    "unresolved": state["engines"]["coverage"]["unresolved_references"]}
        rows.append(measure("serialize state (json.dumps)", lambda: json.dumps(state, separators=(",", ":")), options.repeat))
        save_state(state, project)
        size = (project / ".samanta" / "agent" / "state.json").stat().st_size
        facts["synthetic_state"]["bytes"] = size
        rows.append(measure(f"load state ({size} bytes)", lambda: load_state(project), options.repeat))
        loaded = load_state(project)
        rows.append(measure("query summary (with staleness check)", lambda: query.summary(loaded), options.repeat))
        rows.append(measure("query findings page", lambda: query.findings(loaded), options.repeat))
        rows.append(measure("query dependency packaging", lambda: query.dependency(loaded, "packaging"), options.repeat))
        rows.append(measure("query coverage packaging", lambda: query.coverage(loaded, dependency="packaging"), options.repeat))
        _upgrade_engines(rows, facts, base, project, surface, graph, loaded, options)

        if options.environment:
            env = base / "env"
            count = environment_project(env)
            facts["environment_distributions"] = count
            rows.append(measure(f"graph (every installed distribution: {count})", lambda: build_graph(env), options.repeat))
            facts["environment_graph"] = build_graph(env).stats()

        if options.case and options.find_links and options.breaks:
            case = base / "case"
            shutil.copytree(options.case, case, ignore=shutil.ignore_patterns(".samanta", "__pycache__"))
            cache = base / "cache"

            def cold_setup() -> None:
                shutil.rmtree(cache, ignore_errors=True)  # the benchmark's own temporary cache

            def run(previous: Any = None) -> Any:
                return inspect_project(case, breaks=options.breaks, tapes=[], find_links=options.find_links, cache_dir=cache, previous=previous)

            rows.append(measure(f"inspect + BREAK x{len(options.breaks)}: cold (no snapshot cache)", run, options.repeat, setup=cold_setup))
            first = run()
            rows.append(measure("inspect + BREAK: cached snapshots, no previous state", run, options.repeat))
            rows.append(measure("inspect + BREAK: incremental (previous state, unchanged)", lambda: run(first), options.repeat))
            facts["break_reused"] = [r["reused"] for r in run(first)["engines"]["break"]]

    result = {
        "kind": "performance-benchmark",
        "samanta_version": samanta.__version__,
        "python": sys.version.split()[0],
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpus": os.cpu_count(),
        "repeat": options.repeat,
        "facts": facts,
        "rows": rows,
    }
    print(f"SAMANTA {samanta.__version__}, Python {result['python']} on {result['platform']} ({result['cpus']} CPUs); repeat {options.repeat}")
    print(json.dumps(facts))
    print(f"{'step':<62} {'min ms':>10} {'median ms':>10} {'peak MiB':>9}")
    for row in rows:
        print(f"{row['step']:<62} {row['min_ms']:>10} {row['median_ms']:>10} {row['peak_mib']:>9}")
    if options.json:
        options.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
