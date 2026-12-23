"""SECURITY, CHANGE-MAP, ECOSYSTEM, PREDICT, RISK, ADVISOR, AUTO-FIX and the upgrade pipeline on a synthetic release series.

See ``tests/upgrade_fixture.py`` for the ``toolkit`` 1.0 / 1.1 / 2.0 / 3.0
series, the project and the advisory. Everything is offline: a guard fails
any test that opens a network connection.
"""

from __future__ import annotations

import json
import socket

import pytest

import upgrade_fixture as uf
from samanta.analyzers.breaking import analyze_break
from samanta.evidence import CONFIRMED, ESTIMATE, POSSIBLE, UNKNOWN


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network access in an offline test")

    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture
def env(tmp_path, make_dist):
    return uf.build(tmp_path, make_dist)


def codes(findings):
    return {(f.code, f.subject): f for f in findings}


# ---------------------------------------------------------------------------
# SECURITY
# ---------------------------------------------------------------------------

def test_security_finds_the_installed_vulnerability_with_exposure_and_remediation(env):
    from samanta.upgrade.security import analyze_security

    report = analyze_security(env["project"], store=uf.store(env), offline=True)
    vuln = codes(report.findings)[("vulnerable-dependency", "PYSEC-2099-1")]
    assert vuln.certainty == CONFIRMED and vuln.severity == "high"  # CVSS 7.5
    assert vuln.data["aliases"] == ["CVE-2099-0001", "GHSA-xxxx-yyyy-zzzz"]  # the GHSA copy is merged, not duplicated
    assert vuln.data["exposure"] == "api-referenced" and vuln.data["reachability"] == "referenced"
    assert [str(loc) for loc in vuln.locations] == ["app.py:4"]
    assert vuln.data["fixed_versions"] == ["2.0"]
    assert vuln.data["remediation"]["to"] == ">=2.0"
    assert vuln.data["remediation"]["blocked_by"] == ["<project> requires toolkit<2,>=1.0"]
    assert sum(1 for f in report.findings if f.code == "vulnerable-dependency") == 1


def test_security_reports_missing_data_as_unknown_never_as_safe(env):
    from samanta.upgrade.security import analyze_security

    report = analyze_security(env["project"], store=uf.store(env), offline=True)
    unavailable = codes(report.findings)[("advisory-data-unavailable", "advisory data")]
    assert unavailable.certainty == UNKNOWN and "helperlib" in unavailable.message
    empty = analyze_security(env["project"], cache_dir=env["cache"] / "empty", offline=True)
    assert [f.code for f in empty.findings] == ["advisory-data-unavailable"]
    assert not empty.fails("version-affected")


def test_security_checks_a_candidate_version_as_a_separate_finding(env):
    from samanta.upgrade.security import analyze_security

    store = uf.store(env)
    fixed = analyze_security(env["project"], packages=["toolkit"], versions={"toolkit": "2.0"}, store=store, offline=True)
    assert not [f for f in fixed.findings if f.code == "vulnerable-dependency"]
    old = analyze_security(env["project"], packages=["toolkit"], versions={"toolkit": "1.0"}, store=store, offline=True)
    (finding,) = [f for f in old.findings if f.code == "vulnerable-dependency"]
    assert finding.subject == "PYSEC-2099-1@1.0" and finding.data["candidate"] is True
    installed = analyze_security(env["project"], packages=["toolkit"], store=store, offline=True)
    assert finding.id not in {f.id for f in installed.findings}


def test_security_fail_levels(env):
    from samanta.upgrade.security import analyze_security

    report = analyze_security(env["project"], store=uf.store(env), offline=True)
    assert report.fails("version-affected") and report.fails("api-referenced")
    assert not report.fails("runtime-observed") and not report.fails("never")


def test_security_document_validates_against_its_schema(env):
    from samanta.schemas import schema, validate
    from samanta.upgrade.security import analyze_security

    doc = analyze_security(env["project"], store=uf.store(env), offline=True).to_dict()
    assert validate(doc, schema("security")) == []


# ---------------------------------------------------------------------------
# CHANGE-MAP
# ---------------------------------------------------------------------------

