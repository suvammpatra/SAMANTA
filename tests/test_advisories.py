"""OSV advisory parsing, range evaluation, CVSS scoring, alias grouping and the local store (all offline)."""

from __future__ import annotations

import hashlib
import io
import json
import socket
import zipfile
from pathlib import Path

import pytest

from samanta.analyzers.advisories import (
    MAX_RECORD_BYTES,
    AdvisoryError,
    AdvisoryStore,
    cvss3_base_score,
    evaluate,
    fetch_osv,
    group_aliases,
    parse_osv,
    read_osv_documents,
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network access in an offline test")

    monkeypatch.setattr(socket.socket, "connect", refuse)


def record(adv_id="PYSEC-2024-1", package="demo", ranges=None, versions=None, **extra):
    affected = {"package": {"ecosystem": "PyPI", "name": package}}
    if ranges is not None:
        affected["ranges"] = [{"type": "ECOSYSTEM", "events": events} for events in ranges]
    if versions is not None:
        affected["versions"] = versions
    return {"id": adv_id, "affected": [affected], **extra}


# ---------------------------------------------------------------------------
# CVSS v3 base scores, checked against the published FIRST calculator values
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("vector", "score"), [
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N", 6.1),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
    ("CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N", 5.5),
    ("CVSS:3.0/AV:N/AC:L/PR:L/UI:R/S:C/C:L/I:L/A:N", 5.4),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N", 0.0),
    ("CVSS:3.1/AV:P/AC:H/PR:H/UI:R/S:U/C:L/I:N/A:N", 1.6),
])
def test_cvss3_base_score(vector, score):
    assert cvss3_base_score(vector) == score


@pytest.mark.parametrize("vector", ["", "CVSS:2.0/AV:N", "CVSS:3.1/AV:X/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", "CVSS:3.1/AV:N", "garbage"])
def test_invalid_cvss_vectors_have_no_score(vector):
    assert cvss3_base_score(vector) is None


def test_severity_from_cvss_or_ghsa_label():
    by_cvss = parse_osv(record(severity=[{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]), "t")
    assert by_cvss.severity == "high" and "9.8" in by_cvss.severity_basis
    by_label = parse_osv(record(database_specific={"severity": "MODERATE"}), "t")
    assert by_label.severity == "medium"
    assert parse_osv(record(), "t").severity is None


# ---------------------------------------------------------------------------
# Ranges: OSV ECOSYSTEM semantics
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("events", "version", "affected"), [
    ([{"introduced": "0"}, {"fixed": "2.0"}], "1.9", True),
    ([{"introduced": "0"}, {"fixed": "2.0"}], "2.0", False),
    ([{"introduced": "1.5"}, {"fixed": "2.0"}], "1.4", False),
    ([{"introduced": "1.0"}, {"last_affected": "1.3"}], "1.3", True),
    ([{"introduced": "1.0"}, {"last_affected": "1.3"}], "1.3.1", False),
    ([{"introduced": "1.0"}], "99", True),
    ([{"introduced": "1.0"}, {"fixed": "1.2"}, {"introduced": "2.0"}, {"fixed": "2.1"}], "1.5", False),
    ([{"introduced": "1.0"}, {"fixed": "1.2"}, {"introduced": "2.0"}, {"fixed": "2.1"}], "2.0.5", True),
])
def test_range_evaluation(events, version, affected):
    verdict = evaluate(parse_osv(record(ranges=[events]), "t"), "demo", version)
    assert verdict.affected is affected


def test_fixed_versions_are_reported():
    adv = parse_osv(record(ranges=[[{"introduced": "0"}, {"fixed": "1.2"}], [{"introduced": "2.0"}, {"fixed": "2.1.3"}]]), "t")
    verdict = evaluate(adv, "demo", "2.1")
    assert verdict.affected and "2.1.3" in verdict.fixed


def test_explicit_versions_list_and_conflicts_with_ranges():
    listed = parse_osv(record(versions=["1.0", "1.1"]), "t")
    assert evaluate(listed, "demo", "1.1").affected and not evaluate(listed, "demo", "1.2").affected
    conflicting = parse_osv(record(ranges=[[{"introduced": "0"}, {"fixed": "1.1"}]], versions=["1.0", "1.5"]), "t")
    verdict = evaluate(conflicting, "demo", "1.5")
    assert verdict.affected and verdict.problems  # listed but outside the ranges: affected, with the disagreement reported


def test_other_packages_and_ecosystems_are_ignored():
    adv = parse_osv({"id": "GHSA-aaaa-bbbb-cccc", "affected": [
        {"package": {"ecosystem": "npm", "name": "demo"}, "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}]}]},
        {"package": {"ecosystem": "PyPI", "name": "Other_Pkg"}, "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}]}]},
    ]}, "t")
    assert [a.package for a in adv.affected] == ["other-pkg"]
    assert not evaluate(adv, "demo", "1.0").affected


# ---------------------------------------------------------------------------
# Hostile and malformed input
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    [], "text", {"id": 5}, {"id": "../../etc/passwd"}, {"id": "A" * 500}, {"id": "PYSEC-1\nX"},
])
def test_malformed_records_are_rejected(bad):
    with pytest.raises(AdvisoryError):
        parse_osv(bad, "t")


