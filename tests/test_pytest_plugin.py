"""The pytest plugin, exercised with pytest's own ``pytester`` fixture (in-process)."""

import json

import pytest


@pytest.fixture
def plugin_project(pytester, fakelib_path):
    pytester.makefile(".toml", samanta='[samanta]\npackages = ["fakelib"]\n')
    pytester.makepyfile(
        test_sample="""
        import fakelib

        def test_one():
            assert fakelib.add(1, 2) == 3

        def test_two():
            assert fakelib.Greeter.shout("x") == "X"
        """
    )
    return pytester


def test_flag_records_session_with_test_contexts(plugin_project):
    result = plugin_project.runpytest_inprocess("--samanta-record", "--samanta-tape", "session", "-p", "no:cacheprovider")
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines(["*SAMANTA*", "*recorded 2 third-party calls*session.json*"])
    tape = json.loads((plugin_project.path / ".samanta" / "tapes" / "session.json").read_text(encoding="utf-8"))
    assert [(c["target"], c["context"]) for c in tape["calls"]] == [
        ("fakelib.core:add", "test_sample.py::test_one"),
        ("fakelib.core:Greeter.shout", "test_sample.py::test_two"),
    ]
    assert tape["metadata"]["command"][0] == "pytest"


def test_plugin_is_inert_without_flag(plugin_project):
    result = plugin_project.runpytest_inprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=2)
    assert "SAMANTA" not in result.stdout.str()
    assert not (plugin_project.path / ".samanta").exists()


def test_package_option_overrides_config(plugin_project):
    (plugin_project.path / "samanta.toml").write_text("[samanta]\n", encoding="utf-8")
    result = plugin_project.runpytest_inprocess("--samanta-record", "--samanta-package", "fakelib", "--samanta-tape", "p", "-p", "no:cacheprovider")
    result.assert_outcomes(passed=2)
    assert (plugin_project.path / ".samanta" / "tapes" / "p.json").exists()


def test_missing_packages_is_a_usage_error(plugin_project):
    (plugin_project.path / "samanta.toml").write_text("[samanta]\n", encoding="utf-8")
    result = plugin_project.runpytest_inprocess("--samanta-record", "-p", "no:cacheprovider")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*no packages to record*"])


def test_instrumentation_removed_after_session(plugin_project):
    from samanta.core.recorder import active_recorder

    plugin_project.runpytest_inprocess("--samanta-record", "-p", "no:cacheprovider")
    assert active_recorder() is None
    import fakelib

    assert "__samanta_original__" not in getattr(fakelib.add, "__dict__", {})


def test_flag_honours_capture_effects_and_max_calls_settings(plugin_project):
    # Regression (0.2 audit): --samanta-record ignored these two samanta.toml keys.
    (plugin_project.path / "samanta.toml").write_text(
        '[samanta]\npackages = ["fakelib"]\ncapture_effects = false\nmax_calls = 1\n', encoding="utf-8"
    )
    result = plugin_project.runpytest_inprocess("--samanta-record", "--samanta-tape", "cfg", "-p", "no:cacheprovider")
    result.assert_outcomes(passed=2)
    tape = json.loads((plugin_project.path / ".samanta" / "tapes" / "cfg.json").read_text(encoding="utf-8"))
    assert tape["metadata"]["capture_effects"] is False
    assert tape["metadata"]["max_calls"] == 1 and tape["metadata"]["dropped_calls"] == 1
    assert len(tape["calls"]) == 1 and tape["calls"][0]["effects"] is None