def test_change_map_finds_each_change_and_the_release_that_made_it(env):
    from samanta.upgrade.change_map import analyze_changes

    cmap = analyze_changes(env["project"], "toolkit", from_version="1.0", to_version="2.0", history=uf.history(env))
    changes = {c.api: c for c in cmap.changes}
    assert changes["toolkit.old_name"].kind == "removed" and changes["toolkit.old_name"].breaking
    assert changes["toolkit.old_name"].introduced_in == "2.0"
    assert changes["toolkit.fetch"].introduced_in == "2.0" and changes["toolkit.fetch"].locations == ["app.py:4"]
    assert "toolkit.stable" not in changes
    assert cmap.files() == {"app.py": ["toolkit.fetch", "toolkit.old_name"]}
    metadata = {(m.kind, m.name): m for m in cmap.metadata}
    assert metadata[("requires-python", "python")].new == ">=3.8"
    assert metadata[("requirement-added", "helperlib")].new == ">=2"
    assert {f.code for f in cmap.findings} == {"requires-python-changed", "requirement-added"}


def test_change_map_all_and_api_filters(env):
    from samanta.upgrade.change_map import analyze_changes

    every = analyze_changes(env["project"], "toolkit", from_version="1.0", to_version="2.0", history=uf.history(env), all_apis=True)
    assert "toolkit.new_name" in {c.api for c in every.changes}  # added, not used
    one = analyze_changes(env["project"], "toolkit", from_version="1.0", to_version="2.0", history=uf.history(env), apis=["toolkit.fetch"])
    assert [c.api for c in one.changes] == ["toolkit.fetch"]


def test_change_map_flags_a_requires_python_that_excludes_this_interpreter(env):
    from samanta.upgrade.change_map import analyze_changes

    cmap = analyze_changes(env["project"], "toolkit", from_version="2.0", to_version="3.0", history=uf.history(env))
    finding = codes(cmap.findings)[("requires-python-changed", "Requires-Python")]
    assert finding.severity == "high" and ">=3.99" in finding.message


def test_change_map_document_validates(env):
    from samanta.schemas import schema, validate
    from samanta.upgrade.change_map import analyze_changes

    doc = analyze_changes(env["project"], "toolkit", from_version="1.0", to_version="2.0", history=uf.history(env)).to_dict()
    assert validate(doc, schema("change-map")) == []


# ---------------------------------------------------------------------------
# ECOSYSTEM
# ---------------------------------------------------------------------------

def test_ecosystem_target_constraints(env):
    from samanta.upgrade.ecosystem import analyze_ecosystem

    report = analyze_ecosystem(env["project"], history=uf.history(env), targets=["toolkit==2.0", ("toolkit", "3.0")], activity=False)
    found = codes(report.findings)
    assert found[("declared-constraint-excludes", "toolkit==2.0")].certainty == CONFIRMED
    assert found[("requirement-unsatisfied", "toolkit==2.0->helperlib")].certainty == POSSIBLE
    assert found[("python-incompatible", "toolkit==3.0")].severity == "high"
    assert {t["version"]: t["requires_python"] for t in report.targets} == {"2.0": ">=3.8", "3.0": ">=3.99"}


def test_ecosystem_activity_and_missing_release_data(env):
    from samanta.upgrade.ecosystem import analyze_ecosystem

    report = analyze_ecosystem(env["project"], history=uf.history(env))
    activity = report.activity["toolkit"]
    assert activity.releases == 4 and activity.latest == "3.0" and activity.behind == 2
    assert activity.latest_uploaded is None  # a local directory has no upload dates: unknown, not invented
    assert "helperlib" not in report.activity
    assert any("helperlib" in note and "unknown" in note for note in report.notes)
    assert codes(report.findings)[("version-capped", "<project>->toolkit")].severity == "low"


def test_ecosystem_without_release_data_is_graph_only(env):
    from samanta.upgrade.ecosystem import analyze_ecosystem

    report = analyze_ecosystem(env["project"], activity=False)
    assert report.activity == {} and {r["distribution"] for r in report.concentration} == {"toolkit", "helperlib"}


def test_ecosystem_target_parsing():
    from samanta.upgrade.ecosystem import parse_target

    assert parse_target("Tool_Kit==2.0") == ("tool-kit", "2.0")
    for bad in ("toolkit", "toolkit>=2", "==2", "toolkit==not a version"):
        with pytest.raises(ValueError):
            parse_target(bad)