def test_hostile_fields_are_bounded_and_cleaned():
    adv = parse_osv(record(
        summary="\x1b[31mred\x1b[0m" + "x" * 10_000,
        aliases=["CVE-2024-1", 5, "bad alias with spaces", "GHSA-xxxx-xxxx-xxxx"] + [f"CVE-2024-{i}" for i in range(2000)],
        references=[{"url": "javascript:alert(1)"}, {"url": "https://ok.example"}, "nope"],
        affected=[{"package": {"ecosystem": "PyPI", "name": "demo"},
                   "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0", "fixed": "1"}, {"fixed": 3}, {"weird": "1"}]}]}],
    ), "t")
    assert "\x1b" not in adv.summary and len(adv.summary) <= 300
    assert "bad alias with spaces" not in adv.aliases and len(adv.aliases) <= 500
    assert adv.references == ["https://ok.example"]
    assert adv.affected[0].ranges == []  # no valid single-key event survived


def test_fetch_reports_skipped_records_instead_of_hiding_them():
    pages = [{"vulns": [record("PYSEC-2024-1", ranges=[[{"introduced": "0"}]]), {"id": "../bad"}], "next_page_token": "p2"},
             {"vulns": [record("PYSEC-2024-2", ranges=[[{"introduced": "0"}]])]}]
    calls = []

    def post(url, body, limit):
        calls.append(json.loads(body))
        return json.dumps(pages[len(calls) - 1]).encode()

    problems: list[str] = []
    advisories = fetch_osv("demo", post, problems=problems)
    assert [a.id for a in advisories] == ["PYSEC-2024-1", "PYSEC-2024-2"]
    assert calls[1]["page_token"] == "p2"
    assert len(problems) == 1 and "skipped" in problems[0]


def test_fetch_rejects_non_json_responses():
    with pytest.raises(AdvisoryError):
        fetch_osv("demo", lambda url, body, limit: b"<html>")


def test_only_https_is_used_for_osv():
    from samanta.analyzers.advisories import _https_post

    with pytest.raises(AdvisoryError):
        _https_post("http://api.osv.dev/v1/query", b"{}", 100)


# ---------------------------------------------------------------------------
# Aliases
# ---------------------------------------------------------------------------

def test_aliases_group_and_prefer_pysec():
    a = parse_osv(record("GHSA-aaaa-bbbb-cccc", aliases=["CVE-2024-9"]), "t")
    b = parse_osv(record("PYSEC-2024-9", aliases=["CVE-2024-9"]), "t")
    c = parse_osv(record("PYSEC-2024-10"), "t")
    groups = group_aliases([a, b, c])
    assert sorted(len(g) for g in groups) == [1, 2]
    pair = next(g for g in groups if len(g) == 2)
    assert pair[0].id == "PYSEC-2024-9"


# ---------------------------------------------------------------------------
# Import and store
# ---------------------------------------------------------------------------

