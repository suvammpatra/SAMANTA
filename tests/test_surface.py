"""SURFACE: static third-party API usage analysis.

Every test builds a synthetic installed distribution (sources + dist-info
RECORD) and a small project, so results are deterministic and offline.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from samanta.analyzers.api_index import ApiIndex, ModuleSource, call_fits, installed_source, parse_module
from samanta.analyzers.api_surface import analyze_surface
from samanta.cli import main

DATAKIT = {
    "datakit/__init__.py": '''
        from datakit.frame import Frame, read_table
        from datakit._helpers import *
        __version__ = "1.0"
    ''',
    "datakit/_helpers.py": '''
        __all__ = ["mean"]

        def mean(values, *, skipna=True):
            return sum(values) / len(values)

        def _private():
            pass
    ''',
    "datakit/frame.py": '''
        class Grouped:
            def sum(self):
                return 0

        class Frame:
            columns: list

            def __init__(self, data=None):
                self.data = data
                self.index = Index()

            def merge(self, other, on=None, how="inner"):
                return Frame()

            def groupby(self, by) -> Grouped:
                return Grouped()

            @property
            def shape(self) -> tuple:
                return (0, 0)

        class Index:
            def tolist(self):
                return []

        def read_table(path, sep=",") -> Frame:
            return Frame()

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get(self, url, timeout=None):
                return None
    ''',
    "datakit/io/__init__.py": "",
    "datakit/io/csv.py": '''
        def load(path):
            return None
    ''',
}


def project(tmp_path: Path, files: dict[str, str], dependencies: list[str] | None = None) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    deps = json.dumps(dependencies if dependencies is not None else ["datakit>=1.0"])
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "proj"\nversion = "0"\ndependencies = {deps}\n', encoding="utf-8"
    )
    for name, source in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(textwrap.dedent(source), encoding="utf-8")
    return root


@pytest.fixture
def datakit(make_dist):
    make_dist("datakit", "1.0", DATAKIT)


def surface(root: Path, **kwargs):
    report = analyze_surface(root, **kwargs)
    return report, report.to_dict()


def apis(data: dict, dist: str = "datakit") -> dict[str, dict]:
    dep = next(d for d in data["dependencies"] if d["distribution"] == dist)
    return {api["name"]: api for api in dep["apis"]}


def dep_of(data: dict, dist: str = "datakit") -> dict:
    return next(d for d in data["dependencies"] if d["distribution"] == dist)


# ---------------------------------------------------------------------------
# Imports and names
# ---------------------------------------------------------------------------

def test_import_alias_attribute_and_call(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        import datakit as dk
        df = dk.read_table("x.csv", sep=";")
        print(dk.__version__)
    '''})
    _, data = surface(root)
    found = apis(data)
    assert found["datakit.read_table"]["kind"] == "function"
    assert found["datakit.read_table"]["status"] == "found"
    assert found["datakit.read_table"]["canonical"] == "datakit.frame.read_table"
    assert found["datakit.read_table"]["locations"] == ["app.py:3"]
    assert "datakit.__version__" in found
    assert "datakit" not in found  # a bare module alias is not an API by itself


def test_from_import_with_alias_and_nested_module(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        from datakit.frame import Frame as F
        import datakit.io.csv
        from datakit.io import csv as c

        F()
        datakit.io.csv.load("a")
        c.load("b")
    '''})
    _, data = surface(root)
    found = apis(data)
    assert found["datakit.frame.Frame"]["kind"] == "class"
    assert found["datakit.io.csv.load"]["static_references"] == 2
    assert found["datakit.io.csv.load"]["status"] == "found"


def test_imports_inside_functions_and_conditionals(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        def work():
            import datakit
            return datakit.read_table("p")

        try:
            from datakit import mean
        except ImportError:
            mean = None
    '''})
    _, data = surface(root)
    found = apis(data)
    assert found["datakit.read_table"]["locations"] == ["app.py:4"]
    assert "datakit.mean" in found


def test_reexports_resolve_to_defining_module(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        from datakit import Frame, mean
        Frame()
        mean([1])
    '''})
    _, data = surface(root)
    found = apis(data)
    assert found["datakit.Frame"]["canonical"] == "datakit.frame.Frame"
    assert found["datakit.mean"]["canonical"] == "datakit._helpers.mean"  # via star import + __all__


def test_missing_api_is_reported(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        import datakit
        datakit.does_not_exist()
        from datakit.frame import _private_thing
    '''})
    _, data = surface(root)
    found = apis(data)
    assert found["datakit.does_not_exist"]["status"] == "missing"
    assert found["datakit.frame._private_thing"]["status"] == "missing"
    assert dep_of(data)["index_status"]["missing"] == 2


def test_stdlib_and_first_party_imports_are_not_dependencies(tmp_path, datakit):
    root = project(tmp_path, {
        "app.py": '''
            import os, json
            from collections import OrderedDict
            import helpers
            from mypkg import thing
            os.getcwd(); json.dumps({}); OrderedDict(); helpers.go(); thing()
        ''',
        "helpers.py": "def go(): pass\n",
        "mypkg/__init__.py": "thing = 1\n",
    })
    _, data = surface(root)
    assert data["dependencies"] == [] or all(d["distribution"] != "os" for d in data["dependencies"])
    assert "datakit" in [d["distribution"] for d in data["potentially_unused_declared"]]
    assert {"collections", "json", "os"} <= set(data["stdlib_modules"])
    assert data["undeclared_imports"] == []


def test_sibling_scripts_count_as_first_party(tmp_path, datakit):
    root = project(tmp_path, {
        "scripts/run.py": "import util\nutil.go()\n",
        "scripts/util.py": "def go(): pass\n",
    })
    _, data = surface(root)
    assert data["undeclared_imports"] == []


# ---------------------------------------------------------------------------
# Attribute chains, instances and methods
# ---------------------------------------------------------------------------

def test_method_calls_on_constructed_instances(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        import datakit
        frame = datakit.Frame([1])
        other = frame.merge(datakit.Frame(), on="id")
        grouped = frame.groupby("k")
        grouped.sum()
        print(frame.shape)
    '''})
    _, data = surface(root)
    found = apis(data)
    assert found["datakit.Frame.merge"]["kind"] == "method"
    assert found["datakit.Frame.merge"]["status"] == "found"
    assert found["datakit.Frame.shape"]["kind"] == "property"
    # The return annotation of groupby() gives the receiver type of .sum().
    assert found["datakit.frame.Grouped.sum"]["status"] == "found"
    assert dep_of(data)["unresolved_references"] == 0


def test_return_annotation_gives_instance_type(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        from datakit import read_table
        df = read_table("x")
        df.merge(df)
    '''})
    _, data = surface(root)
    assert apis(data)["datakit.frame.Frame.merge"]["status"] == "found"


def test_instance_attribute_types_follow_constructor_assignments(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        import datakit
        frame = datakit.Frame()
        frame.index.tolist()
    '''})
    _, data = surface(root)
    found = apis(data)
    assert "datakit.Frame.index" in found
    assert found["datakit.frame.Index.tolist"]["status"] == "found"


def test_self_attributes_and_annotations_track_instances(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        import datakit
        from datakit.frame import Frame

        class Service:
            def __init__(self):
                self.frame = datakit.Frame()

            def run(self):
                return self.frame.groupby("x")

        def handle(frame: Frame):
            return frame.merge(frame)
    '''})
    _, data = surface(root)
    found = apis(data)
    assert found["datakit.Frame.groupby"]["locations"] == ["app.py:10"]
    assert found["datakit.frame.Frame.merge"]["locations"] == ["app.py:13"]


def test_context_managers_returning_self_track_instances(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        from datakit.frame import Session
        with Session() as session:
            session.get("https://example", timeout=3)
            session.get("https://example", retries=2)
    '''})
    _, data = surface(root)
    get = apis(data)["datakit.frame.Session.get"]
    assert get["status"] == "found"
    assert get["static_references"] == 2
    assert any("retries" in problem for problem in get["signature_problems"])


def test_unknown_result_types_are_unresolved_not_guessed(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        import datakit
        loaded = datakit.io.csv.load("p")
        loaded.whatever()
        rows = [x for x in loaded]
    '''})
    _, data = surface(root)
    dep = dep_of(data)
    assert dep["unresolved_references"] == 1
    item = dep["unresolved"][0]
    assert item["expression"] == "loaded.whatever()"
    assert item["line"] == 4
    assert "not known statically" in item["reason"]
    assert not any("whatever" in name for name in apis(data))
    assert 0 < dep["coverage"] < 1


def test_dynamic_imports_and_getattr(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        import importlib
        import datakit
        mod = importlib.import_module("datakit.io.csv")
        mod.load("x")
        name = "Frame"
        getattr(datakit, name)
        getattr(datakit, "mean")([1])
        importlib.import_module(name)
        __import__("datakit")
    '''})
    _, data = surface(root)
    found = apis(data)
    assert "datakit.io.csv.load" in found
    assert "datakit.mean" in found
    reasons = [u["reason"] for u in dep_of(data)["unresolved"]]
    assert any("getattr" in r for r in reasons)
    assert any("non-constant module name" in n for n in data["notes"])


def test_shadowed_names_are_not_attributed(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        import datakit

        def local(datakit):
            return datakit.read_table("x")  # a parameter, not the module

        datakit = None
    '''})
    _, data = surface(root)
    assert "datakit.read_table" not in apis(data)


def test_signature_mismatch_is_reported(tmp_path, datakit):
    root = project(tmp_path, {"app.py": '''
        import datakit
        datakit.read_table("p", engine="c")
        datakit.mean([1], skipna=False)
        datakit.mean([1], 2)
    '''})
    _, data = surface(root)
    found = apis(data)
    assert any("engine" in p for p in found["datakit.read_table"]["signature_problems"])
    assert any("positional" in p for p in found["datakit.mean"]["signature_problems"])
    assert len(found["datakit.mean"]["signature_problems"]) == 1


# ---------------------------------------------------------------------------
# Declarations, undeclared imports, errors, scope
# ---------------------------------------------------------------------------

def test_undeclared_import_is_reported(tmp_path, datakit):
    root = project(tmp_path, {"app.py": "import datakit\ndatakit.mean([1])\n"}, dependencies=[])
    _, data = surface(root)
    assert data["undeclared_imports"] == ["datakit"]
    assert dep_of(data)["declared"] == []


def test_unknown_import_without_distribution_is_unmapped(tmp_path, datakit):
    root = project(tmp_path, {"app.py": "import notinstalled_xyz\nnotinstalled_xyz.go()\n"})
    _, data = surface(root)
    unmapped = {item["module"]: item for item in data["unmapped_imports"]}
    assert unmapped["notinstalled_xyz"]["locations"] == ["app.py:1"]


def test_syntax_errors_are_listed_and_do_not_stop_analysis(tmp_path, datakit):
    root = project(tmp_path, {"bad.py": "def (:\n", "good.py": "import datakit\ndatakit.mean([1])\n"})
    _, data = surface(root)
    assert data["files_analyzed"] == 1
    assert data["file_errors"][0]["file"] == "bad.py"
    assert "datakit.mean" in apis(data)


def test_paths_and_exclude_limit_the_scan(tmp_path, datakit):
    root = project(tmp_path, {
        "src/app.py": "import datakit\ndatakit.mean([1])\n",
        "tests/test_app.py": "import datakit\ndatakit.read_table('x')\n",
    })
    _, data = surface(root, exclude=["tests/*"])
    assert set(apis(data)) == {"datakit.mean"}
    _, data = surface(root, paths=["tests"])
    assert set(apis(data)) == {"datakit.read_table"}


def test_virtualenvs_and_build_dirs_are_skipped(tmp_path, datakit):
    root = project(tmp_path, {
        "app.py": "import datakit\ndatakit.mean([1])\n",
        ".venv/lib/x.py": "import datakit\ndatakit.read_table('x')\n",
        "build/lib/y.py": "import datakit\ndatakit.read_table('x')\n",
    })
    _, data = surface(root)
    assert set(apis(data)) == {"datakit.mean"}


def test_no_index_mode_does_not_look_up_apis(tmp_path, datakit):
    root = project(tmp_path, {"app.py": "import datakit\ndatakit.nope()\n"})
    _, data = surface(root, check_installed=False)
    assert apis(data)["datakit.nope"]["status"] == "not-checked"


# ---------------------------------------------------------------------------
# Tapes: dynamically observed usage
# ---------------------------------------------------------------------------

def test_recorded_calls_merge_as_observed_usage(tmp_path, datakit):
    from samanta.storage.tape import Tape

    root = project(tmp_path, {"app.py": "from datakit import read_table\nread_table('x')\n"})
    tape = Tape(
        metadata={"packages": {"datakit": {}}, "limits": {}},
        calls=[
            {"id": 1, "target": "datakit.frame:read_table", "kind": "function"},
            {"id": 2, "target": "datakit.frame:read_table", "kind": "function"},
            {"id": 3, "target": "datakit._helpers:mean", "kind": "function"},
            {"id": 4, "target": "datakit.frame:Frame.groupby", "kind": "method"},
        ],
    )
    _, data = surface(root, tapes=[tape])
    found = apis(data)
    assert found["datakit.read_table"]["observed_calls"] == 2
    assert found["datakit._helpers.mean"]["observed_calls"] == 1
    assert found["datakit._helpers.mean"]["static_references"] == 0
    assert found["datakit.frame.Frame.groupby"]["status"] == "found"
    assert data["tapes"] == ["<in-memory tape>"]


# ---------------------------------------------------------------------------
# The static index on its own
# ---------------------------------------------------------------------------

def test_installed_source_reads_record_without_importing(make_dist):
    import sys

    make_dist("datakit", "1.0", DATAKIT)
    source = installed_source("datakit")
    assert source is not None
    assert "datakit.frame" in source.modules
    assert "datakit" not in sys.modules
    assert installed_source("definitely-not-installed-xyz") is None


def test_index_resolves_inherited_members_and_aliases():
    files = {
        "pkg/__init__.py": "from pkg.base import Child as Alias\nfrom pkg import base\n",
        "pkg/base.py": textwrap.dedent('''
            class Parent:
                def inherited(self, a, b=1): ...
            class Child(Parent):
                def own(self): ...
        '''),
    }
    source = ModuleSource.from_paths(
        {path: path for path in files}, lambda p: files[p].encode(), "synthetic"
    )
    index = ApiIndex(source)
    assert index.resolve("pkg.Alias.inherited").canonical == "pkg.base.Parent.inherited"
    assert index.resolve("pkg.base.Child.own").status == "found"
    assert index.resolve("pkg.base.Child.nope").status == "missing"
    assert index.resolve("pkg.base.Parent").symbol.kind == "class"


def test_index_parse_errors_are_reported_not_raised():
    info = parse_module("broken", False, b"def (:\n", stub=False)
    assert info.error and "SyntaxError" in info.error


def test_call_fits_checks_positional_and_keyword_arguments():
    info = parse_module("m", False, b"def f(a, b=1, *, c=2): ...\ndef g(*args, **kw): ...\n", stub=False)
    f, g = info.names["f"].params, info.names["g"].params
    assert call_fits(f, 1, {"c"}, False) == (True, None)
    fits, reason = call_fits(f, 1, {"d"}, False)
    assert fits is False and "no parameter named 'd'" in reason
    fits, reason = call_fits(f, 3, set(), False)
    assert fits is False and "positional" in reason
    assert call_fits(g, 10, {"anything"}, False) == (True, None)
    assert call_fits(f, 1, set(), True)[0] is None  # *args at the call site: undecidable
    assert call_fits(None, 1, set(), False) == (None, "signature unknown")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_surface_text_json_and_output(tmp_path, datakit, monkeypatch, capsys):
    root = project(tmp_path, {"app.py": '''
        import datakit
        f = datakit.Frame()
        f.merge(f)
        f.nothing_known.call()
    '''})
    monkeypatch.chdir(root)
    assert main(["surface"]) == 0
    text = capsys.readouterr().out
    assert "datakit 1.0" in text
    assert "datakit.Frame.merge" in text
    assert "Coverage:" in text

    assert main(["surface", "--format", "json", "--output", "out.json"]) == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["kind"] == "surface"
    assert json.loads((root / "out.json").read_text(encoding="utf-8")) == data

    assert main(["surface", "--dependency", "nope"]) == 2
    assert "no usage of nope" in capsys.readouterr().err


def test_cli_surface_on_empty_project(tmp_path, monkeypatch, capsys):
    root = project(tmp_path, {"app.py": "print('hi')\n"}, dependencies=[])
    monkeypatch.chdir(root)
    assert main(["surface"]) == 0
    out = capsys.readouterr().out
    assert "Files analysed: 1" in out
    assert "Coverage: n/a" in out


def test_invalid_pyproject_is_reported_in_notes(tmp_path):
    """Regression (1.0.0 TestPyPI validation): a pyproject.toml with a UTF-8 BOM gave empty notes in surface and floor."""
    from samanta.analyzers.dependency_floor import analyze_floor

    root = tmp_path / "bom"
    root.mkdir()
    (root / "pyproject.toml").write_bytes(b"\xef\xbb\xbf" + b'[project]\nname = "x"\nversion = "0"\ndependencies = ["packaging"]\n')
    (root / "app.py").write_text("import packaging\n", encoding="utf-8")
    report = analyze_surface(root, check_installed=False)
    assert any(n.startswith("dependency file pyproject.toml: invalid TOML") for n in report.notes)
    empty = tmp_path / "wheels"
    empty.mkdir()
    floor = analyze_floor(root, find_links=empty, use_cache=False)
    assert any(n.startswith("dependency file pyproject.toml: invalid TOML") for n in floor.notes)
