"""Token-efficiency benchmark of the agent interface.

Measures what an agent has to read to learn about a project's dependency
problems, with and without ``samanta agent``. The project is copied into a
temporary directory first, so the benchmark writes nothing into the case.

Baseline (what an agent reads without the agent layer): the standard JSON
reports of the engines the agent state contains. These are
``samanta break --format json`` and ``samanta predict --format json`` for
every target, plus ``samanta graph``, ``samanta coverage``,
``samanta ecosystem --no-activity`` and ``samanta risk`` (which scores the
same findings), all with ``--format json``.

Agent outputs:

A. ``agent export``                 the whole state (everything, evidence deduplicated)
B. ``agent summary``                counts and the top five actionable findings
C. ``agent findings --limit 500``   every finding, brief form
C2. ``agent findings``              the first page (20) in brief form
D. ``agent dependency DIST``        one distribution (the one with most findings)
E. ``agent show ID``                one finding with its evidence

With ``--upgrade-engines`` the inspection also runs SECURITY, ADVISOR,
CHANGE-MAP and AUTO-FIX (``--security --advise --changes --fixes``); the
baseline then adds ``samanta security``, ``samanta advise`` and ``samanta
changes`` JSON for every target, and these agent outputs are measured:

F. ``agent risk``                   the project's risk and every dependency's band
F2. ``agent risk DIST``             one dependency's factors with the findings behind them
G. ``agent advice DIST``            one recommendation with alternatives and rejections
H. ``agent security``               vulnerabilities, brief
I. ``agent file FILE``              everything about one source file

For each: bytes, tokens, evidence records and duplicate evidence records, and
which information is retained (finding ids, locations, evidence) relative to
the baseline. Tokens are counted with ``tiktoken``'s ``cl100k_base`` encoding
when it is installed (a documented public BPE tokenizer; Claude's tokenizer is
not public, so counts for Claude differ); otherwise they are estimated as
characters / 4 and labelled ``estimate``.

Usage::

    python benchmarks/tokens.py benchmarks/accuracy/cases/pallets \\
        --break flask@2.2.5..2.3.0 --break jinja2@3.0.3..3.1.0 ... [--find-links DIR] [--json FILE]
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any


def _only(args: list[str], *keep: str) -> list[str]:
    """The options among ``args`` named in ``keep`` (with their values)."""
    out, i = [], 0
    while i < len(args):
        if args[i] in keep:
            takes_value = args[i] != "--offline"
            out += args[i:i + 1 + takes_value]
            i += 1 + takes_value
        else:
            i += 1
    return out


def tokenizer() -> tuple[str, Any]:
    try:
        import tiktoken
    except ImportError:
        return "estimate: characters / 4 (tiktoken not installed)", lambda text: math.ceil(len(text) / 4)
    encoding = tiktoken.get_encoding("cl100k_base")
    return f"tiktoken {tiktoken.__version__} cl100k_base", lambda text: len(encoding.encode(text))


def cli(*args: str) -> str:
    from samanta.cli import main

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = main(list(args))
    if code not in (0, 1):  # 1: findings present, which is expected here
        raise SystemExit(f"samanta {' '.join(args)} exited {code}: {buffer.getvalue()[:500]}")
    return buffer.getvalue().strip()


def _evidence_records(doc: Any) -> list[str]:
    """Every evidence record in a document, as canonical JSON strings (inline lists and tables alike)."""
    found: list[str] = []

    def walk(node: Any, key: str | None = None) -> None:
        if isinstance(node, dict):
            if key == "evidence" and all(isinstance(v, dict) and "kind" in v for v in node.values()):  # deduplicated table
                found.extend(json.dumps(v, sort_keys=True) for v in node.values())
                return
            for k, v in node.items():
                walk(v, k)
        elif isinstance(node, list):
            if key == "evidence" and all(isinstance(v, dict) and "kind" in v for v in node):  # inline list
                found.extend(json.dumps(v, sort_keys=True) for v in node)
                return
            for v in node:
                walk(v)

    walk(doc)
    return found


def _findings_in(doc: Any) -> dict[str, dict[str, Any]]:
    """Finding records by id, wherever they appear."""
    out: dict[str, dict[str, Any]] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("id"), str) and "code" in node and "certainty" in node:
                out.setdefault(node["id"], node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(doc)
    return out


def measure(name: str, texts: list[str], count: Any, baseline_ids: dict[str, dict[str, Any]]) -> dict[str, Any]:
    text = "\n".join(texts)
    docs = [json.loads(t) for t in texts]
    evidence = [e for d in docs for e in _evidence_records(d)]
    found: dict[str, dict[str, Any]] = {}
    for d in docs:
        found.update(_findings_in(d))
    ids = set(found) & set(baseline_ids)
    complete_locations = sum(
        1 for i in ids
        if "more_locations" not in found[i] and len(found[i].get("locations", [])) == len(baseline_ids[i].get("locations", []))
    )
    return {
        "output": name,
        "bytes": len(text.encode("utf-8")),
        "tokens": count(text),
        "evidence_records": len(evidence),
        "duplicate_evidence_records": len(evidence) - len(set(evidence)),
        "findings": len(ids),
        "findings_with_all_locations": complete_locations,
        "findings_with_evidence": sum(1 for i in ids if found[i].get("evidence")),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("project", type=Path)
    parser.add_argument("--break", dest="breaks", action="append", default=[], metavar="DIST@FROM..TO")
    parser.add_argument("--find-links")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--json", type=Path)
    parser.add_argument("--upgrade-engines", action="store_true", help="also run SECURITY, ADVISOR, CHANGE-MAP and AUTO-FIX")
    parser.add_argument("--import-advisories", help="OSV export for SECURITY (otherwise OSV is queried, or the cache with --offline)")
    parser.add_argument("--cache-dir")
    options = parser.parse_args(argv)
    label, count = tokenizer()
    source = ["--find-links", options.find_links] if options.find_links else []
    source += ["--offline"] if options.offline else []
    source += ["--cache-dir", options.cache_dir] if options.cache_dir else []
    advisories = ["--import-advisories", options.import_advisories] if options.import_advisories else []
    here = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="samanta-tokens-") as temp:
        project = Path(temp) / options.project.name
        shutil.copytree(options.project, project, ignore=shutil.ignore_patterns(".samanta", "__pycache__"))
        os.chdir(project)
        try:
            baseline = []
            for target in options.breaks:
                dist, _, versions = target.partition("@")
                start, _, end = versions.partition("..")
                baseline.append(cli("break", dist, "--from", start, "--to", end, "--format", "json", *source))
                baseline.append(cli("predict", dist, "--from", start, "--to", end, "--format", "json", *source))
            baseline.append(cli("graph", "--format", "json"))
            baseline.append(cli("coverage", "--format", "json"))
            baseline.append(cli("ecosystem", "--no-activity", "--format", "json"))
            extra: list[str] = []
            if options.upgrade_engines:
                baseline.append(cli("security", "--format", "json", "--fail-on", "never", *_only(source, "--offline", "--cache-dir"), *advisories))
                baseline.append(cli("advise", "--format", "json", *source, *advisories))
                for target in options.breaks:
                    dist, _, versions = target.partition("@")
                    start, _, end = versions.partition("..")
                    baseline.append(cli("changes", dist, "--from", start, "--to", end, "--format", "json", *source))
                extra = ["--security", "--advise", "--changes", "--fixes", *advisories]
            inspect = ["agent", "inspect", "--quiet", *[a for t in options.breaks for a in ("--break", t)], *source, *extra]
            cli(*inspect)
            baseline.append(cli("risk", "--format", "json"))  # without DIST: scores the findings of the state just saved
            state = json.loads(cli("agent", "export"))
            per_dist: dict[str, int] = {}
            for record in state["findings"]:
                per_dist[record["distribution"]] = per_dist.get(record["distribution"], 0) + 1
            busiest = max(sorted(per_dist), key=lambda d: per_dist[d])
            in_baseline: set[str] = set()
            for text in baseline:
                in_baseline |= set(_findings_in(json.loads(text)))
            # E: the highest-ranked finding the baseline also has, so its row measures retrieving a known finding
            first = next((r["id"] for r in state["findings"] if r["id"] in in_baseline), state["findings"][0]["id"])
            outputs = {
                "A export": [cli("agent", "export")],
                "B summary": [cli("agent", "summary")],
                "C findings (all, brief)": [cli("agent", "findings", "--limit", "500")],
                "C2 findings (first page)": [cli("agent", "findings")],
                "C3 findings (all, full + evidence)": [cli("agent", "findings", "--limit", "500", "--full", "--evidence")],
                f"D dependency {busiest}": [cli("agent", "dependency", busiest)],
                f"E show {first}": [cli("agent", "show", first)],
            }
            if options.upgrade_engines:
                scored = [d for d in state["risk"]["dependencies"] if d["score"] is not None] or state["risk"]["dependencies"]
                worst = max(scored, key=lambda d: (d["score"] or 0, d["distribution"]))["distribution"]
                advised = next((a["distribution"] for a in state["advice"]["advice"] if a["recommended"]), None)
                located = sorted({loc.rpartition(":")[0] for r in state["findings"] for loc in r["locations"]})
                outputs["F risk"] = [cli("agent", "risk")]
                outputs[f"F2 risk {worst}"] = [cli("agent", "risk", worst)]
                if advised:
                    outputs[f"G advice {advised}"] = [cli("agent", "advice", advised)]
                outputs["H security"] = [cli("agent", "security")]
                if located:
                    outputs[f"I file {located[0]}"] = [cli("agent", "file", located[0])]
        finally:
            os.chdir(here)
    baseline_findings: dict[str, dict[str, Any]] = {}
    for text in baseline:
        baseline_findings.update(_findings_in(json.loads(text)))
    label_base = "baseline: engine reports" + (" incl. security, advise, changes" if options.upgrade_engines else "") + " (JSON)"
    rows = [measure(label_base, baseline, count, baseline_findings)]
    rows += [measure(name, texts, count, baseline_findings) for name, texts in outputs.items()]
    missing = sorted(set(baseline_findings) - set(_findings_in(json.loads(outputs["A export"][0]))))
    result = {
        "kind": "token-benchmark",
        "project": options.project.name,
        "breaks": options.breaks,
        "tokenizer": label,
        "python": sys.version.split()[0],
        "baseline_findings": len(baseline_findings),
        "baseline_findings_missing_from_export": missing,
        "rows": rows,
    }
    print(f"project {options.project.name}; tokenizer: {label}; baseline findings: {len(baseline_findings)}; "
          f"missing from export: {missing or 'none'}")
    print(f"{'output':<62} {'bytes':>8} {'tokens':>7} {'vs base':>8} {'evid':>5} {'dup':>4} {'find':>5} {'locs':>5} {'w/ev':>5}")
    base_tokens = rows[0]["tokens"]
    for row in rows:
        share = f"{100 * row['tokens'] / base_tokens:.1f}%"
        print(f"{row['output']:<62} {row['bytes']:>8} {row['tokens']:>7} {share:>8} {row['evidence_records']:>5} "
              f"{row['duplicate_evidence_records']:>4} {row['findings']:>5} {row['findings_with_all_locations']:>5} {row['findings_with_evidence']:>5}")
    if options.json:
        options.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
