"""DEPENDENCY GRAPH: provenance, extras, markers, conflicts, cycles, locks, problems.

The installed environment is synthetic: ``dist-info`` directories written into
a temporary folder and handed to ``build_graph(distributions=...)`` as
``importlib.metadata.PathDistribution`` objects, so the real environment
never leaks in. The environment, by construction:

* the project declares ``alpha>=1.0``, ``beta[fast]``, extra ``docs: gamma``,
  dev group ``delta``;
* alpha 1.5 requires ``shared>=2.0`` and ``colorlib`` only on an impossible
  platform, and has one malformed ``Requires-Dist``;
* beta 2.0 requires ``shared<3``, ``turbo`` for extra ``fast`` and ``slowlib``
  for extra ``slow``;
* shared 3.1 is installed (violates ``shared<3``), and a second copy 2.5
  shadows nothing (first on the path wins);
* turbo 1.0 requires ``beta>=1``: a cycle beta <-> turbo;
* delta 1.0 requires ``missinglib``, which is not installed;
* gamma (extra ``docs``) is not installed.
"""

from __future__ import annotations

import json
import textwrap
from importlib.metadata import PathDistribution
from pathlib import Path

import pytest

from samanta.analyzers.graph import (
    CONSTRAINT_VIOLATED,
    DECLARED,
    DEPENDENCY_CYCLE,
    DEPENDENCY_MISSING,
    DEPENDENCY_UNDECLARED,
    DUPLICATE_INSTALLATION,
    INFERRED,
    INSTALLED,
    LOCK_DRIFT,
    METADATA_INVALID,
    PROJECT,
    RESOLVED,
    build_graph,
)
from samanta.cli import main

LINUX = {"sys_platform": "linux", "platform_system": "Linux", "os_name": "posix"}