# ---------------------------------------------------------------------------
# PREDICT
# ---------------------------------------------------------------------------

def test_predictions_are_estimates_with_their_basis(env):
    from samanta.upgrade.predict import predict_upgrade

    history = uf.history(env)
    breaking = analyze_break(env["project"], "toolkit", to_version="2.0", history=history)
    report = predict_upgrade("toolkit", breaking=breaking, history=history, window=3, apis=["toolkit.fetch", "toolkit.old_name", "toolkit.stable"])
    assert report.findings and all(f.certainty == ESTIMATE for f in report.findings)
    found = {f.code: f for f in report.findings}
    assert found["estimate-migration-effort"].data["value"]["bucket"] == "small" and found["estimate-migration-effort"].data["value"]["sites"] == 2
    assert "1.1" in found["estimate-api-churn"].message and "2.0" in found["estimate-api-churn"].message
    for finding in report.findings:
        assert finding.data.get("basis") and finding.data.get("rule")


def test_predict_without_break_says_what_it_could_not_estimate():
    from samanta.upgrade.predict import predict_upgrade

    report = predict_upgrade("toolkit", from_version="1.0", to_version="1.0.1")
    assert any("no BREAK result" in note for note in report.notes)
    assert all(f.certainty == ESTIMATE for f in report.findings)


# ---------------------------------------------------------------------------
# RISK
# ---------------------------------------------------------------------------

def _finding(engine, code, certainty, severity, dist="toolkit", subject="x", **data):
    from samanta.evidence import Evidence, Finding

    return Finding(engine, code, certainty, severity, dist, subject, f"{code} {subject}", [Evidence("heuristic", "test", "t")], data=data)


def test_risk_is_deterministic_and_explained():
    from samanta.upgrade.risk import assess_risk

    findings = [_finding("break", "api-removed", CONFIRMED, "high", subject="a"), _finding("break", "default-changed", POSSIBLE, "medium", subject="b")]
    one = assess_risk(findings, assessed={"toolkit": {"api"}}).to_dict()
    two = assess_risk(list(reversed(findings)), assessed={"toolkit": {"api"}}).to_dict()
    assert json.dumps(one, sort_keys=True) == json.dumps(two, sort_keys=True)
    dep = one["dependencies"][0]
    assert dep["score"] == 33 and dep["band"] == "MEDIUM" and dep["confirmed_score"] == 25
    assert {f["rule"] for f in dep["factors"]} == {"break:api-removed", "break:default-changed"}
    assert "api-removed +25" in dep["explanation"]


def test_risk_without_evidence_has_no_score():
    from samanta.upgrade.risk import assess_risk

    report = assess_risk([_finding("ecosystem", "version-capped", CONFIRMED, "low")], assessed={"toolkit": {"constraints"}})
    dep = report.dependencies["toolkit"]
    assert dep.band == "UNASSESSED" and dep.score is None and dep.certainty == UNKNOWN
    assert report.project()["band"] == "UNASSESSED"
    assert report.findings == []  # no empty finding per unassessed dependency; it stays in report.dependencies
    undecided = assess_risk([_finding("break", "api-unverifiable", UNKNOWN, "medium")], assessed={"toolkit": {"constraints"}})
    assert [f.data["band"] for f in undecided.findings] == ["UNASSESSED"]  # unknowns are worth a look


def test_unknowns_and_estimates_add_no_points():
    from samanta.upgrade.risk import assess_risk

    report = assess_risk([_finding("break", "api-unverifiable", UNKNOWN, "medium"), _finding("predict", "estimate-version-jump", ESTIMATE, "medium")],
                         assessed={"toolkit": {"api"}})
    dep = report.dependencies["toolkit"]
    assert dep.score == 0 and dep.band == "LOW" and len(dep.unknown_findings) == 1 and len(dep.predictions) == 1


