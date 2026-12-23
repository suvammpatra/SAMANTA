"""BREAK and API DIFF: changes between two releases, mapped to the project's usage.

A synthetic ``netkit`` 1.0 -> 2.0 series encodes one change of each kind.
1.0 is "installed", both releases are wheels in a ``--find-links`` directory,
and every test is offline and deterministic.

==================  ===========================================  ==========================
API                 change in 2.0                                expected finding
==================  ===========================================  ==========================
legacy_get          removed                                      api-removed / confirmed
fetch               ``verify`` removed; ``timeout`` 30 -> 10      call-incompatible + default-changed
connect             new required keyword-only ``tls``            call-incompatible
parse               function -> class                            kind-changed / possible
retry_policy        wrapped in an unknown decorator              call-unverifiable / unknown
accel               moved into a compiled module                 api-unverifiable / unknown
on_event            new required parameter, never called         signature-changed / possible
upload              new in 2.0, already used                     api-added / info
Client.get          deprecated with warnings.warn                api-deprecated / low
stream, Options,    unchanged                                    none
Client.close
download            new in 2.0, not used                         library change only
==================  ===========================================  ==========================
"""

from __future__ import annotations

import io
import json
import textwrap
import zipfile
from pathlib import Path

import pytest

from samanta.analyzers.api_diff import (
    ADDED,
    DEFAULT_CHANGED,
    DEPRECATED,
    PARAM_ABSORBED,
    PARAM_ADDED_OPTIONAL,
    PARAM_ADDED_REQUIRED,
    PARAM_KEYWORD_ONLY,
    PARAM_MOVED,
    PARAM_NOW_REQUIRED,
    PARAM_POSITIONAL_ONLY,
    PARAM_REMOVED,
    REMOVED,
    UNDETERMINED,
    VARARGS_REMOVED,
    VARKW_REMOVED,
    format_params,
    missing_required,
    param_changes,
)
from samanta.analyzers.api_index import Param, parse_module
from samanta.analyzers.breaking import BreakError, analyze_break
from samanta.analyzers.releases import ApiCache, LocalDirectory, ReleaseHistory, Snapshot
from samanta.cli import main
from samanta.evidence import CONFIRMED, POSSIBLE, UNKNOWN, Evidence, Finding, Location, sort_findings

NETKIT_1 = {
    "netkit/__init__.py": """
        import os
        from netkit.client import Client, Options, accel, connect, fetch, legacy_get, on_event, parse, retry_policy, stream
        """,
    "netkit/client.py": """
        class Client:
            def __init__(self, base, timeout=10):
                self.base = base
            def get(self, path, headers=None):
                return path
            def close(self):
                pass

        class Options:
            pass

        def fetch(url, timeout=30, verify=True):
            return url

        def connect(host, port):
            return host

        def legacy_get(url):
            return url

        def parse(text, strict=False):
            return text

        def retry_policy(n=3):
            return n

        def accel():
            return 1

        def stream(url, *chunks):
            return chunks

        def on_event(evt):
            return evt
        """,
}

NETKIT_2 = {
    "netkit/__init__.py": """
        import os
        from netkit.client import Client, Options, connect, download, fetch, on_event, parse, retry_policy, stream, upload
        from netkit._speedups import accel
        """,
    "netkit/client.py": """
        import warnings
        from functools import partial

        def instrumented(func):
            return func

        class Client:
            def __init__(self, base, timeout=10):
                self.base = base
            def get(self, path, headers=None):
                warnings.warn("Client.get is deprecated; use Client.request", DeprecationWarning, stacklevel=2)
                return path
            def close(self):
                pass

        class Options:
            pass

        def fetch(url, timeout=10):
            return url

        def connect(host, port, *, tls):
            return host

        class parse:
            def __init__(self, text, strict=False):
                self.text = text

        @instrumented
        def retry_policy(n=3):
            return n

        def stream(url, *chunks):
            return chunks

        def on_event(evt, ctx):
            return evt

        def upload(path):
            return path

        def download(url):
            return url
        """,
    "netkit/_speedups.cpython-313-x86_64-linux-gnu.so": "\x7fELF not really",
}