def test_import_file_directory_and_zip(tmp_path):
    one = record("PYSEC-2024-1", ranges=[[{"introduced": "0"}, {"fixed": "2"}]])
    (tmp_path / "a.json").write_text(json.dumps(one), encoding="utf-8")
    sub = tmp_path / "dir"
    sub.mkdir()
    (sub / "b.json").write_text(json.dumps([record("PYSEC-2024-2", ranges=[[{"introduced": "0"}]]), {"id": "../x"}]), encoding="utf-8")
    (sub / "notes.txt").write_text("ignored", encoding="utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("PYSEC-2024-3.json", json.dumps(record("PYSEC-2024-3", package="other", ranges=[[{"introduced": "0"}]])))
    (tmp_path / "all.zip").write_bytes(buffer.getvalue())
    with AdvisoryStore(tmp_path / "cache") as store:
        assert store.import_osv(tmp_path / "a.json").stored == 1
        result = store.import_osv(sub)
        assert result.stored == 1 and result.skipped == 1 and result.problems
        assert store.import_osv(tmp_path / "all.zip").stored == 1
        assert sorted(a.id for a in store.for_package("demo")) == ["PYSEC-2024-1", "PYSEC-2024-2"]
        assert store.fetched("other")[0] == "import:all.zip"
        assert store.fetched("never-imported") is None


def test_import_checks_the_expected_hash(tmp_path):
    path = tmp_path / "a.json"
    path.write_text(json.dumps(record()), encoding="utf-8")
    good = hashlib.sha256(path.read_bytes()).hexdigest()
    with AdvisoryStore(tmp_path / "cache") as store:
        assert store.import_osv(path, good).stored == 1
        with pytest.raises(AdvisoryError, match="SHA-256"):
            store.import_osv(path, "0" * 64)


def test_zip_bombs_and_oversized_members_are_refused(tmp_path):
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("big.json", b" " * (MAX_RECORD_BYTES - 10))
    path = tmp_path / "bomb.zip"
    path.write_bytes(bomb.getvalue())
    with pytest.raises(AdvisoryError, match="compression ratio"):
        list(read_osv_documents(path))
    huge = io.BytesIO()
    with zipfile.ZipFile(huge, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("huge.json", b"0" * (MAX_RECORD_BYTES + 1))
    (tmp_path / "huge.zip").write_bytes(huge.getvalue())
    with pytest.raises(AdvisoryError, match="larger than"):
        list(read_osv_documents(tmp_path / "huge.zip"))


def test_import_files_are_size_checked_before_reading(tmp_path, monkeypatch):
    # Regression: a single import file was read whole before any size check; a directory had no count or total limit.
    from samanta.analyzers import advisories

    path = tmp_path / "big.json"
    path.write_bytes(b"[" + b" " * 5000 + b"]")
    monkeypatch.setattr(advisories, "MAX_ARCHIVE_BYTES", 1000)
    read = []
    monkeypatch.setattr(type(path), "read_bytes", lambda self: read.append(self) or b"")
    with pytest.raises(AdvisoryError, match="larger than 1000 bytes"):
        list(read_osv_documents(path))
    assert read == []
    directory = tmp_path / "osv"
    directory.mkdir()
    for n in range(3):
        (directory / f"r{n}.json").write_text(json.dumps(record(f"PYSEC-2024-{n}")), encoding="utf-8")
    monkeypatch.setattr(advisories, "MAX_IMPORT_MEMBERS", 2)
    with pytest.raises(AdvisoryError, match="more than 2 JSON files"):
        list(read_osv_documents(directory))
    monkeypatch.setattr(advisories, "MAX_IMPORT_MEMBERS", 10)
    monkeypatch.setattr(advisories, "MAX_IMPORT_BYTES", 150)
    with pytest.raises(AdvisoryError, match="more than 150 bytes"):
        list(read_osv_documents(directory))


def test_zip_member_names_never_become_paths(tmp_path):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../../escape.json", json.dumps(record("PYSEC-2024-7", ranges=[[{"introduced": "0"}]])))
    (tmp_path / "x.zip").write_bytes(buffer.getvalue())
    with AdvisoryStore(tmp_path / "cache") as store:
        assert store.import_osv(tmp_path / "x.zip").stored == 1
    assert not (tmp_path.parent / "escape.json").exists()


def test_missing_import_path_is_an_error(tmp_path):
    with pytest.raises(AdvisoryError, match="no such file"):
        list(read_osv_documents(tmp_path / "missing.json"))


def test_symlinked_files_in_an_import_directory_are_skipped(tmp_path):
    outside = tmp_path / "secret.json"
    outside.write_text(json.dumps(record("PYSEC-2024-8", ranges=[[{"introduced": "0"}]])), encoding="utf-8")
    directory = tmp_path / "osv"
    directory.mkdir()
    try:
        (directory / "link.json").symlink_to(outside)
    except OSError:
        pytest.skip("symbolic links are not available")
    assert list(read_osv_documents(directory)) == []


def test_store_survives_a_corrupt_stored_record(tmp_path):
    with AdvisoryStore(tmp_path / "cache") as store:
        store.import_osv(_write(tmp_path / "a.json", record("PYSEC-2024-1", ranges=[[{"introduced": "0"}]])))
        store._db.execute("UPDATE advisories SET data = ?", ("{not json",))
        assert store.for_package("demo") == []
        assert store.problems and "unreadable" in store.problems[0]


def _write(path: Path, data) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_bounded_reads_do_not_allocate_their_limit(tmp_path):
    # Regression: handle.read(limit + 1) pre-allocates the limit (1 GB per advisory import, 200 MB per release
    # download), whatever the real size; importing 2,000 records peaked at 954 MiB instead of 5 MiB.
    import io
    import tracemalloc

    from samanta.analyzers.releases import read_limited

    path = tmp_path / "osv.json"
    path.write_text(json.dumps([record("PYSEC-2024-1")]), encoding="utf-8")
    tracemalloc.start()
    try:
        list(read_osv_documents(path))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 50_000_000, peak
    data = b"x" * 3_000_000
    assert read_limited(io.BytesIO(data), 10_000_000) == data
    assert read_limited(io.BytesIO(data), 2_000_000) == data[:2_000_001]  # one byte over: the caller sees "too large"
    assert read_limited(io.BytesIO(b""), 5) == b""
