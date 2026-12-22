"""Real-index checks for FLOOR and BREAK (opt-in: they download from https://pypi.org).

Run with ``SAMANTA_NETWORK_TESTS=1 uv run pytest -m network``. They are
skipped by default so the suite stays offline and deterministic.
"""

from __future__ import annotations

import os
import textwrap

import pytest

from samanta.analyzers.breaking import analyze_break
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


def test_packaging_22_removed_the_legacy_classes(tmp_path):
    # packaging 22.0 removed LegacyVersion and LegacySpecifier (see its changelog); parse() and Version stayed.
    root = tmp_path / "proj"
    root.mkdir()
    (root / "app.py").write_text(textwrap.dedent("""
        from packaging.version import LegacyVersion, Version, parse
        from packaging.specifiers import LegacySpecifier
        parse("1.0")
        LegacyVersion("weird")
        Version("2.0")
    """), encoding="utf-8")
    report = analyze_break(root, "packaging", from_version="21.3", to_version="22.0", cache_dir=tmp_path / "cache")
    assert {(f.code, f.subject) for f in report.findings} == {
        ("api-removed", "packaging.version.LegacyVersion"),
        ("api-removed", "packaging.specifiers.LegacySpecifier"),
    }


def test_osv_knows_the_requests_proxy_authorization_leak(tmp_path):
    # GHSA-j8r2-6x86-q33q / CVE-2023-32681: requests leaked Proxy-Authorization headers; fixed in 2.31.0 (requests' changelog).
    from samanta.analyzers.advisories import AdvisoryStore, evaluate, group_aliases

    with AdvisoryStore(tmp_path / "cache") as store:
        assert store.refresh("requests") > 0
        advisories = store.for_package("requests")
    groups = [g for g in group_aliases(advisories) if any("CVE-2023-32681" in a.ids for a in g)]
    assert groups, "the advisory is missing from OSV"
    verdicts = [evaluate(adv, "requests", "2.30.0") for adv in groups[0]]
    assert any(v.affected for v in verdicts)
    assert any("2.31.0" in v.fixed for v in verdicts)
    assert not any(evaluate(adv, "requests", "2.31.0").affected for adv in groups[0])