def test_policies_change_bands_not_evidence():
    from samanta.upgrade.risk import assess_risk

    findings = [_finding("break", "default-changed", POSSIBLE, "medium", subject=str(i)) for i in range(2)]  # 16 points
    default = assess_risk(findings, assessed={"toolkit": {"api"}}).dependencies["toolkit"]
    strict = assess_risk(findings, assessed={"toolkit": {"api"}}, policy="strict").dependencies["toolkit"]
    assert default.score == strict.score
    assert (default.band, strict.band) == ("LOW", "MEDIUM")
    custom = assess_risk(findings, assessed={"toolkit": {"api"}}, policy={"thresholds": {"medium": 1, "high": 2}}).dependencies["toolkit"]
    assert custom.band == "HIGH" and custom.score == default.score
    heavier = assess_risk(findings, assessed={"toolkit": {"api"}}, overrides={"break:default-changed": 30}).dependencies["toolkit"]
    assert heavier.score == 30 and heavier.factors[0].capped  # 2 x 30 points, capped at the rule's cap (raised to the new points)


@pytest.mark.parametrize("bad", [{"thresholds": {"medium": 60, "high": 50}}, {"rules": {"nonsense": 5}}, {"unknown_key": 1},
                                 {"rules": {"break:api-removed": {"points": -5, "cap": 5, "dimension": "api"}}},
                                 {"rules": {"x:y": {"points": 1, "cap": 1, "dimension": "vibes"}}}, {"thresholds": "high"},
                                 # Regression: a rule without "cap" passed validation and crashed assess_risk with KeyError.
                                 {"rules": {"break:api-removed": {"points": 5, "dimension": "api"}}}, [1]])
def test_invalid_policies_are_rejected(bad):
    from samanta.upgrade.risk import PolicyError, assess_risk, load_policy

    with pytest.raises(PolicyError):
        load_policy(bad)
    with pytest.raises(PolicyError):
        assess_risk([], assessed={"toolkit": {"api"}}, policy=bad)


def test_fails_accepts_any_case_and_rejects_unknown_bands():
    from samanta.upgrade.risk import assess_risk

    report = assess_risk([_finding("break", "api-removed", CONFIRMED, "high", subject="a")], assessed={"toolkit": {"api"}})
    assert report.fails("medium") and report.fails("MEDIUM") and not report.fails("high") and not report.fails("never")
    with pytest.raises(ValueError):
        report.fails("severe")


@pytest.mark.parametrize("overrides", [{"break:nonsense": 5}, {"break:api-removed": -1}, {"break:api-removed": True}])
def test_invalid_overrides_and_names_are_rejected(overrides):
    from samanta.upgrade.risk import PolicyError, load_policy

    with pytest.raises(PolicyError):
        load_policy(None, overrides)
    with pytest.raises(PolicyError):
        load_policy("no-such-policy")


def test_upgrade_risk_scores_the_targets_vulnerabilities_not_the_installed_ones():
    from samanta.upgrade.risk import assess_risk

    installed = _finding("security", "vulnerable-dependency", CONFIRMED, "high", subject="PYSEC-1", exposure="imported")
    target = _finding("security", "vulnerable-dependency", CONFIRMED, "high", subject="PYSEC-2@2.0", exposure="imported", candidate=True)
    report = assess_risk([installed, target], assessed={"toolkit": {"security"}}, targets={"toolkit": {"from": "1.0", "to": "2.0"}})
    dep = report.dependencies["toolkit"]
    assert dep.current_vulnerabilities == [installed.id]
    assert [i for f in dep.factors for i in f.finding_ids] == [target.id]
    without_target = assess_risk([installed], assessed={"toolkit": {"security"}}).dependencies["toolkit"]
    assert without_target.score > 0  # no upgrade: the installed vulnerability is the risk


def test_upgrade_risk_lists_but_does_not_score_the_current_environment():
    # Regression: the agent scored "not installed" (+15) for an upgrade, `samanta risk`/`upgrade` did not: the scores disagreed.
    from samanta.upgrade.risk import assess_risk

    missing = _finding("graph", "dependency-missing", CONFIRMED, "medium", subject="<project>->toolkit")
    removed = _finding("break", "api-removed", CONFIRMED, "high", subject="toolkit.old")
    upgrade = assess_risk([missing, removed], assessed={"toolkit": {"api", "constraints"}}, targets={"toolkit": {"from": "1.0", "to": "2.0"}})
    dep = upgrade.dependencies["toolkit"]
    assert dep.current_state == [missing.id]
    assert [f.rule for f in dep.factors] == ["break:api-removed"]
    assert any("current environment" in lim for lim in upgrade.findings[0].limitations)
    as_is = assess_risk([missing], assessed={"toolkit": {"constraints"}}).dependencies["toolkit"]
    assert [f.rule for f in as_is.factors] == ["graph:dependency-missing"] and as_is.current_state == []


