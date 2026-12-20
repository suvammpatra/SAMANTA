"""FLOOR: declared minimum versions against the APIs the project uses.

A synthetic release history of ``datakit`` (1.0 to 1.5) is written as wheels
into a ``--find-links`` style directory; ``datakit 1.4`` is "installed". All
tests are offline and deterministic. The history:

* 1.0  read_table(path); Frame.merge(other)
* 1.1  Frame.merge gains ``on=``
* 1.2  Frame.groupby, mean
* 1.3  read_table gains ``sep=``
* 1.4  (no API change) <- installed
* 1.5  mean is removed
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import textwrap
import zipfile
from pathlib import Path

import pytest

from samanta.analyzers.dependency_floor import (
    OVER_TIGHT,
    PARTIALLY_ANALYZABLE,
    TOO_LOW,
    UNKNOWN,
    VERIFIED,
    analyze_floor,
)
from samanta.analyzers.releases import (
    ApiCache,
    LocalDirectory,
    PyPIIndex,
    ReleaseError,
    ReleaseHistory,
    parse_pypi_json,
    snapshot_from_archive,
)
from samanta.cli import main


def datakit_sources(version: str) -> dict[str, str]:
    minor = int(version.split(".")[1])
    merge = "def merge(self, other, on=None):" if minor >= 1 else "def merge(self, other):"
    read = "def read_table(path, sep=',') -> Frame:" if minor >= 3 else "def read_table(path) -> Frame:"
    groupby = "    def groupby(self, by):\n        return self\n" if minor >= 2 else ""
    mean = "def mean(values):\n    return 0\n" if 2 <= minor <= 4 else ""
    frame = f"class Frame:\n    {merge}\n        return self\n{groupby}\n{read}\n    return Frame()\n\n{mean}"
    exports = "from datakit.frame import Frame, read_table\n" + ("from datakit.frame import mean\n" if mean else "")
    return {"datakit/__init__.py": exports, "datakit/frame.py": frame}


VERSIONS = ["1.0", "1.1", "1.2", "1.3", "1.4", "1.5"]


def wheel_bytes(name: str, version: str, files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, text in files.items():
            archive.writestr(path, text)
        info = f"{name}-{version}.dist-info"
        archive.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        archive.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr(f"{info}/RECORD", "")
    return buffer.getvalue()


@pytest.fixture
def releases_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "wheels"
    directory.mkdir()
    for version in VERSIONS:
        (directory / f"datakit-{version}-py3-none-any.whl").write_bytes(wheel_bytes("datakit", version, datakit_sources(version)))
    return directory


@pytest.fixture
def installed(make_dist):
    make_dist("datakit", "1.4", datakit_sources("1.4"))


def project(tmp_path: Path, source: str, requirement: str = "datakit>=1.0") -> Path:
    root = tmp_path / "proj"
    root.mkdir(parents=True, exist_ok=True)
    deps = json.dumps([requirement] if requirement else [])
    (root / "pyproject.toml").write_text(f'[project]\nname = "proj"\nversion = "0"\ndependencies = {deps}\n', encoding="utf-8")
    (root / "app.py").write_text(textwrap.dedent(source), encoding="utf-8")
    return root


USES_SEP = textwrap.dedent("""
    import datakit
    frame = datakit.read_table("x.csv", sep=";")
    frame.groupby("k")