APP = """
    import netkit
    from netkit import Client, fetch

    client = Client("http://x", timeout=5)
    client.get("/a")
    client.close()
    fetch("http://a", verify=False)
    fetch("http://b")
    fetch("http://c", timeout=1)
    netkit.connect("h", 80)
    netkit.legacy_get("u")
    netkit.parse("t")
    netkit.retry_policy(5)
    netkit.accel()
    netkit.stream("u", b"1", b"2")
    hook = netkit.on_event
    netkit.upload("f")
    netkit.Options()
    netkit.ghost()
"""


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


def _dedent(files: dict[str, str]) -> dict[str, str]:
    return {path: textwrap.dedent(text) for path, text in files.items()}


@pytest.fixture
def wheels(tmp_path: Path) -> Path:
    directory = tmp_path / "wheels"
    directory.mkdir()
    for version, files in (("1.0", NETKIT_1), ("2.0", NETKIT_2)):
        (directory / f"netkit-{version}-py3-none-any.whl").write_bytes(wheel_bytes("netkit", version, _dedent(files)))
    return directory


@pytest.fixture
def netkit_project(tmp_path: Path, make_dist) -> Path:
    make_dist("netkit", "1.0", _dedent(NETKIT_1))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "proj"\nversion = "0"\ndependencies = ["netkit>=1.0"]\n', encoding="utf-8")
    (root / "app.py").write_text(textwrap.dedent(APP), encoding="utf-8")
    return root


def run_break(root: Path, wheels: Path, tmp_path: Path, **kwargs):
    kwargs.setdefault("cache_dir", tmp_path / "cache")
    return analyze_break(root, "netkit", find_links=wheels, **kwargs)


def by_code(report) -> dict[tuple[str, str], Finding]:
    return {(f.code, f.subject): f for f in report.findings}


def line_of(root: Path, text: str) -> int:
    for number, line in enumerate((root / "app.py").read_text(encoding="utf-8").splitlines(), start=1):
        if text in line:
            return number
    raise AssertionError(text)


# ---------------------------------------------------------------------------
# The project-level analysis
# ---------------------------------------------------------------------------

def test_every_change_kind_gives_the_documented_finding(netkit_project, wheels, tmp_path):
    report = run_break(netkit_project, wheels, tmp_path)
    assert (report.from_version, report.to_version) == ("1.0", "2.0")  # defaults: installed -> newest
    found = {(f.code, f.subject, f.certainty, f.severity) for f in report.findings}
    assert found == {(code, subject, *EXPECTED[(code, subject)]) for code, subject in EXPECTED}
    assert report.not_in_either == ["netkit.ghost"]
    assert report.fails("confirmed") and report.fails("possible") and not report.fails("never")


EXPECTED = {
    ("api-removed", "netkit.legacy_get"): (CONFIRMED, "high"),
    ("call-incompatible", "netkit.fetch"): (CONFIRMED, "high"),
    ("call-incompatible", "netkit.connect"): (CONFIRMED, "high"),
    ("default-changed", "netkit.fetch"): (POSSIBLE, "medium"),
    ("kind-changed", "netkit.parse"): (POSSIBLE, "medium"),
    ("signature-changed", "netkit.on_event"): (POSSIBLE, "medium"),
    ("call-unverifiable", "netkit.retry_policy"): (UNKNOWN, "medium"),
    ("api-unverifiable", "netkit.accel"): (UNKNOWN, "medium"),
    ("api-added", "netkit.upload"): (CONFIRMED, "info"),
    ("api-deprecated", "netkit.Client.get"): (CONFIRMED, "low"),
}


def test_findings_point_at_the_affected_call_sites(netkit_project, wheels, tmp_path):
    findings = by_code(run_break(netkit_project, wheels, tmp_path))
    incompatible = findings[("call-incompatible", "netkit.fetch")]
    assert [loc.line for loc in incompatible.locations] == [line_of(netkit_project, "verify=False")]
    assert "no parameter named 'verify'" in incompatible.message
    # both calls that do not pass `timeout` rely on its default; the one passing it does not
    relying = findings[("default-changed", "netkit.fetch")]
    assert [loc.line for loc in relying.locations] == [line_of(netkit_project, "verify=False"), line_of(netkit_project, '"http://b"')]
    assert "from 30 to 10" in relying.message
    connect = findings[("call-incompatible", "netkit.connect")]
    assert "missing required argument 'tls'" in connect.message
    assert [loc.line for loc in connect.locations] == [line_of(netkit_project, "connect(")]