def test_risk_history_comparison():
    from samanta.upgrade.risk import assess_risk, compare_risk

    before = assess_risk([_finding("break", "api-removed", CONFIRMED, "high", subject="a")], assessed={"toolkit": {"api"}}).to_dict()
    after = assess_risk([], assessed={"toolkit": {"api"}}).to_dict()
    comparison = compare_risk(before, after)
    assert comparison["comparable"] and comparison["changes"]["toolkit"]["band"] == ["MEDIUM", "LOW"]
    assert len(comparison["changes"]["toolkit"]["resolved_findings"]) == 1


# ---------------------------------------------------------------------------
# ADVISOR
# ---------------------------------------------------------------------------

def test_advisor_rejects_a_release_whose_metadata_excludes_this_python(env):
    from samanta.upgrade.advisor import advise

    report = advise(env["project"], ["toolkit"], history=uf.history(env), store=uf.store(env))
    advice = report.advice["toolkit"]
    assert advice.recommended.version == "2.0"
    assert advice.recommended.level == "resolvable"  # BREAK finds breaking changes: not api-compatible
    assert {c.version: c.rejected for c in advice.rejected}["3.0"][0].startswith("requires Python >=3.99")
    assert any("allow 2.0" in action for action in advice.migration_actions)
    assert any("helperlib>=2" in action for action in advice.migration_actions)
    assert advice.installed_vulnerabilities == ["PYSEC-2099-1"]
    assert any("'tested' is never claimed" in item for item in advice.unresolved)
    finding = next(f for f in report.findings if f.code == "upgrade-recommended")
    assert finding.limitations  # the unresolved questions travel with the recommendation


def test_advisor_never_claims_tested_and_documents_validate(env):
    from samanta.schemas import schema, validate
    from samanta.upgrade.advisor import advise

    doc = advise(env["project"], ["toolkit"], history=uf.history(env), python_version="3.12").to_dict()
    assert "tested" not in json.dumps([a["recommended"] for a in doc["advice"]])
    assert validate(doc, schema("advice")) == []
    assert "no advisory data: security of the candidate was not checked" in doc["advice"][0]["unresolved"]


def test_advisor_least_change_policy(env):
    from samanta.upgrade.advisor import advise

    report = advise(env["project"], ["toolkit"], history=uf.history(env), policy="least-change", python_version="3.99")
    assert report.advice["toolkit"].recommended.version == "2.0"
    with pytest.raises(ValueError):
        advise(env["project"], ["toolkit"], history=uf.history(env), policy="yolo")
    with pytest.raises(ValueError):
        advise(env["project"], ["toolkit"])


def test_advisor_on_the_newest_release_recommends_nothing(env, make_dist):
    import shutil

    from samanta.upgrade.advisor import advise

    site = make_dist("toolkit", "3.0", {"toolkit/__init__.py": "def stable(x):\n    return x\n"})
    shutil.rmtree(site / "toolkit-1.1.dist-info")  # this test's own fake installation: now only 3.0 is installed
    from samanta.storage.metadata import clear_caches

    clear_caches()
    report = advise(env["project"], ["toolkit"], history=uf.history(env))
    assert report.advice["toolkit"].recommended is None
    assert "newest" in report.advice["toolkit"].reasons[0]


# ---------------------------------------------------------------------------
# AUTO-FIX
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("spec", "target", "expected"), [
    ("<2", "2.5", "<3"), ("<1.5", "1.6", "<1.7"), ("==1.0", "2.0", "==2.0"), ("~=1.4", "2.1", "~=2.1"), (">=1.0,<2", "2.0", ">=1.0,<3"),
    ("==1.*", "2.3", "==2.*"), (">=1", "5", ">=1"), ("!=2.0", "2.0", None), (">=3", "2.0", None), ("<2.0.0.5", "2.1", None),
])
def test_allow_version_rules(spec, target, expected):
    from samanta.upgrade.fix import allow_version

    assert allow_version(spec, target)[0] == expected