""")


def floor(root: Path, releases_dir: Path, tmp_path: Path, **kwargs):
    kwargs.setdefault("cache_dir", tmp_path / "cache")
    report = analyze_floor(root, find_links=releases_dir, **kwargs)
    return report, report.dependencies.get("datakit")


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------

def test_too_low_floor_with_evidence(tmp_path, releases_dir, installed):
    root = project(tmp_path, USES_SEP, "datakit>=1.0")
    _, dep = floor(root, releases_dir, tmp_path)
    assert dep.status == TOO_LOW
    assert dep.declared_floor == "1.0"
    assert dep.inferred_floor == "1.3"
    assert dep.inferred_exact
    assert dep.binding == ["datakit.read_table"]
    assert set(dep.failing_at_declared) == {"datakit.read_table", "datakit.frame.Frame.groupby"}
    read = next(r for r in dep.requirements if r.name == "datakit.read_table")
    assert "no parameter named 'sep'" in read.observations["1.2"][1]
    assert read.introduced == "1.3"
    assert "present in 1.3" in read.introduced_evidence
    assert dep.reference_version == "1.4"


def test_verified_floor(tmp_path, releases_dir, installed):
    root = project(tmp_path, USES_SEP, "datakit>=1.3")
    _, dep = floor(root, releases_dir, tmp_path)
    assert dep.status == VERIFIED, dep.summary
    assert dep.inferred_floor == dep.declared_floor == "1.3"


def test_over_tight_floor(tmp_path, releases_dir, installed):
    root = project(tmp_path, USES_SEP, "datakit>=1.4")
    _, dep = floor(root, releases_dir, tmp_path)
    assert dep.status == OVER_TIGHT
    assert dep.inferred_floor == "1.3"
    assert "API availability only" in dep.summary


def test_keyword_argument_introduced_later(tmp_path, releases_dir, installed):
    root = project(tmp_path, """
        from datakit import Frame
        Frame().merge(Frame(), on="id")
    """, "datakit>=1.0")
    _, dep = floor(root, releases_dir, tmp_path)
    assert dep.status == TOO_LOW
    assert dep.inferred_floor == "1.1"
    merge = next(r for r in dep.requirements if r.name.endswith("merge"))
    assert merge.observations["1.0"][0] == "signature"
    assert "'on'" in merge.observations["1.0"][1]


def test_positional_use_of_the_same_api_needs_no_newer_release(tmp_path, releases_dir, installed):
    root = project(tmp_path, """
        from datakit import Frame
        Frame().merge(Frame())
    """, "datakit>=1.0")
    _, dep = floor(root, releases_dir, tmp_path)
    assert dep.status == VERIFIED
    assert dep.inferred_floor == "1.0"
    assert any("oldest readable release" in note for note in dep.notes)


def test_unresolved_usage_makes_it_partially_analyzable(tmp_path, releases_dir, installed):
    root = project(tmp_path, USES_SEP + "\nresult = datakit.read_table('y')\nresult.whatever.go()\n", "datakit>=1.3")
    _, dep = floor(root, releases_dir, tmp_path)
    assert dep.status == PARTIALLY_ANALYZABLE
    assert dep.unresolved >= 1
    assert dep.coverage is not None and dep.coverage < 1


def test_dynamic_api_is_not_analysable(tmp_path, releases_dir, installed):
    root = project(tmp_path, USES_SEP + "\ndatakit.made_at_runtime()\n", "datakit>=1.3")
    _, dep = floor(root, releases_dir, tmp_path)
    assert dep.status == PARTIALLY_ANALYZABLE
    dynamic = next(r for r in dep.requirements if r.name == "datakit.made_at_runtime")
    assert not dynamic.analyzable
    assert "not found in the installed version" in dynamic.reason


def test_too_low_wins_even_when_partially_analysable(tmp_path, releases_dir, installed):
    root = project(tmp_path, USES_SEP + "\ndatakit.made_at_runtime()\n", "datakit>=1.0")
    _, dep = floor(root, releases_dir, tmp_path)
    assert dep.status == TOO_LOW


def test_removed_api_is_reported(tmp_path, releases_dir, installed):
    root = project(tmp_path, "import datakit\ndatakit.mean([1])\n", "datakit>=1.2")
    _, dep = floor(root, releases_dir, tmp_path)
    assert dep.status == VERIFIED
    assert dep.removals == [{"api": "datakit.mean", "removed_in": "1.5", "state": "missing", "detail": dep.removals[0]["detail"]}]
    assert any("upper bound (<1.5)" in note for note in dep.notes)
    _, dep = floor(root, releases_dir, tmp_path, check_removals=False)
    assert dep.removals == []


def test_no_lower_bound_counts_the_oldest_release(tmp_path, releases_dir, installed):
    root = project(tmp_path, USES_SEP, "datakit")
    _, dep = floor(root, releases_dir, tmp_path)
    assert dep.status == TOO_LOW
    assert dep.declared_floor == "1.0"
    assert "no minimum declared" in dep.declared_floor_note


def test_unknown_without_release_history(tmp_path, installed):
    empty = tmp_path / "empty"
    empty.mkdir()
    root = project(tmp_path, USES_SEP, "datakit>=1.0")
    _, dep = floor(root, empty, tmp_path)
    assert dep.status == UNKNOWN
    assert "no usable release" in dep.summary


def test_unreadable_releases_are_skipped_and_reported(tmp_path, releases_dir, installed):
    (releases_dir / "datakit-1.2-py3-none-any.whl").write_bytes(b"not a zip file")
    root = project(tmp_path, USES_SEP, "datakit>=1.0")
    _, dep = floor(root, releases_dir, tmp_path, use_cache=False)
    assert dep.status == TOO_LOW
    assert dep.inferred_floor == "1.3"
    assert "1.2" in dep.unusable_versions
    assert "not a readable zip" in dep.unusable_versions["1.2"]


def test_explain_finds_every_introduction(tmp_path, releases_dir, installed):
    root = project(tmp_path, USES_SEP, "datakit>=1.3")
    _, dep = floor(root, releases_dir, tmp_path, explain=["datakit"])
    introduced = {r.name: r.introduced for r in dep.requirements}
    assert introduced["datakit.read_table"] == "1.3"
    assert introduced["datakit.frame.Frame.groupby"] == "1.2"


def test_undeclared_and_unused_dependencies_are_listed(tmp_path, releases_dir, installed):
    root = project(tmp_path, "import datakit\ndatakit.mean([1])\n", requirement="")
    report, dep = floor(root, releases_dir, tmp_path)
    assert dep is None
    assert report.not_analysed[0]["distribution"] == "datakit"
    assert "not declared" in report.not_analysed[0]["reason"]

    root2 = project(tmp_path / "other", "print('no imports')\n", "datakit>=1.0")
    report, _ = floor(root2, releases_dir, tmp_path)
    assert report.not_analysed and "no usage found" in report.not_analysed[0]["reason"]


# ---------------------------------------------------------------------------
# Cache and offline use
# ---------------------------------------------------------------------------

class FakeIndex:
    """Serves a PyPI JSON listing and the wheels from memory; counts requests."""

    def __init__(self, files: dict[str, bytes], yanked: frozenset[str] = frozenset()) -> None:
        self.files = files
        self.requests: list[str] = []
        self.listing = {"releases": {}}
        for filename, data in files.items():
            version = filename.split("-")[1]
            self.listing["releases"].setdefault(version, []).append({
                "filename": filename, "url": f"https://files.example/{filename}",
                "digests": {"sha256": hashlib.sha256(data).hexdigest()}, "size": len(data), "yanked": version in yanked,
            })

    def __call__(self, url: str, limit: int) -> bytes:
        self.requests.append(url)
        if url.endswith("/json"):
            return json.dumps(self.listing).encode()
        return self.files[url.rsplit("/", 1)[1]]


def fake_index(**kwargs) -> FakeIndex:
    return FakeIndex({f"datakit-{v}-py3-none-any.whl": wheel_bytes("datakit", v, datakit_sources(v)) for v in VERSIONS}, **kwargs)


def test_cached_snapshots_allow_offline_analysis(tmp_path, installed):
    root = project(tmp_path, USES_SEP, "datakit>=1.0")
    fake = fake_index()
    with ApiCache(tmp_path / "cache") as cache:
        history = ReleaseHistory(PyPIIndex("https://index.example", fetch=fake), cache)
        report = analyze_floor(root, history=history)
    first = report.dependencies["datakit"]
    assert first.status == TOO_LOW
    downloads = [u for u in fake.requests if not u.endswith("/json")]
    assert len(downloads) == len(set(downloads)) == len(report.downloads)

    def refuse(url: str, limit: int) -> bytes:
        raise AssertionError(f"offline run contacted {url}")

    with ApiCache(tmp_path / "cache") as cache:
        history = ReleaseHistory(PyPIIndex("https://index.example", fetch=refuse), cache, offline=True)
        report = analyze_floor(root, history=history)
    again = report.dependencies["datakit"]
    assert (again.status, again.inferred_floor, again.binding) == (first.status, first.inferred_floor, first.binding)
    assert report.downloads == []


def test_offline_without_cache_is_unknown(tmp_path, installed):
    root = project(tmp_path, USES_SEP, "datakit>=1.0")
    with ApiCache(tmp_path / "empty-cache") as cache:
        history = ReleaseHistory(PyPIIndex("https://index.example", fetch=fake_index()), cache, offline=True)
        report = analyze_floor(root, history=history)
    dep = report.dependencies["datakit"]
    assert dep.status == UNKNOWN
    assert "offline" in dep.summary


def test_corrupt_cache_entries_are_ignored(tmp_path, installed):
    root = project(tmp_path, USES_SEP, "datakit>=1.0")
    with ApiCache(tmp_path / "cache") as cache:
        analyze_floor(root, history=ReleaseHistory(PyPIIndex("https://index.example", fetch=fake_index()), cache))
        with cache._connection:
            cache._connection.execute("UPDATE snapshots SET data = ?", (b"garbage",))
            cache._connection.execute("UPDATE listings SET data = ?", ("[{]",))
    fake = fake_index()
    with ApiCache(tmp_path / "cache") as cache:
        report = analyze_floor(root, history=ReleaseHistory(PyPIIndex("https://index.example", fetch=fake), cache))
    assert report.dependencies["datakit"].status == TOO_LOW
    assert any("unreadable" in note for note in report.notes)


def test_yanked_and_prereleases_are_not_floors(tmp_path, installed):
    files = {f"datakit-{v}-py3-none-any.whl": wheel_bytes("datakit", v, datakit_sources(v)) for v in VERSIONS}
    files["datakit-1.3rc1-py3-none-any.whl"] = wheel_bytes("datakit", "1.3rc1", datakit_sources("1.3"))
    fake = FakeIndex(files, yanked=frozenset({"1.3"}))
    root = project(tmp_path, USES_SEP, "datakit>=1.0")
    report = analyze_floor(root, history=ReleaseHistory(PyPIIndex("https://index.example", fetch=fake), None))
    dep = report.dependencies["datakit"]
    assert dep.inferred_floor == "1.4"  # 1.3 is yanked, 1.3rc1 is a pre-release
    assert "1.3" not in dep.versions_inspected and "1.3rc1" not in dep.versions_inspected


# ---------------------------------------------------------------------------
# Release sources and archive safety
# ---------------------------------------------------------------------------

def test_index_requires_https():
    with pytest.raises(ReleaseError, match="HTTPS"):
        PyPIIndex("http://pypi.example")


def test_download_digest_must_match(tmp_path):
    fake = fake_index()
    index = PyPIIndex("https://index.example", fetch=fake)
    release = next(r for r in index.releases("datakit") if str(r.version) == "1.0")
    fake.files[release.files[0].filename] = b"tampered"
    with pytest.raises(ReleaseError, match="SHA-256 mismatch"):
        index.read("datakit", release.files[0])


def test_files_without_digest_are_refused():
    document = {"releases": {"1.0": [{"filename": "datakit-1.0-py3-none-any.whl", "url": "https://x/y.whl"}]}}
    release = parse_pypi_json(document, "test")[0]
    with pytest.raises(ReleaseError, match="no SHA-256"):
        PyPIIndex("https://index.example", fetch=lambda url, limit: b"").read("datakit", release.files[0])


def test_listing_parser_ignores_malformed_entries():
    document = {"releases": {
        "not a version": [{"filename": "a.whl", "url": "https://x"}],
        "1.0": [{"filename": 3}, "junk", {"filename": "datakit-1.0.tar.gz", "url": "https://x/d.tar.gz", "digests": {"sha256": "ab"}}],
        "2.0": "junk",
    }}
    releases = parse_pypi_json(document, "test")
    assert [str(r.version) for r in releases] == ["1.0"]
    assert releases[0].files[0].sha256 == "ab"
    with pytest.raises(ReleaseError, match="unexpected JSON"):
        parse_pypi_json({"info": {}}, "test")


def test_wheel_members_with_unsafe_paths_are_ignored():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("datakit/__init__.py", "def ok(): pass\n")
        archive.writestr("../datakit/evil.py", "def evil(): pass\n")
        archive.writestr("/abs/datakit/x.py", "def x(): pass\n")
        archive.writestr("datakit/fast.cpython-312-x86_64-linux-gnu.so", b"\x7fELF")
    snapshot = snapshot_from_archive("datakit", "1.0", "datakit-1.0-py3-none-any.whl", buffer.getvalue(), ["datakit"])
    assert set(snapshot.modules) == {"datakit"}
    assert snapshot.opaque == {"datakit.fast"}
    index = snapshot.index()
    assert index.resolve("datakit.ok").status == "found"
    assert index.resolve("datakit.fast.thing").status == "unknown"


def test_zip_bombs_are_refused():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("datakit/__init__.py", "x = 1\n" + "#" * 4_000_000)
    with pytest.raises(ReleaseError, match="compression ratio"):
        snapshot_from_archive("datakit", "1.0", "datakit-1.0-py3-none-any.whl", buffer.getvalue(), ["datakit"])


def tar_bytes(members: list[tuple[tarfile.TarInfo, bytes | None]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for info, data in members:
            archive.addfile(info, io.BytesIO(data) if data is not None else None)
    return buffer.getvalue()


def regular(name: str, text: str) -> tuple[tarfile.TarInfo, bytes]:
    data = text.encode()
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


def test_sdist_with_src_layout_and_links():
    link = tarfile.TarInfo("datakit-1.0/src/datakit/linked.py")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    data = tar_bytes([
        regular("datakit-1.0/setup.py", "raise SystemExit('never run')\n"),
        regular("datakit-1.0/src/datakit/__init__.py", "from datakit.core import go\n"),
        regular("datakit-1.0/src/datakit/core.py", "def go(a, *, fast=False): pass\n"),
        regular("datakit-1.0/src/datakit/tests/test_core.py", "def test(): pass\n"),
        regular("datakit-1.0/docs/conf.py", "x = 1\n"),
        (link, None),
    ])
    snapshot = snapshot_from_archive("datakit", "1.0", "datakit-1.0.tar.gz", data, ["datakit"])
    assert set(snapshot.modules) == {"datakit", "datakit.core"}
    assert snapshot.index().resolve("datakit.go").canonical == "datakit.core.go"


def test_sdist_without_the_package_reports_a_problem():
    data = tar_bytes([regular("other-1.0/other/__init__.py", "x = 1\n")])
    snapshot = snapshot_from_archive("datakit", "1.0", "datakit-1.0.tar.gz", data, ["datakit"])
    assert snapshot.modules == {}
    assert any("no module named datakit" in p for p in snapshot.problems)


def test_local_directory_ignores_unrelated_files(tmp_path, releases_dir):
    (releases_dir / "other-1.0-py3-none-any.whl").write_bytes(b"x")
    (releases_dir / "README.txt").write_text("hi")
    releases = LocalDirectory(releases_dir).releases("DataKit")
    assert [str(r.version) for r in releases] == VERSIONS


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_floor_text_json_strict_and_explain(tmp_path, releases_dir, installed, monkeypatch, capsys):
    root = project(tmp_path, USES_SEP, "datakit>=1.0")
    monkeypatch.chdir(root)
    cache = str(tmp_path / "cache")
    assert main(["floor", "--find-links", str(releases_dir), "--cache-dir", cache]) == 1
    out = capsys.readouterr().out
    assert "TOO_LOW" in out
    assert "datakit.read_table" in out
    assert "Summary: 1 TOO_LOW" in out

    assert main(["floor", "--find-links", str(releases_dir), "--cache-dir", cache, "--format", "json", "--output", "floor.json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["kind"] == "floor"
    assert data["dependencies"][0]["status"] == TOO_LOW
    assert json.loads((root / "floor.json").read_text(encoding="utf-8")) == data

    assert main(["floor", "--find-links", str(releases_dir), "--cache-dir", cache, "--explain", "datakit"]) == 1
    out = capsys.readouterr().out
    assert "introduced in 1.3" in out
    assert "versions inspected:" in out

    assert main(["floor", "--find-links", str(releases_dir), "--cache-dir", cache, "--explain", "nope"]) == 2
    assert "not checked" in capsys.readouterr().err


def test_cli_floor_strict_fails_on_over_tight(tmp_path, releases_dir, installed, monkeypatch, capsys):
    root = project(tmp_path, USES_SEP, "datakit>=1.4")
    monkeypatch.chdir(root)
    args = ["floor", "--find-links", str(releases_dir), "--no-cache"]
    assert main(args) == 0
    assert main([*args, "--strict"]) == 1
    assert "OVER_TIGHT" in capsys.readouterr().out


def test_cli_floor_rejects_conflicting_sources(tmp_path, releases_dir, monkeypatch, capsys):
    root = project(tmp_path, USES_SEP)
    monkeypatch.chdir(root)
    assert main(["floor", "--find-links", str(releases_dir), "--index-url", "https://x.example"]) == 2
    assert "either" in capsys.readouterr().err


def test_find_links_from_configuration(tmp_path, releases_dir, installed, monkeypatch, capsys):
    root = project(tmp_path, USES_SEP, "datakit>=1.3")
    with (root / "pyproject.toml").open("a", encoding="utf-8") as handle:
        handle.write(f"\n[tool.samanta]\nfind_links = {json.dumps(str(releases_dir))}\ncache_dir = 'cache'\n")
    monkeypatch.chdir(root)
    assert main(["floor"]) == 0
    assert "VERIFIED" in capsys.readouterr().out
    assert (root / "cache" / "api-cache.sqlite3").is_file()


# ---------------------------------------------------------------------------
# Regressions found by the real-PyPI run (docs/audit-0.2.md)
# ---------------------------------------------------------------------------

def history_with_module_added_in_1_2(directory: Path) -> None:
    for version in ("1.0", "1.1", "1.2"):
        files = {"modkit/__init__.py": ""}
        if version == "1.2":
            files["modkit/extra.py"] = "class Thing:\n    def go(self):\n        return 1\n\ndef helper():\n    return 2\n"
        (directory / f"modkit-{version}-py3-none-any.whl").write_bytes(wheel_bytes("modkit", version, files))


def test_api_in_a_module_that_did_not_exist_yet_is_missing_not_unknown(tmp_path, make_dist):
    wheels = tmp_path / "modkit-wheels"
    wheels.mkdir()
    history_with_module_added_in_1_2(wheels)
    make_dist("modkit", "1.2", {"modkit/__init__.py": "", "modkit/extra.py": "class Thing:\n    def go(self):\n        return 1\n\ndef helper():\n    return 2\n"})
    root = project(tmp_path, "from modkit.extra import helper, Thing\nhelper()\nThing().go()\n", "modkit>=1.0")
    report = analyze_floor(root, find_links=wheels, use_cache=False)
    dep = report.dependencies["modkit"]
    assert dep.status == TOO_LOW
    assert dep.inferred_floor == "1.2" and dep.inferred_exact
    helper = next(r for r in dep.requirements if r.name == "modkit.extra.helper")
    assert helper.observations["1.1"][0] == "missing"
    # A method whose class is absent is "unknown" (the class may have moved); the class itself is "missing".
    go = next(r for r in dep.requirements if r.name.endswith("Thing.go"))
    thing = next(r for r in dep.requirements if r.name == "modkit.extra.Thing")
    assert go.observations["1.1"][0] == "unknown"
    assert thing.observations["1.1"][0] == "missing"
