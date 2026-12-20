"""How SURFACE and FLOOR fit with the rest of SAMANTA: configuration, the
public API, real installed libraries, and recordings merged into SURFACE."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import samanta
from samanta.analyzers.api_surface import analyze_surface
from samanta.cli import main
from samanta.config import ConfigError, load_config

REPO = Path(__file__).resolve().parents[1]


def write_pyproject(root: Path, tool: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(f'[project]\nname = "p"\nversion = "0"\n\n[tool.samanta]\n{tool}\n', encoding="utf-8")


def test_public_api_exposes_the_analysers_lazily():
    assert samanta.analyze_surface is analyze_surface
    from samanta.analyzers.dependency_floor import analyze_floor

    assert samanta.analyze_floor is analyze_floor
    assert {"analyze_surface", "analyze_floor"} <= set(samanta.__all__)


def test_analysis_configuration_keys(tmp_path):
    write_pyproject(tmp_path / "a", 'analysis_exclude = ["tests/*"]\nindex_url = "https://mirror.example/pypi"\nfind_links = "wheels"\ncache_dir = ".cache"')
    config = load_config(tmp_path / "a")
    assert config.analysis_exclude == ["tests/*"]
    assert config.index_url == "https://mirror.example/pypi"
    assert config.find_links == (tmp_path / "a" / "wheels").resolve()
    assert config.cache_dir == (tmp_path / "a" / ".cache").resolve()


@pytest.mark.parametrize("tool, message", [
    ('index_url = "http://insecure.example"', "https://"),
    ("analysis_exclude = [1]", "list of strings"),
    ("find_links = 3", "must be a str"),
])
def test_invalid_analysis_configuration_is_rejected(tmp_path, tool, message):
    write_pyproject(tmp_path / "b", tool)
    with pytest.raises(ConfigError, match=message):
        load_config(tmp_path / "b")


def test_configured_exclusions_apply_to_surface(tmp_path, monkeypatch, capsys):
    root = tmp_path / "c"
    write_pyproject(root, 'analysis_exclude = ["generated/*"]')
    (root / "generated").mkdir()
    (root / "generated" / "x.py").write_text("import packaging.version\npackaging.version.Version('1')\n", encoding="utf-8")
    (root / "app.py").write_text("print('hi')\n", encoding="utf-8")
    monkeypatch.chdir(root)
    assert main(["surface", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["files_analyzed"] == 1
    assert data["dependencies"] == []


def test_surface_on_a_real_installed_library():
    # examples/basic_recording uses the real ``packaging`` library (a SAMANTA dependency).
    data = analyze_surface(REPO / "examples" / "basic_recording").to_dict()
    packaging = next(d for d in data["dependencies"] if d["distribution"] == "packaging")
    names = {api["name"]: api for api in packaging["apis"]}
    assert names["packaging.version.Version"]["status"] == "found"
    assert names["packaging.version.Version"]["canonical"] == "packaging.version.Version"
    assert names["packaging.specifiers.SpecifierSet.contains"]["kind"] == "method"
    assert packaging["index_status"]["missing"] == 0
    assert data["coverage"] == 1.0


def test_recorded_calls_and_static_analysis_meet_in_surface(tmp_path, make_recorder):
    """A real recording of fakelib merged into SURFACE: the statically named
    ``fakelib.add`` (a re-export) and the recorded ``fakelib.core:add`` meet."""
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "p"\nversion = "0"\ndependencies = ["fakelib"]\n', encoding="utf-8")
    (root / "app.py").write_text("import fakelib\nfakelib.add(1, 2)\n", encoding="utf-8")
    with make_recorder() as recorder:
        import fakelib

        fakelib.add(2, b=3)
        fakelib.add(4, b=5)
    data = analyze_surface(root, tapes=[recorder.tape]).to_dict()
    fake = next(d for d in data["dependencies"] if d["distribution"] == "fakelib")
    apis = {api["name"]: api for api in fake["apis"]}
    # fakelib has no RECORD file, so its APIs cannot be looked up; that is reported, not hidden.
    assert "no RECORD" in fake["index_note"]
    assert apis["fakelib.add"]["static_references"] == 1
    assert apis["fakelib.core.add"]["observed_calls"] == 2
    assert data["tapes"] == ["<in-memory tape>"]