@pytest.mark.parametrize(("spec", "minimum", "expected"), [
    (">=2.0", "2.31.0", ">=2.31.0"), ("~=2.28", "2.31.0", ">=2.31.0,<3"), (">=2.32", "2.31.0", ">=2.32"), ("<3", "2.31.0", "<3,>=2.31.0"),
    ("==2.0", "2.31.0", "==2.31.0"), (">=1,<2", "2.0", None),
])
def test_raise_floor_rules(spec, minimum, expected):
    from samanta.upgrade.fix import raise_floor

    assert raise_floor(spec, minimum)[0] == expected


def _plan(env, validate=False):
    from samanta.upgrade.fix import plan_fixes, validate_plan

    history = uf.history(env)
    breaking = analyze_break(env["project"], "toolkit", to_version="2.0", history=history, remap=True)
    plan = plan_fixes(env["project"], break_reports=[breaking], history=history, upgrades={"toolkit": "2.0"})
    return validate_plan(plan, break_reports=[breaking], history=history) if validate else plan


def test_fix_plan_proposes_a_rename_and_a_constraint_change_and_lists_manual_items(env):
    plan = _plan(env)
    kinds = {f.kind: f for f in plan.fixes}
    assert kinds["rename"].title == "toolkit.old_name -> toolkit.new_name"
    assert kinds["constraint"].title.endswith("toolkit>=1.0,<2 -> toolkit>=1.0,<3")
    assert [m.subject for m in plan.manual] == ["toolkit.fetch"]  # a changed default is a decision, not a rewrite
    diff = plan.diff()
    assert "-value = toolkit.old_name(1)" in diff and "+value = toolkit.new_name(1)" in diff
    assert '+    "toolkit>=1.0,<3",  # pinned below 2 for now' in diff  # the comment and quoting are kept


@pytest.mark.parametrize(("source", "expected"), [
    ("from toolkit import old_name\n\nvalue = old_name(1)\n", "from toolkit import new_name as old_name\n\nvalue = old_name(1)\n"),
    ("from toolkit import old_name as legacy, stable\n\nvalue = legacy(1)\nstable(2)\n",
     "from toolkit import new_name as legacy, stable\n\nvalue = legacy(1)\nstable(2)\n"),
    # Regression: fetch's own (pre-existing) finding on the import line made validation fail the rename.
    ("from toolkit import old_name, fetch\n\nvalue = old_name(1)\nhandler = fetch\n",
     "from toolkit import new_name as old_name, fetch\n\nvalue = old_name(1)\nhandler = fetch\n"),
])
def test_rename_through_a_from_import_rewrites_the_import_and_keeps_call_sites(env, source, expected):
    # Regression: the bare call line was "not found as an attribute or import", so the whole rename became manual.
    (env["project"] / "app.py").write_text(source, encoding="utf-8")
    plan = _plan(env, validate=True)
    rename = next(f for f in plan.fixes if f.kind == "rename")
    assert rename.status == "proposed" and rename.validated is True, (rename.status, rename.validation, [m.reason for m in plan.manual])
    from samanta.upgrade.fix import apply_plan

    apply_plan(plan, approved=True, fix_ids=[rename.id])
    assert (env["project"] / "app.py").read_text(encoding="utf-8") == expected


def test_planning_changes_no_project_file(env):
    before = {p: p.read_bytes() for p in env["project"].rglob("*") if p.is_file()}
    _plan(env, validate=True)
    after = {p: p.read_bytes() for p in env["project"].rglob("*") if p.is_file()}
    assert before == after


def test_validation_runs_on_a_copy_and_confirms_each_fix(env):
    plan = _plan(env, validate=True)
    assert all(f.validated is True for f in plan.fixes), [f.validation for f in plan.fixes]


def test_apply_needs_approval_backs_up_and_restores_byte_identical(env):
    from samanta.upgrade.fix import FixError, apply_plan, restore_backup, save_plan

    app = env["project"] / "app.py"
    app.write_bytes(app.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))  # CRLF must survive
    original = {p.name: p.read_bytes() for p in (app, env["project"] / "pyproject.toml")}
    plan = _plan(env)
    save_plan(plan)
    with pytest.raises(FixError, match="approval"):
        apply_plan(plan)
    assert app.read_bytes() == original["app.py"]
    result = apply_plan(plan, approved=True)
    assert result["files"] == ["app.py", "pyproject.toml"]
    assert app.read_bytes() == original["app.py"].replace(b"old_name", b"new_name")
    assert plan.applied and plan.to_dict()["applied"] is True
    with pytest.raises(FixError, match="already applied"):  # never applied twice; checked before anything else
        apply_plan(plan, approved=True)
    with pytest.raises(FixError, match="approval"):
        restore_backup(env["project"], plan.id)
    restore_backup(env["project"], plan.id, approved=True)
    assert {p.name: p.read_bytes() for p in (app, env["project"] / "pyproject.toml")} == original
    assert not plan.applied


