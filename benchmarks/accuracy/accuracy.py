"""BREAK accuracy benchmark against hand-verified ground truth.

Two subcommands:

``verify --wheels DIR [DIR ...]``
    Checks every ``evidence`` pattern of every ``truth.json`` against the
    release wheels themselves (zip members read as text; nothing is imported
    or executed, and SAMANTA is not used). This is what makes the labels
    auditable: a label without passing evidence is not ground truth.

``run [--find-links DIR] [--offline] [--cache-dir DIR] [--repeat N] [--json FILE]``
    Runs BREAK on every case and scores it against the labels.

Scoring (docs/benchmarks.md):

* a *positive* finding is one BREAK reports as breaking: certainty
  ``confirmed`` or ``possible`` and severity ``high`` or ``medium``;
* a finding *matches* an item when it is for the item's distribution, one of
  its locations is the item's anchor line in ``app.py``, and the last part of
  its subject is the item's ``name``;
* items labelled ``breaking`` or ``behaviour`` are TP when a positive finding
  matches, otherwise FN (recorded as ``unknown`` when only an unknown-certainty
  finding matches, so a flagged-but-undecided item is visible but not counted
  as found);
* items labelled ``unchanged`` are TN when no positive finding matches;
* every positive finding that matches no breaking/behaviour item is an FP
  (whether it lands on an ``unchanged`` item or on nothing labelled);
* precision = TP / (TP + FP), recall = TP / (TP + FN), F1 their harmonic mean.

The sample is small and was chosen by hand; the numbers describe these cases,
not BREAK's accuracy on arbitrary projects.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

from packaging.utils import canonicalize_name

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"
POSITIVE_LABELS = ("breaking", "behaviour")
LABELS = (*POSITIVE_LABELS, "unchanged")


def load_cases(names: list[str] | None = None) -> list[tuple[Path, dict[str, Any]]]:
    cases = []
    for directory in sorted(p for p in CASES.iterdir() if (p / "truth.json").is_file()):
        if names and directory.name not in names:
            continue
        truth = json.loads((directory / "truth.json").read_text(encoding="utf-8"))
        for item in truth["items"]:
            if item["label"] not in LABELS:
                raise SystemExit(f"{directory.name}: {item['id']}: unknown label {item['label']!r}")
        cases.append((directory, truth))
    if names and len(cases) != len(names):
        raise SystemExit(f"unknown case in {names}; available: {sorted(p.name for p in CASES.iterdir())}")
    return cases


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

def _wheels(directories: list[Path]) -> dict[tuple[str, str], Path]:
    found: dict[tuple[str, str], Path] = {}
    for directory in directories:
        for wheel in sorted(p for p in directory.glob("*.whl") if p.is_file()):
            name, version = wheel.name.split("-")[:2]
            found.setdefault((canonicalize_name(name), version), wheel)
    return found


def verify(directories: list[Path]) -> int:
    wheels = _wheels(directories)
    failures = 0
    checked = 0
    for directory, truth in load_cases():
        targets = {canonicalize_name(t["distribution"]): t for t in truth["targets"]}
        for item in truth["items"]:
            dist = canonicalize_name(item["distribution"])
            if dist not in targets:
                print(f"FAIL {directory.name}/{item['id']}: {dist} is not a target of the case")
                failures += 1
            for ev in item["evidence"]:
                wheel = wheels.get((dist, ev["version"]))
                where = f"{directory.name}/{item['id']}: {dist} {ev['version']} {ev['file']} /{ev['pattern']}/"
                if wheel is None:
                    print(f"FAIL {where}: no wheel for {dist} {ev['version']} in {', '.join(map(str, directories))}")
                    failures += 1
                    continue
                with zipfile.ZipFile(wheel) as archive:
                    try:
                        text = archive.read(ev["file"]).decode("utf-8")
                    except KeyError:
                        text = ""  # the file itself is gone: the pattern is absent
                present = re.search(ev["pattern"], text, re.MULTILINE) is not None
                checked += 1
                if present != ev["present"]:
                    print(f"FAIL {where}: expected {'present' if ev['present'] else 'absent'}, found {'present' if present else 'absent'}")
                    failures += 1
    print(f"{checked} evidence pattern(s) checked, {failures} failure(s)")
    return 1 if failures else 0


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------

def _anchor_line(directory: Path, anchor: str) -> int:
    lines = [n for n, text in enumerate((directory / "app.py").read_text(encoding="utf-8").splitlines(), start=1) if anchor in text]
    if len(lines) != 1:
        raise SystemExit(f"{directory.name}: anchor {anchor!r} matches {len(lines)} lines of app.py; it must match exactly one")
    return lines[0]


def _positive(finding: Any) -> bool:
    return finding.certainty in ("confirmed", "possible") and finding.severity in ("high", "medium")


def _matches(finding: Any, item: dict[str, Any], line: int) -> bool:
    return (
        finding.distribution == canonicalize_name(item["distribution"])
        and any(loc.file == "app.py" and loc.line == line for loc in finding.locations)
        and finding.subject.rsplit(".", 1)[-1] == item["name"]
    )


def run_case(directory: Path, truth: dict[str, Any], options: argparse.Namespace) -> dict[str, Any]:
    from samanta.analyzers.breaking import analyze_break

    findings = []
    runs = []
    began = time.perf_counter()
    for target in truth["targets"]:
        kwargs: dict[str, Any] = {"from_version": target["from"], "to_version": target["to"], "offline": options.offline}
        if options.find_links:
            kwargs["find_links"] = options.find_links
        if options.cache_dir:
            kwargs["cache_dir"] = options.cache_dir
        report = analyze_break(directory, target["distribution"], **kwargs)
        findings += report.findings
        runs.append({
            "distribution": report.distribution, "from": report.from_version, "to": report.to_version,
            "from_file": report.from_file, "to_file": report.to_file, "apis_checked": report.apis_checked,
            "unresolved_references": report.unresolved_references, "unresolved_examples": report.unresolved_examples,
            "not_in_either_release": report.not_in_either,
        })
    elapsed = time.perf_counter() - began

    items = []
    matched_positive: set[str] = set()
    for item in truth["items"]:
        line = _anchor_line(directory, item["at"])
        hits = [f for f in findings if _matches(f, item, line)]
        positive_hits = [f for f in hits if _positive(f)]
        if item["label"] in POSITIVE_LABELS:
            if positive_hits:
                outcome = "TP"
                matched_positive.update(f.id for f in positive_hits)
            elif any(f.certainty == "unknown" for f in hits):
                outcome = "FN (unknown)"
            else:
                outcome = "FN"
        else:
            outcome = "FP" if positive_hits else "TN"
        items.append({
            "id": item["id"], "label": item["label"], "line": line, "outcome": outcome,
            "findings": [f"{f.code}/{f.certainty}: {f.subject}" for f in hits],
        })
    false_positives = [f for f in findings if _positive(f) and f.id not in matched_positive]
    counts = {
        "TP": sum(1 for i in items if i["outcome"] == "TP"),
        "FN": sum(1 for i in items if i["outcome"].startswith("FN")),
        "FN_unknown": sum(1 for i in items if i["outcome"] == "FN (unknown)"),
        "TN": sum(1 for i in items if i["outcome"] == "TN"),
        "FP": len(false_positives),
    }
    unknown_items = sum(1 for i in items if any("/unknown:" in text for text in i["findings"]))
    return {
        "case": truth["case"],
        "seconds": round(elapsed, 3),
        "targets": runs,
        "counts": counts,
        "metrics": metrics(counts),
        "items_with_unknown_findings": unknown_items,
        "items": items,
        "false_positives": [f"{f.code}/{f.certainty}: {f.subject} at {', '.join(map(str, f.locations))}" for f in false_positives],
        "other_findings": sorted(f"{f.code}/{f.certainty}/{f.severity}: {f.subject}" for f in findings if not _positive(f)),
        "finding_ids": sorted(f.id for f in findings),
    }


def metrics(counts: dict[str, int]) -> dict[str, float | None]:
    tp, fp, fn = counts["TP"], counts["FP"], counts["FN"]
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else (0.0 if precision == 0 or recall == 0 else None)
    return {"precision": _round(precision), "recall": _round(recall), "f1": _round(f1)}


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


def run(options: argparse.Namespace) -> int:
    rounds = []
    for _ in range(options.repeat):
        rounds.append([run_case(directory, truth, options) for directory, truth in load_cases(options.cases)])
    first = rounds[0]
    repeatable = all([c["finding_ids"] for c in r] == [c["finding_ids"] for c in first] for r in rounds[1:])
    total = {key: sum(c["counts"][key] for c in first) for key in ("TP", "FP", "FN", "FN_unknown", "TN")}
    result = {
        "kind": "break-accuracy",
        "samanta_version": _version(),
        "python": sys.version.split()[0],
        "source": "find-links " + str(options.find_links) if options.find_links else ("cache (offline)" if options.offline else "PyPI"),
        "repeat": options.repeat,
        "repeatable": repeatable,
        "total": {"counts": total, "metrics": metrics(total)},
        "cases": first,
    }
    for case in first:
        print(f"\n== {case['case']} ({case['seconds']} s)")
        for item in case["items"]:
            print(f"  {item['outcome']:<13} {item['label']:<9} {item['id']:<32} line {item['line']:<3} {'; '.join(item['findings']) or '-'}")
        for fp in case["false_positives"]:
            print(f"  FP (unlabelled) {fp}")
        print(f"  counts {case['counts']}  metrics {case['metrics']}")
        for target in case["targets"]:
            print(f"  {target['distribution']} {target['from']}->{target['to']}: {target['apis_checked']} API(s) checked, "
                  f"{target['unresolved_references']} unresolved reference(s), not in either release: {target['not_in_either_release'] or '-'}")
    print(f"\nTOTAL {total}  {result['total']['metrics']}  repeatable over {options.repeat} run(s): {repeatable}")
    if options.json:
        Path(options.json).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


def _version() -> str:
    from samanta import __version__

    return __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    v = sub.add_parser("verify", help="check the ground-truth evidence against release wheels")
    v.add_argument("--wheels", type=Path, nargs="+", required=True, metavar="DIR")
    r = sub.add_parser("run", help="run BREAK on every case and score it")
    r.add_argument("--cases", nargs="*", help="case names (default: all)")
    r.add_argument("--find-links", type=Path, help="directory of release files instead of PyPI")
    r.add_argument("--offline", action="store_true", help="use only the release cache")
    r.add_argument("--cache-dir", type=Path)
    r.add_argument("--repeat", type=int, default=2, help="runs to compare for repeatability (default 2)")
    r.add_argument("--json", type=Path, help="write the full result here")
    options = parser.parse_args(argv)
    if options.command == "verify":
        return verify(options.wheels)
    return run(options)


if __name__ == "__main__":
    raise SystemExit(main())