def test_every_finding_carries_both_releases_and_the_usage_as_evidence(netkit_project, wheels, tmp_path):
    report = run_break(netkit_project, wheels, tmp_path)
    for finding in report.findings:
        kinds = [e.kind for e in finding.evidence]
        assert kinds.count("release-snapshot") >= 2, finding.code
        assert "static-usage" in kinds
        sources = " ".join(e.source for e in finding.evidence)
        assert "netkit-1.0-py3-none-any.whl" in sources and "netkit-2.0-py3-none-any.whl" in sources
    removed = by_code(report)[("api-removed", "netkit.legacy_get")]
    assert any("before: netkit.legacy_get is a function (url)" in e.detail for e in removed.evidence)


def test_unknowns_explain_why(netkit_project, wheels, tmp_path):
    findings = by_code(run_break(netkit_project, wheels, tmp_path))
    accel = findings[("api-unverifiable", "netkit.accel")]
    assert "compiled module" in accel.message and accel.limitations
    decorated = findings[("call-unverifiable", "netkit.retry_policy")]
    assert "decorator" in decorated.message


def test_unchanged_apis_produce_no_findings(netkit_project, wheels, tmp_path):
    report = run_break(netkit_project, wheels, tmp_path)
    subjects = {f.subject for f in report.findings}
    assert not subjects & {"netkit.stream", "netkit.Options", "netkit.Client", "netkit.Client.close"}
    assert report.apis_unchanged >= 4
    assert report.apis_checked == report.apis_unchanged + len(subjects) + len(report.not_in_either)


def test_reverse_direction_is_a_plain_diff(netkit_project, wheels, tmp_path):
    report = run_break(netkit_project, wheels, tmp_path, from_version="2.0", to_version="1.0")
    found = {(f.code, f.subject) for f in report.findings}
    assert ("api-removed", "netkit.upload") in found
    assert ("api-added", "netkit.legacy_get") in found


def test_json_is_deterministic_and_complete(netkit_project, wheels, tmp_path):
    first = run_break(netkit_project, wheels, tmp_path, all_changes=True).to_dict()
    second = run_break(netkit_project, wheels, tmp_path, all_changes=True).to_dict()
    assert first.pop("downloads") and second.pop("downloads") == []  # what this run read; the second is served by the cache
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert first["kind"] == "break" and first["schema_version"] == 1
    assert first["summary"]["certainty"] == {"confirmed": 5, "possible": 3, "unknown": 2, "estimate": 0}
    assert first["summary"]["breaking"] == 6
    assert len({f["id"] for f in first["findings"]}) == len(first["findings"])
    assert first["unassessed"]["not_in_either_release"] == ["netkit.ghost"]


def test_all_changes_lists_library_changes_without_imports_of_other_packages(netkit_project, wheels, tmp_path):
    report = run_break(netkit_project, wheels, tmp_path, all_changes=True)
    changes = {c.api: c for c in report.library_changes}
    assert changes["netkit.legacy_get"].kind == REMOVED
    assert changes["netkit.download"].kind == ADDED  # not used by the project, still listed
    assert changes["netkit.Client.get"].kind == DEPRECATED
    assert changes["netkit.accel"].kind == UNDETERMINED
    assert changes["netkit.fetch"].breaking
    assert not any(api.endswith((".os", ".warnings", ".partial")) for api in changes)
    assert "netkit.stream" not in changes


def test_cached_snapshots_make_break_work_offline(netkit_project, wheels, tmp_path):
    cache = tmp_path / "cache"
    online = run_break(netkit_project, wheels, tmp_path, cache_dir=cache)
    # replace the wheel directory by an empty one: only the cache can answer now
    with ApiCache(cache) as api_cache:
        history = ReleaseHistory(LocalDirectory(wheels), api_cache)
        offline = analyze_break(netkit_project, "netkit", history=history)
    assert [f.to_dict() for f in offline.findings] == [f.to_dict() for f in online.findings]
    assert offline.downloads == []


def test_errors_are_explicit(netkit_project, wheels, tmp_path):
    with pytest.raises(BreakError, match="not in the release list"):
        run_break(netkit_project, wheels, tmp_path, to_version="9.9")
    with pytest.raises(BreakError, match="same version"):
        run_break(netkit_project, wheels, tmp_path, to_version="1.0")
    with pytest.raises(BreakError, match="not a valid version"):
        run_break(netkit_project, wheels, tmp_path, from_version="one")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(BreakError, match="no releases of netkit"):
        analyze_break(netkit_project, "netkit", find_links=empty, cache_dir=tmp_path / "c2")