def test_apply_refuses_files_changed_since_planning(env):
    from samanta.upgrade.fix import FixError, apply_plan

    plan = _plan(env)
    (env["project"] / "app.py").write_text("# edited by the user\n", encoding="utf-8")
    with pytest.raises(FixError, match="changed since the plan"):
        apply_plan(plan, approved=True)
    assert (env["project"] / "app.py").read_text(encoding="utf-8") == "# edited by the user\n"


def test_restore_does_not_discard_later_edits(env):
    from samanta.upgrade.fix import FixError, apply_plan, restore_backup, save_plan

    plan = _plan(env)
    save_plan(plan)
    apply_plan(plan, approved=True)
    (env["project"] / "app.py").write_text("# later work\n", encoding="utf-8")
    with pytest.raises(FixError, match="changed after the plan was applied"):
        restore_backup(env["project"], plan.id, approved=True)
    assert (env["project"] / "app.py").read_text(encoding="utf-8") == "# later work\n"
    restore_backup(env["project"], plan.id, approved=True, force=True)
    assert "old_name" in (env["project"] / "app.py").read_text(encoding="utf-8")


def test_apply_and_restore_never_write_through_a_predictable_temporary_name(env):
    # Regression: the temporary file was ".<name>.samanta-tmp", opened with open("w"), which follows a planted symlink
    # (and truncates a planted file). Now mkstemp (O_EXCL, random name) is used and nothing is left behind.
    from samanta.upgrade.fix import apply_plan, restore_backup, save_plan

    planted = {env["project"] / f".{n}.samanta-tmp": b"planted" for n in ("app.py", "pyproject.toml")}
    for path, data in planted.items():
        path.write_bytes(data)
    plan = _plan(env)
    save_plan(plan)
    apply_plan(plan, approved=True)
    restore_backup(env["project"], plan.id, approved=True)
    assert {p: p.read_bytes() for p in planted} == planted
    leftovers = [p.name for p in env["project"].iterdir() if p.name.endswith(".samanta-tmp") and p not in planted]
    assert leftovers == []


def test_apply_only_selected_fixes(env):
    from samanta.upgrade.fix import FixError, apply_plan

    plan = _plan(env)
    rename = next(f for f in plan.fixes if f.kind == "rename")
    apply_plan(plan, approved=True, fix_ids=[rename.id])
    assert "new_name" in (env["project"] / "app.py").read_text(encoding="utf-8")
    assert "<2" in (env["project"] / "pyproject.toml").read_text(encoding="utf-8")
    with pytest.raises(FixError, match="not applicable"):
        apply_plan(_plan(env), approved=True, fix_ids=["000000000000"])


def test_tampered_plans_cannot_write_outside_the_project(env):
    from samanta.upgrade.fix import Edit, Fix, FixError, apply_plan

    plan = _plan(env)
    for rel in ("../outside.txt", str((env["project"].parent / "abs.txt").resolve())):
        plan.fixes = [Fix("rename", "evil", "x", [Edit(rel, 0, 0, "", "pwned", 1)])]
        plan.hashes = {rel: "0" * 64}
        with pytest.raises(FixError, match="inside the project"):
            apply_plan(plan, approved=True)
    assert not (env["project"].parent / "outside.txt").exists()


def test_symlinked_targets_are_refused(env, tmp_path):
    from samanta.upgrade.fix import FixError, _safe_target

    outside = tmp_path / "elsewhere.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    link = env["project"] / "linked.py"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symbolic links are not available")
    with pytest.raises(FixError, match="symbolic link"):
        _safe_target(env["project"].resolve(), "linked.py")