def dist(root: Path, name: str, version: str, requires: list[str] = (), extras: list[str] = ()) -> PathDistribution:
    info = root / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    lines = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}"]
    lines += [f"Provides-Extra: {e}" for e in extras] + [f"Requires-Dist: {r}" for r in requires]
    (info / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return PathDistribution(info)


@pytest.fixture
def env(tmp_path: Path) -> list[PathDistribution]:
    site = tmp_path / "site"
    second = tmp_path / "site2"
    return [
        dist(site, "alpha", "1.5", ["shared>=2.0", 'colorlib; sys_platform == "nonexistent-os"', "not a valid requirement ###"]),
        dist(site, "beta", "2.0", ["shared<3", 'turbo; extra == "fast"', 'slowlib; extra == "slow"'], ["fast", "slow"]),
        dist(site, "shared", "3.1"),
        dist(second, "shared", "2.5"),
        dist(site, "turbo", "1.0", ["beta>=1"]),
        dist(site, "delta", "1.0", ["missinglib>=1"]),
        dist(site, "unrelated", "9.9"),
    ]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pyproject.toml").write_text(textwrap.dedent("""
        [project]
        name = "proj"
        version = "0"
        dependencies = ["alpha>=1.0", "beta[fast]"]

        [project.optional-dependencies]
        docs = ["gamma"]

        [dependency-groups]
        dev = ["delta"]
    """), encoding="utf-8")
    return root


def edges(graph, relation=None):
    return {(e.parent, e.child) for e in graph.edges if relation is None or e.relation == relation}


def codes(graph):
    return {(f.code, f.subject) for f in graph.findings}


def test_nodes_and_provenance(project, env):
    graph = build_graph(project, distributions=env, environment=LINUX)
    assert set(graph.nodes) == {"alpha", "beta", "gamma", "delta", "shared", "turbo", "missinglib"}  # "unrelated" is not reachable
    assert {n for n, node in graph.nodes.items() if node.direct} == {"alpha", "beta", "gamma", "delta"}
    assert edges(graph, DECLARED) == {(PROJECT, "alpha"), (PROJECT, "beta"), (PROJECT, "gamma"), (PROJECT, "delta")}
    assert edges(graph, INSTALLED) == {("alpha", "shared"), ("beta", "shared"), ("beta", "turbo"), ("turbo", "beta"), ("delta", "missinglib")}
    declared = {e.child: e for e in graph.edges if e.relation == DECLARED}
    assert declared["alpha"].source == "pyproject.toml [project.dependencies]"
    assert declared["gamma"].group == "extra:docs" and declared["delta"].group == "group:dev"
    assert declared["beta"].extras == ("fast",)
    assert graph.nodes["shared"].installed_version == "3.1"  # first on the path wins
    assert graph.nodes["gamma"].installed_version is None


def test_extras_and_markers(project, env):
    graph = build_graph(project, distributions=env, environment=LINUX)
    turbo = next(e for e in graph.edges if e.child == "turbo")
    assert turbo.extra == "fast" and turbo.active is True  # requested through beta[fast]
    assert "slowlib" not in graph.nodes and "colorlib" not in graph.nodes  # extra not requested / marker false
    assert graph.nodes["beta"].extras == ["fast"]
    assert graph.stats()["skipped_inactive_requirements"] == 2


def test_problems(project, env):
    graph = build_graph(project, distributions=env, environment=LINUX)
    found = codes(graph)
    assert (CONSTRAINT_VIOLATED, "beta->shared [installed]") in found
    assert (DEPENDENCY_MISSING, "delta->missinglib [installed]") in found
    assert (DEPENDENCY_MISSING, "<project>->gamma [extra:docs]") in found
    assert (METADATA_INVALID, "alpha") in found
    assert (DUPLICATE_INSTALLATION, "shared") in found
    assert (DEPENDENCY_CYCLE, "beta -> turbo") in found
    severities = {f.subject: f.severity for f in graph.findings}
    assert severities["delta->missinglib [installed]"] == "high"  # an installed package's runtime requirement
    assert severities["<project>->gamma [extra:docs]"] == "medium"  # only an optional extra
    assert all(f.evidence for f in graph.findings)
    assert len({f.id for f in graph.findings}) == len(graph.findings)


def test_queries(project, env):
    graph = build_graph(project, distributions=env, environment=LINUX)
    assert graph.cycles() == [["beta", "turbo"]]
    assert graph.shared() == {"beta": [PROJECT, "turbo"], "shared": ["alpha", "beta"]}  # beta: declared and required by turbo
    assert graph.dependents("shared") == [PROJECT, "alpha", "beta", "turbo"]
    assert graph.dependencies("beta") == ["shared", "turbo"]  # the cycle back to beta is not listed
    assert graph.paths("shared") == [[PROJECT, "alpha", "shared"], [PROJECT, "beta", "shared"]]
    ok, violated = graph.allowed("shared", "2.9")
    assert ok is True and violated == []
    ok, violated = graph.allowed("shared", "1.0")
    assert ok is False and [e.parent for e in violated] == ["alpha"]
    view = graph.subgraph("beta", depth=1)
    assert view["node"]["name"] == "beta" and {e["child"] for e in view["requires"]} == {"shared", "turbo"}
    assert [e["parent"] for e in view["required_by"]] == [PROJECT, "turbo"]


def test_json_is_deterministic(project, env):
    first = build_graph(project, distributions=env, environment=LINUX).to_dict()
    second = build_graph(project, distributions=list(env), environment=LINUX).to_dict()
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert first["kind"] == "graph" and first["stats"]["by_relation"]["installed"] == 5


def test_markers_follow_the_target_environment(project, env):
    graph = build_graph(project, distributions=env, environment={"sys_platform": "nonexistent-os"})
    assert ("alpha", "colorlib") in edges(graph)
    assert (DEPENDENCY_MISSING, "alpha->colorlib [installed]") in codes(graph)


# ---------------------------------------------------------------------------
# Lock files
# ---------------------------------------------------------------------------

UV_LOCK = """
version = 1
revision = 5
requires-python = ">=3.11"

[[package]]
name = "alpha"
version = "1.4"
source = { registry = "https://pypi.org/simple" }
dependencies = [
    { name = "shared" },
    { name = "winonly", marker = "sys_platform == 'win32'" },
]

[[package]]
name = "proj"
version = "0"
source = { editable = "." }
dependencies = [
    { name = "alpha" },
]

[package.dev-dependencies]
dev = [
    { name = "lockonly" },
]

[[package]]
name = "shared"
version = "3.1"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "lockonly"
version = "0.1"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "../evil"
version = "1"
"""


def test_uv_lock_adds_resolved_relations_and_versions(project, env):
    (project / "uv.lock").write_text(UV_LOCK, encoding="utf-8")
    graph = build_graph(project, distributions=env, environment=LINUX)
    assert graph.lock_file == "uv.lock"
    assert {(PROJECT, "alpha"), ("alpha", "shared"), (PROJECT, "lockonly")} <= edges(graph, RESOLVED)
    assert ("alpha", "winonly") not in edges(graph)  # marker false on linux
    assert graph.nodes["alpha"].locked_versions == ["1.4"]
    assert graph.nodes["lockonly"].direct and graph.nodes["lockonly"].installed_version is None
    assert (LOCK_DRIFT, "alpha") in codes(graph)  # 1.5 installed, 1.4 locked
    assert not any("evil" in n for n in graph.nodes)  # invalid names are ignored


def test_pylock_gives_versions_without_relations(project, env):
    (project / "pylock.toml").write_text(textwrap.dedent("""
        lock-version = "1.0"
        created-by = "uv"
        [[packages]]
        name = "alpha"
        version = "1.5"
        [[packages]]
        name = "shared"
        version = "3.0"
    """), encoding="utf-8")
    graph = build_graph(project, distributions=env, environment=LINUX)
    assert graph.nodes["shared"].locked_versions == ["3.0"]
    assert edges(graph, RESOLVED) == set()
    assert any("no dependency relationships" in note for note in graph.notes)
    assert (LOCK_DRIFT, "shared") in codes(graph) and (LOCK_DRIFT, "alpha") not in codes(graph)


def test_malformed_lock_is_reported_not_fatal(project, env):
    (project / "uv.lock").write_text("[[package]\nname = ", encoding="utf-8")
    graph = build_graph(project, distributions=env, environment=LINUX)
    assert any("not valid TOML" in note for note in graph.notes)
    assert edges(graph, RESOLVED) == set()


def test_no_lock_option(project, env):
    (project / "uv.lock").write_text(UV_LOCK, encoding="utf-8")
    assert build_graph(project, distributions=env, environment=LINUX, use_lock=False).lock_file is None


# ---------------------------------------------------------------------------
# Inferred relations and the CLI
# ---------------------------------------------------------------------------

def test_imported_but_undeclared_is_inferred(project, env):
    from samanta.analyzers.api_surface import analyze_surface

    (project / "app.py").write_text("import shared\nshared.go()\n", encoding="utf-8")
    surface = analyze_surface(project, check_installed=False, import_hints={"shared": "shared"})
    surface.undeclared = ["shared"]
    graph = build_graph(project, surface=surface, distributions=env, environment=LINUX)
    assert (PROJECT, "shared") in edges(graph, INFERRED)
    finding = next(f for f in graph.findings if f.code == DEPENDENCY_UNDECLARED)
    assert "installed only through alpha" in finding.message or "installed only through beta" in finding.message
    assert [str(loc) for loc in finding.locations] == ["app.py:2"]  # first recorded use in the file
    # Inferred is never shown as declared: not direct, labelled in the tree, marked in --why paths.
    assert graph.nodes["shared"].direct is False
    assert {e.relation for e in graph.in_edges("shared") if e.parent == PROJECT} == {INFERRED}
    from samanta.reports.graph import graph_report

    tree = graph_report(graph)
    assert "shared 3.1 [INFERRED: imported, not declared]" in tree
    assert "project -(inferred)-> shared" in graph_report(graph, why="shared")
    assert "project -> alpha -> shared" in graph_report(graph, why="shared")


def test_cli_graph(tmp_path, monkeypatch, capsys):
    root = tmp_path / "cliproj"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "cliproj"\nversion = "0"\ndependencies = ["packaging>=1", "surely-not-installed-xyz"]\n', encoding="utf-8")
    monkeypatch.chdir(root)
    assert main(["graph", "--no-imports"]) == 1  # a runtime dependency is missing (high)
    out = capsys.readouterr().out
    assert "packaging" in out and "dependency-missing" in out
    assert main(["graph", "--no-imports", "--fail-on", "never", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["kind"] == "graph" and data["stats"]["direct"] == 2
    assert main(["graph", "--no-imports", "--fail-on", "never", "--why", "packaging", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["paths"] == [[PROJECT, "packaging"]]
    assert main(["graph", "--no-imports", "--fail-on", "never", "-d", "packaging", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "graph-node"
    assert main(["graph", "--no-imports", "--why", "nothing-like-this"]) == 2
    assert "not in the project's dependency graph" in capsys.readouterr().err
