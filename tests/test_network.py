"""Real-index checks for FLOOR (opt-in: they download from https://pypi.org).

Run with ``SAMANTA_NETWORK_TESTS=1 uv run pytest -m network``. They are
skipped by default so the suite stays offline and deterministic.
"""

from __future__ import annotations

import os
import textwrap

import pytest

from samanta.analyzers.dependency_floor import TOO_LOW, analyze_floor

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(os.environ.get("SAMANTA_NETWORK_TESTS") != "1", reason="set SAMANTA_NETWORK_TESTS=1 to run tests that use PyPI"),
]


def test_packaging_filename_parsers_need_20_9(tmp_path):
    # packaging added parse_wheel_filename/parse_sdist_filename in 20.9 (see its changelog).
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "p"\nversion = "0"\ndependencies = ["packaging>=19.0"]\n', encoding="utf-8")
    (root / "app.py").write_text(textwrap.dedent("""
        from packaging.utils import parse_wheel_filename
        parse_wheel_filename("x-1.0-py3-none-any.whl")
    """), encoding="utf-8")
    report = analyze_floor(root, cache_dir=tmp_path / "cache", check_removals=False)
    dep = report.dependencies["packaging"]
    assert dep.status == TOO_LOW
    assert dep.inferred_floor == "20.9"
    assert dep.inferred_exact
