"""SECURITY accuracy benchmark against the projects' own changelogs.

``verify --sdists DIR``
    Checks every item's evidence (a regular expression) against the
    changelog inside the named release sdist, and the sdist's SHA-256
    prefix. Nothing is imported or executed; SAMANTA is not used.

``run [--offline] [--cache-dir DIR] [--import PATH] [--repeat N] [--json FILE]``
    For every labelled (distribution, version), runs SAMANTA SECURITY for
    that version (advisories from OSV, the local store, or an OSV export) and
    scores it (docs/benchmarks.md):

    * an item is *found* when SAMANTA reports a vulnerability of that
      distribution and version whose fixed versions include the item's
      ``fixed_in``;
    * ``affected`` items: found -> TP, not found -> FN;
    * ``not-affected`` items: found -> FP, not found -> TN;
    * vulnerabilities SAMANTA reports that no item covers are listed as
      *unlabelled*: changelogs do not mention every advisory, so they are
      neither counted as false positives nor as correct.

The sample is 16 items over 3 distributions, chosen because their changelogs
name the fix. It measures agreement with the vendors on these items, not
SAMANTA's (or OSV's) accuracy in general.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TRUTH = HERE / "security" / "truth.json"


def load() -> dict[str, Any]:
    return json.loads(TRUTH.read_text(encoding="utf-8"))


def verify(directory: Path) -> int:
    truth = load()
    failures = 0
    texts: dict[tuple[str, str], str] = {}
    for name, prefix in truth["sdists"].items():
        path = directory / name
        if not path.is_file():
            print(f"MISSING  {name}")
            failures += 1
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if not digest.startswith(prefix):
            print(f"HASH     {name}: {digest[:16]} != {prefix}")
            failures += 1
    for item in truth["items"]:
        ev = item["evidence"]
        key = (ev["sdist"], ev["member"])
        if key not in texts:
            path = directory / ev["sdist"]
            if not path.is_file():
                continue
            with tarfile.open(path) as archive:
                member = archive.extractfile(ev["member"])
                texts[key] = member.read().decode("utf-8") if member else ""
        ok = re.search(ev["pattern"], texts[key]) is not None
        failures += not ok
        print(f"{'ok' if ok else 'FAIL':<8} {item['id']}: {ev['member']}")
    print(f"{len(truth['items'])} items, {failures} failure(s)")
    return 1 if failures else 0


def score(store: Any) -> dict[str, Any]:
    from samanta.upgrade.security import analyze_security

    truth = load()
    rows = []
    unlabelled: dict[str, list[str]] = {}
    with tempfile.TemporaryDirectory(prefix="samanta-secbench-") as temp:
        project = Path(temp)  # an empty project: the version under test is given explicitly
        by_version: dict[tuple[str, str], list[Any]] = {}
        for item in truth["items"]:
            key = (item["distribution"], item["version"])
            if key not in by_version:
                report = analyze_security(project, packages=[key[0]], versions={key[0]: key[1]}, store=store, offline=True)
                by_version[key] = [f for f in report.findings if f.code == "vulnerable-dependency"]
            found = [f for f in by_version[key] if item["fixed_in"] in f.data.get("fixed_versions", [])]
            outcome = ({"affected": "TP", "not-affected": "FP"} if found else {"affected": "FN", "not-affected": "TN"})[item["label"]]
            rows.append({"id": item["id"], "label": item["label"], "outcome": outcome, "advisories": sorted(f.data["advisory"] for f in found)})
        labelled = {(i["distribution"], i["version"], i["fixed_in"]) for i in truth["items"]}
        for (dist, version), findings in sorted(by_version.items()):
            extra = [f.data["advisory"] for f in findings
                     if not any((dist, version, fixed) in labelled for fixed in f.data.get("fixed_versions", []))]
            if extra:
                unlabelled[f"{dist} {version}"] = sorted(extra)
    counts = {k: sum(1 for r in rows if r["outcome"] == k) for k in ("TP", "FP", "FN", "TN")}
    precision = counts["TP"] / (counts["TP"] + counts["FP"]) if counts["TP"] + counts["FP"] else None
    recall = counts["TP"] / (counts["TP"] + counts["FN"]) if counts["TP"] + counts["FN"] else None
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else None
    return {"counts": counts, "precision": precision, "recall": recall, "f1": f1, "rows": rows, "unlabelled": unlabelled}


def run(options: argparse.Namespace) -> int:
    from samanta.analyzers.advisories import AdvisoryStore

    truth = load()
    cache = Path(options.cache_dir) if options.cache_dir else Path(tempfile.mkdtemp(prefix="samanta-secbench-cache-"))
    results = []
    with AdvisoryStore(cache) as store:
        if options.import_path:
            store.import_osv(options.import_path)
        fetched = {}
        for dist in sorted({i["distribution"] for i in truth["items"]}):
            if not options.offline and not options.import_path:
                fetched[dist] = store.refresh(dist)
            info = store.fetched(dist)
            if info is None:
                print(f"no advisory data for {dist}: run without --offline once, or --import an OSV export", file=sys.stderr)
                return 2
            fetched[dist] = {"source": info[0], "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(info[1])), "records": info[2]}
        for _ in range(options.repeat):
            start = time.perf_counter()
            result = score(store)
            result["seconds"] = round(time.perf_counter() - start, 3)
            results.append(result)
    repeatable = all(json.dumps(r["rows"]) == json.dumps(results[0]["rows"]) for r in results)
    first = results[0]
    print(f"advisory data: {json.dumps(fetched)}")
    for row in first["rows"]:
        print(f"{row['outcome']:<3} {row['label']:<13} {row['id']:<38} {', '.join(row['advisories'])}")
    c = first["counts"]
    fmt = lambda v: "n/a" if v is None else f"{v:.3f}"  # noqa: E731
    print(f"TP {c['TP']}  FP {c['FP']}  FN {c['FN']}  TN {c['TN']}  precision {fmt(first['precision'])}  recall {fmt(first['recall'])}  "
          f"F1 {fmt(first['f1'])}  repeatable over {options.repeat} run(s): {repeatable}")
    for key, ids in first["unlabelled"].items():
        print(f"unlabelled: {key}: {', '.join(ids)}")
    if options.json:
        Path(options.json).write_text(json.dumps({"kind": "security-accuracy", "advisory_data": fetched, "repeatable": repeatable,
                                                  **{k: v for k, v in first.items()}}, indent=2) + "\n", encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--sdists", type=Path, required=True)
    r = sub.add_parser("run")
    r.add_argument("--offline", action="store_true")
    r.add_argument("--cache-dir")
    r.add_argument("--import", dest="import_path")
    r.add_argument("--repeat", type=int, default=1)
    r.add_argument("--json")
    options = parser.parse_args(argv)
    return verify(options.sdists) if options.command == "verify" else run(options)


if __name__ == "__main__":
    raise SystemExit(main())
