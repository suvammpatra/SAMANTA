"""Installed-environment lookups: the import-name index, by-name lookups, and their cache.

Regression for the large-environment slowdown: building the index through
``importlib.metadata.packages_distributions`` stat-ed every installed file,
and every analysis cleared the cache, so each engine rescanned the whole
environment (seconds with a few hundred distributions).
"""

from __future__ import annotations

import json
from importlib import metadata
from pathlib import Path

from conftest import write_dist

from samanta.analyzers.dependency import import_names_for
from samanta.analyzers.graph import build_graph
from samanta.storage.metadata import clear_caches, import_name_index, top_level_names


def test_top_level_names_from_top_level_txt_or_record(tmp_path):
    site = tmp_path / "site"
    write_dist(site, "declared-dist", "1.0", {"declared_mod/__init__.py": ""})
    record_only = write_dist(site, "record-dist", "1.0", {"pkg_a/__init__.py": "", "single.py": "", "pkg_a/sub/x.py": ""})
    (record_only / "record_dist-1.0.dist-info" / "top_level.txt").unlink()
    dists = {d.metadata["Name"]: d for d in metadata.distributions(path=[str(site)])}
    assert top_level_names(dists["declared-dist"]) == ["declared_mod"]
    # From RECORD: first path components and single modules; the .dist-info directory is not importable.
    assert top_level_names(dists["record-dist"]) == ["pkg_a", "single"]


def test_the_index_follows_the_environment_without_an_explicit_clear(make_dist):
    site = make_dist("first-dist", "1.0", {"first_mod.py": ""})
    assert import_name_index()["first_mod"] == ("first-dist",)
    cached = import_name_index()
    assert import_name_index() is cached  # unchanged environment: no rebuild
    write_dist(site, "second-dist", "1.0", {"second_mod.py": ""})  # installed later, nobody clears the cache
    assert import_name_index()["second_mod"] == ("second-dist",)
    assert import_names_for("Second_Dist") == ["second_mod"]  # by-name lookup, canonical names
    assert import_names_for("not-installed-anywhere") == []


def test_graph_by_name_lookup_equals_a_full_scan():
    clear_caches()
    root = Path(__file__).resolve().parents[1]  # this repository, in the environment the tests run in
    by_name = build_graph(root, use_lock=False).to_dict()
    full_scan = build_graph(root, use_lock=False, distributions=list(metadata.distributions())).to_dict()
    assert json.dumps(by_name, sort_keys=True) == json.dumps(full_scan, sort_keys=True)
    assert by_name["stats"]["installed"] >= 1