def test_plans_round_trip_and_ids_are_validated(env):
    from samanta.upgrade.fix import FixError, load_plan, save_plan

    plan = _plan(env)
    directory = save_plan(plan)
    assert (directory / "changes.patch").read_bytes() == plan.diff().encode("utf-8")  # the file's own line endings, unchanged
    loaded = load_plan(env["project"], plan.id)
    assert loaded.id == plan.id and loaded.diff() == plan.diff()
    for bad in ("../../x", "ABC", "0" * 12):
        with pytest.raises(FixError):
            load_plan(env["project"], bad)


def test_security_fix_lifts_the_cap_and_raises_the_floor(env):
    from samanta.upgrade.fix import plan_fixes
    from samanta.upgrade.security import analyze_security

    security = analyze_security(env["project"], store=uf.store(env), offline=True)
    plan = plan_fixes(env["project"], security=security, history=uf.history(env))
    (fix,) = plan.fixes
    assert fix.kind == "constraint" and fix.title.endswith("toolkit>=1.0,<2 -> toolkit>=2.0,<3")
    assert "PYSEC-2099-1" in json.dumps(fix.to_dict()) or fix.finding_ids


# ---------------------------------------------------------------------------
# The upgrade pipeline
# ---------------------------------------------------------------------------

def test_upgrade_pipeline_end_to_end(env):
    from samanta.schemas import schema, validate
    from samanta.upgrade.plan import plan_upgrade

    plan = plan_upgrade(env["project"], "toolkit", history=uf.history(env), store=uf.store(env), offline=True, changes=True)
    assert plan.target == "2.0"  # chosen by ADVISOR: 3.0 needs Python >=3.99
    assert plan.level == "resolvable"
    assert plan.risk["band"] == "MEDIUM" and plan.risk["score"] == 48
    assert len(plan.risk["current_vulnerabilities"]) == 1
    assert plan.stages["security"]["fixed_by_upgrade"] == ["PYSEC-2099-1"]
    assert {f["kind"] for f in plan.fix_plan["fixes"]} == {"rename", "constraint"}
    ids = [f.id for f in plan.findings]
    assert len(ids) == len(set(ids))
    assert validate(plan.to_dict(), schema("upgrade")) == []


def test_upgrade_pipeline_errors(env):
    from samanta.upgrade.plan import UpgradeError, plan_upgrade

    with pytest.raises(UpgradeError, match="release data"):
        plan_upgrade(env["project"], "toolkit")
    with pytest.raises(UpgradeError, match="not installed"):
        plan_upgrade(env["project"], "not-a-dependency", history=uf.history(env))
    with pytest.raises(UpgradeError):
        plan_upgrade(env["project"], "toolkit", to_version="9.9", history=uf.history(env))


def test_pin_parsing_is_linear_on_hostile_tape_text():
    # Regression: r"([A-Za-z0-9._-]+)==..." backtracked quadratically (40,000 name characters took ~11 s).
    import time

    from samanta.upgrade.regression import pins

    assert pins("fakelib==1.0.0 -> fakelib==2.0.0, x.y-z==3") == [("fakelib", "1.0.0"), ("fakelib", "2.0.0"), ("x.y-z", "3")]
    assert pins(None) == [] and pins("no pins here") == []
    start = time.perf_counter()
    assert pins("a" * 200_000) == []
    assert time.perf_counter() - start < 1.0


def test_upgrade_from_another_baseline_scores_the_targets_vulnerability(env):
    # Regression: with --from 1.0 --to 1.1 and 1.1 installed (and vulnerable), the target's vulnerability was filed
    # under current_vulnerabilities (because 1.1 is installed) and not scored; and --from was not used for the baseline.
    from samanta.upgrade.plan import plan_upgrade

    plan = plan_upgrade(env["project"], "toolkit", from_version="1.0", to_version="1.1", history=uf.history(env), store=uf.store(env),
                        offline=True, plan_fixes_too=False)
    assert plan.installed == "1.0"
    assert any(f["rule"].startswith("security:") for f in plan.risk["factors"]), plan.risk
    assert plan.stages["security"]["target_vulnerabilities"] == ["PYSEC-2099-1"]
    assert plan.stages["security"]["installed_vulnerabilities"] == ["PYSEC-2099-1"]  # 1.0 is affected too
    assert plan.level is None  # the target is affected by a known vulnerability
