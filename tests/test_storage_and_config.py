import json
import os
import time

import pytest

from samanta.config import ConfigError, find_project_dir, load_config, render_config
from samanta.core.serializer import SerializerLimits
from samanta.storage.tape import (
    FORMAT_VERSION,
    Tape,
    TapeFormatError,
    list_tapes,
    load_tape,
    new_tape_path,
    resolve_tape,
)


def sample_tape():
    call = {"id": 1, "target": "lib:f", "kind": "function", "args": [1], "kwargs": {}, "outcome": {"status": "returned", "value": 2}}
    return Tape(metadata={"packages": {"lib": {"distributions": []}}, "limits": SerializerLimits(max_items=7).to_dict()}, calls=[call])


def test_tape_save_and_load_roundtrip(tmp_path):
    tape = sample_tape()
    path = tape.save(tmp_path / "nested" / "t.json")
    assert path.exists()
    loaded = load_tape(path)
    assert loaded.calls == tape.calls
    assert loaded.packages == ["lib"]
    assert loaded.limits.max_items == 7
    assert loaded.path == path
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["format"] == "samanta-tape" and data["format_version"] == FORMAT_VERSION
    assert not list(path.parent.glob(".tape-*"))  # no temp files left behind


@pytest.mark.parametrize(
    "content, message",
    [
        ("not json", "not valid JSON"),
        ('{"hello": 1}', "not a SAMANTA tape"),
        ('{"format": "samanta-tape", "format_version": 99}', "unsupported tape format version 99"),
        ('{"format": "samanta-tape", "format_version": 1, "metadata": {}, "calls": {}, "instrumentation": {}, "errors": []}', "'calls' must be a list"),
        ('{"format": "samanta-tape", "format_version": 1, "metadata": {}, "calls": [{"id": 1}], "instrumentation": {}, "errors": []}', "call #0 is malformed"),
    ],
)
def test_invalid_tapes_are_rejected_with_reasons(tmp_path, content, message):
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(TapeFormatError, match=message):
        load_tape(path)


def test_tape_naming_and_listing(tmp_path):
    assert new_tape_path(tmp_path, "base") == tmp_path / "base.json"
    assert new_tape_path(tmp_path, "base.json") == tmp_path / "base.json"
    with pytest.raises(ValueError):
        new_tape_path(tmp_path, "../escape")
    generated = new_tape_path(tmp_path)
    assert generated.name.startswith("tape-") and generated.suffix == ".json"

    older = sample_tape().save(tmp_path / "older.json")
    newer = sample_tape().save(tmp_path / "newer.json")
    past = time.time() - 100
    os.utime(older, (past, past))
    assert list_tapes(tmp_path) == [older, newer]
    assert resolve_tape(None, tmp_path) == newer
    assert resolve_tape("older", tmp_path) == older
    assert resolve_tape(str(older), tmp_path) == older
    with pytest.raises(FileNotFoundError):
        resolve_tape("missing", tmp_path)
    with pytest.raises(FileNotFoundError, match="no tapes"):
        resolve_tape(None, tmp_path / "empty")


def test_config_defaults_without_files(tmp_path):
    config = load_config(tmp_path)
    assert config.packages == []
    assert config.project_roots == [tmp_path.resolve()]
    assert config.tape_dir == (tmp_path / ".samanta" / "tapes").resolve()
    assert config.capture_warnings is True
    assert config.source is None


def test_config_from_samanta_toml(tmp_path):
    (tmp_path / "samanta.toml").write_text(
        '[samanta]\npackages = ["requests"]\nproject_roots = ["src", "tests"]\ntape_dir = "tapes"\n'
        "capture_warnings = false\nmax_items = 5\nredact_keys = []\n",
        encoding="utf-8",
    )
    config = load_config(tmp_path)
    assert config.packages == ["requests"]
    assert config.project_roots == [(tmp_path / "src").resolve(), (tmp_path / "tests").resolve()]
    assert config.tape_dir == (tmp_path / "tapes").resolve()
    assert config.capture_warnings is False
    assert config.limits.max_items == 5 and config.limits.redact_keys == ()
    assert config.source == tmp_path / "samanta.toml"


def test_config_from_pyproject_tool_table(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n\n[tool.samanta]\npackages = ["yaml"]\n', encoding="utf-8")
    assert load_config(tmp_path).packages == ["yaml"]


@pytest.mark.parametrize(
    "body, message",
    [
        ("packages = 'requests'", "packages must be a list"),
        ("pakages = []", "unknown key 'pakages'"),
        ("max_depth = 0", "at least 1"),
        ("max_depth = true", "must be an integer"),
        ("packages = [1]", "list of strings"),
        ("packages = [", "invalid TOML"),
    ],
)
def test_invalid_config_is_rejected(tmp_path, body, message):
    (tmp_path / "samanta.toml").write_text(f"[samanta]\n{body}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_config(tmp_path)


def test_find_project_dir_walks_upwards(tmp_path):
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert find_project_dir(nested) == tmp_path.resolve()
    (tmp_path / "a" / "samanta.toml").write_text("[samanta]\n", encoding="utf-8")
    assert find_project_dir(nested) == (tmp_path / "a").resolve()


def test_rendered_config_loads_back(tmp_path):
    (tmp_path / "samanta.toml").write_text(render_config(["requests", "yaml"], ["note"]), encoding="utf-8")
    config = load_config(tmp_path)
    assert config.packages == ["requests", "yaml"]
    assert config.limits == SerializerLimits()