def test_offline_without_cache_is_an_error_not_an_empty_report(netkit_project, tmp_path):
    with pytest.raises(BreakError, match="offline"):
        analyze_break(netkit_project, "netkit", offline=True, cache_dir=tmp_path / "nothing", to_version="2.0")


def test_a_dependency_the_project_does_not_import(tmp_path, wheels, make_dist):
    make_dist("netkit", "1.0", _dedent(NETKIT_1))
    root = tmp_path / "other"
    root.mkdir()
    (root / "app.py").write_text("print('no netkit here')\n", encoding="utf-8")
    report = analyze_break(root, "netkit", find_links=wheels, cache_dir=tmp_path / "cache", all_changes=True)
    assert report.findings == [] and report.apis_checked == 0
    assert any("do not import netkit" in note for note in report.notes)
    assert report.library_changes  # the library diff is still available


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_text_json_and_exit_codes(netkit_project, wheels, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(netkit_project)
    cache = str(tmp_path / "cache")
    code = main(["break", "netkit", "--find-links", str(wheels), "--cache-dir", cache])
    out = capsys.readouterr().out
    assert code == 1
    assert "netkit 1.0 -> 2.0" in out
    assert "CONFIRMED" in out and "api-removed" in out and "app.py:" in out
    assert "netkit.ghost" in out  # unassessed names are shown, not hidden

    code = main(["break", "netkit", "--find-links", str(wheels), "--cache-dir", cache, "--format", "json", "--all-changes"])
    data = json.loads(capsys.readouterr().out)
    assert code == 1 and data["kind"] == "break" and "library_changes" in data

    assert main(["break", "netkit", "--find-links", str(wheels), "--cache-dir", cache, "--fail-on", "never"]) == 0
    capsys.readouterr()

    output = tmp_path / "break.json"
    assert main(["break", "netkit", "--find-links", str(wheels), "--cache-dir", cache, "--format", "json", "--output", str(output)]) == 1
    assert json.loads(output.read_text(encoding="utf-8"))["distribution"] == "netkit"


def test_cli_reports_errors_with_exit_2(netkit_project, wheels, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(netkit_project)
    code = main(["break", "netkit", "--find-links", str(wheels), "--cache-dir", str(tmp_path / "c"), "--to", "7.0"])
    assert code == 2
    assert "not in the release list" in capsys.readouterr().err


def test_cli_passes_when_nothing_breaks(netkit_project, wheels, tmp_path, capsys, monkeypatch):
    (netkit_project / "app.py").write_text("import netkit\nnetkit.stream('u')\nnetkit.Options()\n", encoding="utf-8")
    monkeypatch.chdir(netkit_project)
    assert main(["break", "netkit", "--find-links", str(wheels), "--cache-dir", str(tmp_path / "c")]) == 0
    assert "No changes affect" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# API DIFF units
# ---------------------------------------------------------------------------

def P(name, kind="positional", default=None, has_default=None):  # noqa: N802 - test shorthand
    return Param(name, kind, has_default if has_default is not None else default is not None, default)


@pytest.mark.parametrize(
    ("old", "new", "code", "breaking"),
    [
        ([P("a"), P("b", default="1")], [P("a")], PARAM_REMOVED, True),
        ([P("a"), P("b", default="1")], [P("a"), P("kw", "var-keyword")], PARAM_ABSORBED, True),
        ([P("a"), P("b", "keyword-only", "1")], [P("a"), P("kw", "var-keyword")], PARAM_ABSORBED, False),
        ([P("a")], [P("a"), P("b")], PARAM_ADDED_REQUIRED, True),
        ([P("a")], [P("a"), P("b", default="None")], PARAM_ADDED_OPTIONAL, False),
        ([P("a", default="1")], [P("a")], PARAM_NOW_REQUIRED, True),
        ([P("a"), P("b", default="1")], [P("a"), P("b", "keyword-only", "1")], PARAM_KEYWORD_ONLY, True),
        ([P("a")], [P("a", "positional-only")], PARAM_POSITIONAL_ONLY, True),
        ([P("a"), P("b")], [P("b"), P("a")], PARAM_MOVED, True),
        ([P("a", default="1")], [P("a", default="2")], DEFAULT_CHANGED, False),
        ([P("a"), P("rest", "var-positional")], [P("a")], VARARGS_REMOVED, True),
        ([P("a"), P("kw", "var-keyword")], [P("a")], VARKW_REMOVED, True),
    ],
)
def test_param_changes(old, new, code, breaking):
    changes = param_changes(old, new)
    matching = [c for c in changes if c.code == code]
    assert matching, changes
    assert matching[0].breaking is breaking


def test_identical_signatures_have_no_changes():
    params = [P("a", "positional-only"), P("b"), P("args", "var-positional"), P("c", "keyword-only", "'x'"), P("kw", "var-keyword")]
    assert param_changes(params, list(params)) == []
    assert format_params(params) == "(a, /, b, *args, c='x', **kw)"


def test_unknown_default_text_is_not_reported_as_a_change():
    assert param_changes([P("a", has_default=True)], [P("a", default="2")]) == []


@pytest.mark.parametrize(
    ("positional", "keywords", "star", "missing"),
    [
        (1, [], False, "missing required argument 'b'"),
        (2, [], False, None),
        (1, ["b"], False, None),
        (0, [], True, None),
        (2, [], False, None),
    ],
)
def test_missing_required(positional, keywords, star, missing):
    params = [P("a"), P("b"), P("c", default="1"), P("d", "keyword-only", "2")]
    assert missing_required(params, positional, keywords, star) == missing


def test_missing_required_keyword_only():
    params = [P("a"), P("tls", "keyword-only")]
    assert missing_required(params, 1, [], False) == "missing required argument 'tls'"
    assert missing_required(params, 1, ["tls"], False) is None


# ---------------------------------------------------------------------------
# Snapshot format 2 and the evidence model
# ---------------------------------------------------------------------------

def test_parser_records_defaults_and_deprecations():
    source = textwrap.dedent("""
        import warnings
        from typing_extensions import deprecated

        def f(a, b=3, *, c="x", d=None): ...

        @deprecated("use g() instead")
        def old(): ...

        def warns(x):
            warnings.warn("going away", category=FutureWarning)

        def conditional(x):
            if x:
                warnings.warn("only sometimes", DeprecationWarning)

        def other_warning():
            warnings.warn("not a deprecation", UserWarning)

        @deprecated("Klass is old")
        class Klass: ...
    """).encode()
    info = parse_module("m", False, source, stub=False)
    assert [(p.name, p.default) for p in info.names["f"].params] == [("a", None), ("b", "3"), ("c", "'x'"), ("d", "None")]
    assert info.names["old"].deprecated == "@deprecated: use g() instead"
    assert info.names["warns"].deprecated == "warns FutureWarning: going away"
    assert info.names["conditional"].deprecated is None  # conditional warnings are not a declaration
    assert info.names["other_warning"].deprecated is None
    assert info.names["Klass"].deprecated == "@deprecated: Klass is old"
    assert info.names["old"].signature_uncertain is False  # @deprecated keeps the signature


def test_long_defaults_are_truncated():
    info = parse_module("m", False, ("def f(a=" + repr("x" * 500) + "): ...\n").encode(), stub=False)
    default = info.names["f"].params[0].default
    assert default is not None and len(default) == 200 and default.endswith("...")


def test_snapshot_round_trip_keeps_new_fields(wheels):
    from samanta.analyzers.releases import snapshot_from_archive

    data = (wheels / "netkit-2.0-py3-none-any.whl").read_bytes()
    snapshot = snapshot_from_archive("netkit", "2.0", "netkit-2.0-py3-none-any.whl", data, ("netkit",))
    again = Snapshot.from_dict(json.loads(json.dumps(snapshot.to_dict())))
    get = again.infos["netkit.client"].names["Client"].members["get"]
    assert get.deprecated and "use Client.request" in get.deprecated
    fetch = again.infos["netkit.client"].names["fetch"]
    assert fetch.params[1].default == "10"


def test_format_1_cache_entries_are_reparsed(tmp_path, wheels):
    import sqlite3
    import zlib

    from samanta.analyzers.releases import snapshot_from_archive

    data = (wheels / "netkit-1.0-py3-none-any.whl").read_bytes()
    snapshot = snapshot_from_archive("netkit", "1.0", "netkit-1.0-py3-none-any.whl", data, ("netkit",))
    with ApiCache(tmp_path) as cache:
        cache.store_snapshot(snapshot)
        assert cache.snapshot("netkit", "1.0", ("netkit",)) is not None
    connection = sqlite3.connect(tmp_path / "api-cache.sqlite3")
    with connection:
        connection.execute("UPDATE snapshots SET format = 1, data = ?", (zlib.compress(b'{"not": "a snapshot"}'),))
    connection.close()
    with ApiCache(tmp_path) as cache:
        assert cache.snapshot("netkit", "1.0", ("netkit",)) is None  # stale format: ignored, re-parsed on next use


def test_finding_requires_evidence_and_valid_vocabulary():
    evidence = [Evidence("heuristic", "test", "because")]
    with pytest.raises(ValueError, match="no evidence"):
        Finding("break", "x", CONFIRMED, "high", "d", "s", "m", [])
    with pytest.raises(ValueError, match="certainty"):
        Finding("break", "x", "sure", "high", "d", "s", "m", evidence)
    with pytest.raises(ValueError, match="severity"):
        Finding("break", "x", CONFIRMED, "critical", "d", "s", "m", evidence)
    with pytest.raises(ValueError, match="evidence kind"):
        Evidence("rumour", "x", "y")


def test_finding_ids_are_stable_and_round_trip():
    evidence = [Evidence("heuristic", "test", "because", {"n": 1})]
    a = Finding("break", "api-removed", CONFIRMED, "high", "d", "d.f", "gone", evidence, [Location("b.py", 2), Location("a.py", 1)])
    b = Finding("break", "api-removed", CONFIRMED, "high", "d", "d.f", "different wording", evidence, [Location("a.py", 1), Location("b.py", 2)])
    assert a.id == b.id and len(a.id) == 16
    assert Finding.from_dict(a.to_dict()).to_dict() == a.to_dict()
    low = Finding("break", "api-deprecated", CONFIRMED, "low", "d", "d.a", "m", evidence)
    unknown = Finding("break", "api-unverifiable", UNKNOWN, "medium", "d", "d.b", "m", evidence)
    assert [f.code for f in sort_findings([low, unknown, a])] == ["api-removed", "api-unverifiable", "api-deprecated"]


def test_default_target_skips_prereleases_and_needs_a_stable_release(netkit_project, tmp_path):
    only_rc = tmp_path / "rc"
    only_rc.mkdir()
    for version, files in (("1.0", NETKIT_1), ("2.0rc1", NETKIT_2)):
        (only_rc / f"netkit-{version}-py3-none-any.whl").write_bytes(wheel_bytes("netkit", version, _dedent(files)))
    with pytest.raises(BreakError, match="same version"):  # 2.0rc1 is not a default target; 1.0 is the newest stable
        analyze_break(netkit_project, "netkit", find_links=only_rc, cache_dir=tmp_path / "c")
    report = analyze_break(netkit_project, "netkit", find_links=only_rc, cache_dir=tmp_path / "c", to_version="2.0rc1")
    assert report.to_version == "2.0rc1" and report.findings


def test_dependency_neither_installed_nor_declared_is_attributed_by_name(tmp_path, wheels):
    root = tmp_path / "bare"
    root.mkdir()
    (root / "app.py").write_text(textwrap.dedent(APP), encoding="utf-8")
    report = analyze_break(root, "netkit", from_version="1.0", find_links=wheels, cache_dir=tmp_path / "cache")
    # usage is mapped against the 1.0 release itself, so instance methods (client.get) resolve as when installed
    assert {(f.code, f.subject) for f in report.findings} == {code_subject for code_subject in EXPECTED}
    assert report.unresolved_references == 0
    with pytest.raises(BreakError, match="not installed; pass --from"):
        analyze_break(root, "netkit", find_links=wheels, cache_dir=tmp_path / "cache")


def test_new_positional_parameter_after_varargs_is_not_breaking_by_itself():
    changes = param_changes([P("args", "var-positional")], [P("cmd"), P("args", "var-positional")])
    assert [(c.code, c.breaking) for c in changes] == [(PARAM_ADDED_REQUIRED, False)]
    assert missing_required([P("cmd"), P("args", "var-positional")], 0, [], False) == "missing required argument 'cmd'"


def test_implicit_imports_in_plain_modules_are_not_public_api():
    from samanta.analyzers.api_diff import public_names
    from samanta.analyzers.api_index import ApiIndex, ModuleSource

    files = {
        "pkg/__init__.py": b"from pkg.core import Thing\nfrom pkg.types import Kind\n",
        "pkg/core.py": b"from pkg.types import Kind\nclass Thing:\n    def run(self): ...\n",
        "pkg/types.py": b"class Kind: ...\n",
        "pkg/explicit.py": b"from pkg.types import Kind\n__all__ = ['Kind']\n",
    }
    source = ModuleSource.from_paths(list(files), lambda path: files[path], "test", roots=("pkg",))
    index = ApiIndex(source)
    names = public_names(index, source.modules, ("pkg",))
    assert "pkg.Kind" in names and "pkg.Thing.run" in names  # package __init__ re-exports count
    assert "pkg.explicit.Kind" in names  # listed in __all__
    assert "pkg.core.Kind" not in names  # plain import in a plain module


# ---------------------------------------------------------------------------
# SURFACE additions used by BREAK (keyword-only, default off: 1.x behaviour unchanged)
# ---------------------------------------------------------------------------

def test_surface_import_hints_attribute_unmapped_imports(tmp_path):
    from samanta.analyzers.api_surface import analyze_surface

    root = tmp_path / "hinted"
    root.mkdir()
    (root / "app.py").write_text("import netkit\nnetkit.fetch('u')\n", encoding="utf-8")
    plain = analyze_surface(root)
    assert "netkit" in plain.unmapped_imports and "netkit" not in plain.dependencies
    hinted = analyze_surface(root, import_hints={"netkit": "NetKit"})
    usage = hinted.dependencies["netkit"]
    assert "netkit.fetch" in usage.apis and "named by the caller" in usage.mapping


def test_surface_uses_a_supplied_index_instead_of_the_installed_one(tmp_path, wheels):
    from samanta.analyzers.api_surface import analyze_surface
    from samanta.analyzers.releases import snapshot_from_archive

    root = tmp_path / "indexed"
    root.mkdir()
    (root / "app.py").write_text("from netkit import Client\nc = Client('b')\nc.get('/')\nimport netkit\nnetkit.legacy_get('x')\n", encoding="utf-8")
    data = (wheels / "netkit-2.0-py3-none-any.whl").read_bytes()
    index = snapshot_from_archive("netkit", "2.0", "netkit-2.0-py3-none-any.whl", data, ("netkit",)).index()
    report = analyze_surface(root, import_hints={"netkit": "netkit"}, indexes={"netkit": index})
    apis = report.dependencies["netkit"].apis
    assert apis["netkit.Client.get"].status == "found"  # receiver typed through the supplied index
    assert apis["netkit.legacy_get"].status == "missing"  # checked against 2.0, where it is gone


# ---------------------------------------------------------------------------
# Decorated functions (regression: the real click 8.0 -> 8.1 resultcallback miss)
# ---------------------------------------------------------------------------

CLIKIT_1 = {
    "clikit/__init__.py": """
        from clikit.core import Command, Group
        from clikit.decorators import group, plain, unannotated
        from clikit.render import render
        """,
    "clikit/render.py": """
        def render(obj, *, app=None, indent=0):
            return obj
        """,
    "clikit/core.py": """
        import typing as t
        F = t.TypeVar("F")

        class Command:
            def invoke(self):
                pass

        class Group(Command):
            def resultcallback(self, replace: bool = False) -> t.Callable[[F], F]:
                return lambda f: f
            def command(self, *args: t.Any, **kwargs: t.Any) -> t.Callable[[t.Callable[..., t.Any]], Command]:
                return lambda f: Command()
        """,
    "clikit/decorators.py": """
        import typing as t
        from clikit.core import Group

        def group(name=None, **attrs) -> "t.Callable[[t.Callable[..., t.Any]], Group]":
            return lambda f: Group()

        def plain(f):
            return f

        def unannotated(**attrs):
            return lambda f: f
        """,
}
CLIKIT_2 = dict(CLIKIT_1)
CLIKIT_2["clikit/core.py"] = CLIKIT_1["clikit/core.py"].replace("def resultcallback(", "def result_callback(")
CLIKIT_2["clikit/render.py"] = CLIKIT_1["clikit/render.py"].replace("*, app=None, indent=0", "*, indent=0, **kwargs")

CLIKIT_APP = """
    import clikit

    @clikit.group()
    def cli():
        pass

    @cli.resultcallback()
    def done(result):
        pass

    @cli.command()
    def sub():
        pass

    sub.invoke()

    @clikit.unannotated()
    def other():
        pass

    other.anything()

    clikit.render(1, app=None)
    clikit.render(2, indent=4)
"""


@pytest.fixture
def clikit(tmp_path: Path) -> tuple[Path, Path]:
    directory = tmp_path / "clikit-wheels"
    directory.mkdir()
    for version, files in (("1.0", CLIKIT_1), ("2.0", CLIKIT_2)):
        (directory / f"clikit-{version}-py3-none-any.whl").write_bytes(wheel_bytes("clikit", version, _dedent(files)))
    root = tmp_path / "cliproj"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "cliproj"\nversion = "0"\ndependencies = ["clikit"]\n', encoding="utf-8")
    (root / "app.py").write_text(textwrap.dedent(CLIKIT_APP), encoding="utf-8")
    return root, directory


def test_decorator_factories_give_the_decorated_name_its_class(clikit, make_dist):
    from samanta.analyzers.api_surface import analyze_surface

    root, _ = clikit
    make_dist("clikit", "1.0", _dedent(CLIKIT_1))
    usage = analyze_surface(root).dependencies["clikit"]
    assert {"clikit.core.Group.resultcallback", "clikit.core.Group.command", "clikit.core.Command.invoke"} <= set(usage.apis)
    assert usage.apis["clikit.core.Group.resultcallback"].references[0].kind == "call"
    # The decorator's result type is not annotated: the use is reported as unresolved, not dropped and not guessed.
    [unresolved] = usage.unresolved
    assert unresolved.expression.startswith("other.anything") and "@clikit.unannotated()" in unresolved.reason


def test_break_finds_a_removed_method_of_a_decorator_created_object(clikit, tmp_path):
    root, directory = clikit  # clikit is not installed: usage is mapped against the 1.0 release itself
    report = analyze_break(root, "clikit", from_version="1.0", to_version="2.0", find_links=directory, cache_dir=tmp_path / "c")
    [removed] = [f for f in report.findings if f.code == "api-removed"]
    assert removed.subject == "clikit.core.Group.resultcallback" and removed.certainty == CONFIRMED
    assert [str(loc) for loc in removed.locations] == [f"app.py:{line_of(root, '@cli.resultcallback()')}"]
    assert "clikit.core.Group.command" not in {f.subject for f in report.findings}  # unchanged: no finding


def test_callable_return_annotations_are_indexed():
    info = parse_module("m", False, textwrap.dedent('''
        import typing as t
        from collections.abc import Callable
        class G: ...
        def a() -> t.Callable[[int], G]: ...
        def b() -> "Callable[..., G]": ...
        def c() -> t.Callable[[int], t.Optional[G]]: ...
        def d() -> t.Callable[[int], list[G]]: ...
        def e() -> G: ...
    ''').encode(), stub=False)
    returns = {name: info.names[name].returns_callable for name in "abcde"}
    assert returns == {"a": "G", "b": "G", "c": "G", "d": None, "e": None}


def test_a_keyword_now_taken_only_by_kwargs_is_a_possible_finding_at_the_calls_that_pass_it(clikit, tmp_path):
    root, directory = clikit
    report = analyze_break(root, "clikit", from_version="1.0", to_version="2.0", find_links=directory, cache_dir=tmp_path / "c")
    [absorbed] = [f for f in report.findings if f.code == "keyword-absorbed"]
    assert absorbed.subject == "clikit.render" and absorbed.certainty == POSSIBLE and absorbed.severity == "medium"
    assert [str(loc) for loc in absorbed.locations] == [f"app.py:{line_of(root, 'clikit.render(1, app=None)')}"]  # not the indent= call
    assert "**kwargs" in absorbed.message and absorbed.limitations
    assert not [f for f in report.findings if f.code == "call-incompatible"]  # the call still binds


def test_a_name_bound_in_a_package_shadows_the_submodule_of_the_same_name():
    from samanta.analyzers.api_index import ApiIndex, ModuleSource

    files = {
        "pkg/__init__.py": "from pkg.render import render\nfrom . import tools\n",
        "pkg/render.py": "def render(obj):\n    return obj\n",
        "pkg/tools.py": "def helper():\n    pass\n",
    }
    index = ApiIndex(ModuleSource.from_paths(files, lambda path: files[path].encode(), "test"))
    render = index.resolve("pkg.render")
    assert (render.status, render.kind, render.canonical) == ("found", "function", "pkg.render.render")  # as in Python
    assert index.resolve("pkg.tools").kind == "module"  # ``from . import tools`` is the submodule itself
    assert index.resolve("pkg.tools.helper").status == "found"
