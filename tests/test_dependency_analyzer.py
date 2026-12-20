import importlib.metadata

from samanta.analyzers.dependency import analyze_project, import_names_for

PACKAGING_VERSION = importlib.metadata.version("packaging")
PYTEST_VERSION = importlib.metadata.version("pytest")


def write(path, text):
    path.write_text(text, encoding="utf-8")


def test_pyproject_dependencies_are_detected(tmp_path):
    write(
        tmp_path / "pyproject.toml",
        """
[project]
name = "demo"
dependencies = [
    "packaging>=20",
    "pytest<1",
    "definitely-not-installed-samanta-xyz>=1",
    "packaging; sys_platform == 'nonexistent-os'",
    "not a valid requirement !!",
]

[project.optional-dependencies]
dev = ["pytest"]

[dependency-groups]
lint = ["packaging"]
test = [{include-group = "lint"}, "pytest"]
""",
    )
    report = analyze_project(tmp_path)
    assert report.project_name == "demo"
    assert report.sources == ["pyproject.toml"]
    runtime = [d for d in report.dependencies if d.group == "runtime"]
    by_req = {d.requirement: d for d in runtime}

    ok = by_req["packaging>=20"]
    assert ok.installed_version == PACKAGING_VERSION and ok.satisfied is True and ok.status == "ok"
    assert ok.import_names == ["packaging"]

    mismatch = by_req["pytest<1"]
    assert mismatch.installed_version == PYTEST_VERSION and mismatch.status == "version-mismatch"
    assert "pytest" in mismatch.import_names

    missing = by_req["definitely-not-installed-samanta-xyz>=1"]
    assert missing.installed_version is None and missing.status == "not-installed"

    excluded = by_req["packaging; sys_platform == 'nonexistent-os'"]
    assert excluded.status == "marker-excluded"

    assert [u.text for u in report.unparsed] == ["not a valid requirement !!"]

    groups = {(d.group, d.name) for d in report.dependencies if d.group != "runtime"}
    assert groups == {("extra:dev", "pytest"), ("group:lint", "packaging"), ("group:test", "packaging"), ("group:test", "pytest")}

    # Only installed, applicable runtime dependencies become recording targets.
    assert report.runtime_import_names()[0] == "packaging"
    assert "packaging" in report.runtime_import_names() and len(set(report.runtime_import_names())) == len(report.runtime_import_names())


def test_requirements_files_are_read(tmp_path):
    write(
        tmp_path / "requirements.txt",
        "# comment\npackaging>=1  # inline comment\n-r other.txt\n--index-url https://example.invalid\n"
        "pytest \\\n  >=1\n\n",
    )
    report = analyze_project(tmp_path)
    assert report.sources == ["requirements.txt"]
    assert [(d.name, d.specifier) for d in report.dependencies] == [("packaging", ">=1"), ("pytest", ">=1")]
    assert all(d.group == "requirements:requirements.txt" for d in report.dependencies)
    assert [u.text for u in report.unparsed] == ["-r other.txt", "--index-url https://example.invalid"]


def test_project_without_metadata(tmp_path):
    report = analyze_project(tmp_path)
    assert report.sources == [] and report.dependencies == []


def test_import_names_for_distribution_with_different_import_name():
    assert import_names_for("packaging") == ["packaging"]
    assert "_pytest" not in import_names_for("pytest")
    assert import_names_for("definitely-not-installed-samanta-xyz") == []


def test_dependency_report_is_json_serializable(tmp_path):
    import json

    write(tmp_path / "pyproject.toml", '[project]\nname = "x"\ndependencies = ["packaging"]\n')
    data = analyze_project(tmp_path).to_dict()
    json.dumps(data)
    assert data["dependencies"][0]["status"] == "ok"
