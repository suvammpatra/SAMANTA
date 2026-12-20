import asyncio
import importlib
import inspect
import sys
import threading
import warnings

import pytest

from samanta.core.instrumentation import WRAPPED_MARKER
from samanta.core.recorder import Recorder, RecordingError, active_recorder
from samanta.core.serializer import TAG

from conftest import TESTS_DIR


def only_call(tape, target):
    calls = [c for c in tape.calls if c["target"] == target]
    assert len(calls) == 1, [c["target"] for c in tape.calls]
    return calls[0]


def test_records_function_args_and_return_value(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        assert fakelib.add(2, b=3) == 5
    call = only_call(recorder.tape, "fakelib.core:add")
    assert call["kind"] == "function"
    assert call["args"] == [2]
    assert call["kwargs"] == {"b": 3}
    assert call["outcome"] == {"status": "returned", "value": 5}
    assert call["caller"]["file"] == "test_recorder.py"
    assert call["caller"]["function"] == "test_records_function_args_and_return_value"
    assert call["replay"] == {"replayable": True, "reason": None}
    assert call["warnings"] == []


def test_internal_library_calls_are_not_recorded(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        assert fakelib.uses_add(1, 2) == 30
    assert [c["target"] for c in recorder.tape.calls] == ["fakelib.core:uses_add"]


def test_exceptions_are_recorded_and_reraised(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        with pytest.raises(ValueError, match="boom") as info:
            fakelib.fail("boom")
    call = only_call(recorder.tape, "fakelib.core:fail")
    assert call["outcome"]["status"] == "raised"
    assert call["outcome"]["exception"]["class"] == "builtins.ValueError"
    assert call["outcome"]["exception"]["message"] == "boom"
    # The original traceback is preserved: the raising frame is in fakelib.
    frames = [entry.name for entry in info.traceback]
    assert "fail" in frames


def test_warnings_are_recorded_and_still_emitted(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        with pytest.warns(DeprecationWarning, match="deprecated: 7"):
            assert fakelib.warn_and_return(7) == 7
    call = only_call(recorder.tape, "fakelib.core:warn_and_return")
    assert len(call["warnings"]) == 1
    assert call["warnings"][0]["category"] == "builtins.DeprecationWarning"
    assert call["warnings"][0]["message"] == "deprecated: 7"


def test_warning_filters_turning_warnings_into_errors_still_apply(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with pytest.raises(DeprecationWarning):
                fakelib.warn_and_return(1)
    call = only_call(recorder.tape, "fakelib.core:warn_and_return")
    assert call["outcome"]["status"] == "raised"
    assert call["outcome"]["exception"]["class"] == "builtins.DeprecationWarning"


def test_warning_capture_can_be_disabled(make_recorder):
    with make_recorder(capture_warnings=False) as recorder:
        import fakelib

        with pytest.warns(DeprecationWarning):
            fakelib.warn_and_return(1)
    assert only_call(recorder.tape, "fakelib.core:warn_and_return")["warnings"] is None


def test_methods_constructors_static_and_class_methods(make_recorder):
    with make_recorder() as recorder:
        from fakelib import Greeter

        greeter = Greeter("Ada")
        assert greeter.greet(punctuation="?") == "Hello, Ada?"
        assert Greeter.shout("hi") == "HI"
        assert Greeter.default().name == "world"
        assert greeter._private() == "private"
    tape = recorder.tape
    targets = [c["target"] for c in tape.calls]
    # Greeter.default() constructs internally: that __init__ call is library-internal.
    assert targets == [
        "fakelib.core:Greeter.__init__",
        "fakelib.core:Greeter.greet",
        "fakelib.core:Greeter.shout",
        "fakelib.core:Greeter.default",
    ]
    init, greet, shout, default = tape.calls
    assert init["kind"] == "constructor" and init["args"] == ["Ada"]
    assert init["outcome"]["value"]["state"] == {"name": "Ada"}
    assert init["replay"]["replayable"] is True
    assert greet["kind"] == "method" and greet["receiver"]["state"] == {"name": "Ada"}
    # The receiver is linked to the constructor call that produced it, so the method is replayable.
    assert greet["receiver"]["produced_by"] == init["id"]
    assert greet["replay"] == {"replayable": True, "reason": None}
    assert greet["receiver_after"]["state"] == {"name": "Ada"}
    assert shout["kind"] == "staticmethod" and shout["receiver"] is None and shout["replay"]["replayable"]
    assert default["kind"] == "classmethod"
    assert default["receiver"] == {TAG: "ref", "kind": "class", "name": "fakelib.core:Greeter"}
    assert default["replay"]["replayable"] is True


def test_constructor_for_user_subclass_is_not_replayable(make_recorder):
    with make_recorder() as recorder:
        from fakelib import Greeter

        class Friendly(Greeter):
            pass

        Friendly("x")
    call = only_call(recorder.tape, "fakelib.core:Greeter.__init__")
    assert call["replay"]["replayable"] is False
    assert "subclass" in call["replay"]["reason"]


def test_callbacks_into_user_code_record_nested_calls(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        result = fakelib.apply_callback(lambda v: fakelib.add(v, 1), 41)
    assert result == 42
    outer, inner = recorder.tape.calls
    assert outer["target"] == "fakelib.core:apply_callback"
    assert inner["target"] == "fakelib.core:add"
    assert inner["parent_id"] == outer["id"]
    assert outer["args"][0][TAG] == "ref" and "<lambda>" in outer["args"][0]["name"]
    assert outer["replay"]["replayable"] is False
    assert "not addressable" in outer["replay"]["reason"]


def test_arguments_are_captured_before_the_call_mutates_them(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        items = ["a"]
        assert fakelib.mutate(items) == 2
    assert only_call(recorder.tape, "fakelib.core:mutate")["args"] == [["a"]]


def test_sensitive_parameters_are_redacted_by_name(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        fakelib.login("bob", "hunter2", token="t0k3n")
    call = only_call(recorder.tape, "fakelib.core:login")
    assert call["args"] == ["bob", {TAG: "redacted"}]
    assert call["kwargs"] == {"token": {TAG: "redacted"}}
    assert call["replay"]["replayable"] is False


def test_async_functions_are_recorded(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        assert inspect.iscoroutinefunction(fakelib.async_double) or sys.version_info < (3, 12)
        assert asyncio.run(fakelib.async_double(4)) == 8
    call = only_call(recorder.tape, "fakelib.core:async_double")
    assert call["outcome"] == {"status": "returned", "value": 8}
    assert call["warnings"] is None
    assert call["async"] is True
    assert call["replay"]["replayable"] is True  # since 0.2: replayed on a fresh event loop


def test_generator_functions_are_recorded_as_streams(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        assert list(fakelib.count_up(3)) == [0, 1, 2]
    call = only_call(recorder.tape, "fakelib.core:count_up")
    assert call["outcome"]["value"]["class"] == "builtins.generator"
    assert call["stream"] == {"kind": "generator", "items": [0, 1, 2], "count": 3, "end": {"status": "returned", "value": None}}
    assert call["replay"]["replayable"] is True  # since 0.2: replayed by consuming the same number of items


def test_enum_and_namedtuple_values(make_recorder):
    with make_recorder() as recorder:
        from fakelib import Color, Point, add

        add(Point(1, 2), Point(3, 4))
        add([Color.RED], [Color.BLUE])
    first, second = recorder.tape.calls
    assert first["args"][0] == {TAG: "tuple", "items": [1, 2], "fields": ["x", "y"], "class": "fakelib.shapes.Point"}
    assert first["replay"]["replayable"] is False
    assert second["args"] == [[{TAG: "enum", "class": "fakelib.shapes.Color", "name": "RED", "value": "red"}], [{TAG: "enum", "class": "fakelib.shapes.Color", "name": "BLUE", "value": "blue"}]]
    assert second["replay"]["replayable"] is True


def test_modules_imported_before_recording_are_instrumented(make_recorder):
    import fakelib

    with make_recorder() as recorder:
        fakelib.add(1, 1)
    assert len(recorder.tape.calls) == 1


def test_names_bound_before_recording_are_not_observed(make_recorder):
    """Documented limitation: a reference taken before instrumentation bypasses it."""
    from fakelib import add as early_add

    with make_recorder() as recorder:
        early_add(1, 1)
    assert recorder.tape.calls == []


def test_uninstall_restores_original_objects(make_recorder):
    import fakelib
    import fakelib.core

    original_add = fakelib.core.add
    original_greet = fakelib.Greeter.__dict__["greet"]
    original_shout = fakelib.Greeter.__dict__["shout"]
    with make_recorder():
        assert fakelib.core.add is not original_add
        assert WRAPPED_MARKER in fakelib.add.__dict__
        assert fakelib.add is fakelib.core.add  # re-exports share one wrapper
    assert fakelib.core.add is original_add
    assert fakelib.add is original_add
    assert fakelib.Greeter.__dict__["greet"] is original_greet
    assert fakelib.Greeter.__dict__["shout"] is original_shout


def test_wrappers_that_escaped_become_transparent_after_stop(make_recorder):
    with make_recorder() as recorder:
        from fakelib import add as during

    assert during(2, 2) == 4
    assert recorder.tape.calls == []


def test_calls_from_outside_project_roots_are_not_recorded(make_recorder, tmp_path):
    with make_recorder(project_roots=[tmp_path]) as recorder:
        import fakelib

        fakelib.add(1, 2)
    assert recorder.tape.calls == []


def test_calls_from_other_threads_are_recorded(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        worker = threading.Thread(target=lambda: fakelib.add(1, 2), name="worker-1")
        worker.start()
        worker.join()
    call = only_call(recorder.tape, "fakelib.core:add")
    assert call["thread"] == "worker-1"


def test_only_one_recorder_at_a_time(make_recorder):
    first = make_recorder().start()
    with pytest.raises(RecordingError, match="already active"):
        make_recorder().start()
    assert active_recorder() is first
    first.stop()
    assert active_recorder() is None


def test_recorder_cannot_be_reused(make_recorder):
    recorder = make_recorder()
    with recorder:
        pass
    with pytest.raises(RecordingError, match="already produced"):
        recorder.start()


@pytest.mark.parametrize(
    "packages, message",
    [
        ([], "no packages"),
        (["json"], "standard library"),
        (["samanta"], "cannot record itself"),
        (["PyYAML-x"], "not an importable module name"),
    ],
)
def test_invalid_package_names_are_rejected(packages, message):
    with pytest.raises(RecordingError, match=message):
        Recorder(packages)


def test_tape_metadata(make_recorder):
    with make_recorder(command=["python", "x.py"]) as recorder:
        import fakelib

        fakelib.add(1, 2)
    meta = recorder.tape.metadata
    assert meta["command"] == ["python", "x.py"]
    assert meta["packages"]["fakelib"]["distributions"] == [{"distribution": "fakelib", "version": "1.0.0"}]
    assert meta["environment"]["python_version"]
    assert "fakelib.core" in recorder.tape.instrumentation["modules"]
    assert recorder.tape.errors == []


def test_context_label_is_attached(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        recorder.context = "my-test"
        fakelib.add(1, 2)
    assert recorder.tape.calls[0]["context"] == "my-test"


def test_fresh_import_after_start_is_instrumented_by_import_hook(make_recorder):
    assert "fakelib" not in sys.modules
    with make_recorder() as recorder:
        fakelib = importlib.import_module("fakelib")
        fakelib.add(1, 2)
    assert len(recorder.tape.calls) == 1


def test_warning_stacklevel_points_at_caller(make_recorder):
    """The wrapper frame must not shift warnings.warn(stacklevel=2) attribution."""
    with make_recorder() as recorder:
        import fakelib

        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            fakelib.warn_and_return(1); line = sys._getframe().f_lineno  # noqa: E702
    assert seen[0].filename == __file__ and seen[0].lineno == line
    recorded = only_call(recorder.tape, "fakelib.core:warn_and_return")["warnings"][0]
    assert recorded["filename"] == __file__ and recorded["lineno"] == line


def test_warnings_hidden_by_filters_are_recorded_but_stay_hidden(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("ignore")
            fakelib.quiet_deprecation()
    assert seen == []  # the user's "ignore" filter is respected
    recorded = only_call(recorder.tape, "fakelib.core:quiet_deprecation")["warnings"]
    assert [w["message"] for w in recorded] == ["quietly deprecated"]


def test_default_action_still_deduplicates_per_location(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("default")
            for _ in range(3):
                fakelib.quiet_deprecation()
    assert len(seen) == 1  # shown once, as without SAMANTA
    assert [len(c["warnings"]) for c in recorder.tape.calls] == [1, 1, 1]  # recorded every time


def test_filters_installed_by_the_library_survive(make_recorder):
    with make_recorder() as recorder:
        import fakelib

        with warnings.catch_warnings():
            fakelib.install_filter()
            assert any(f[0] == "ignore" and f[1] is not None and f[1].pattern == "installed-by-fakelib" for f in warnings.filters)
    assert len(recorder.tape.calls) == 1


def test_script_deprecation_warning_is_shown_like_without_samanta(make_recorder, tmp_path, capsys):
    """DeprecationWarning attributed to __main__ is shown by Python's default filters."""
    import runpy

    script = TESTS_DIR / "_script_for_warning_test.py"
    script.write_text("import fakelib\nfakelib.quiet_deprecation()\n", encoding="utf-8")
    try:
        with make_recorder() as recorder:
            with warnings.catch_warnings(record=True) as seen:
                warnings.resetwarnings()
                # Python's default order: later filterwarnings() calls take precedence.
                warnings.filterwarnings("ignore", category=DeprecationWarning)
                warnings.filterwarnings("default", category=DeprecationWarning, module="__main__")
                runpy.run_path(str(script), run_name="__main__")
    finally:
        script.unlink()
    assert [str(w.message) for w in seen] == ["quietly deprecated"]
    assert len(recorder.tape.calls[0]["warnings"]) == 1


def test_once_and_module_actions(make_recorder):
    with make_recorder():
        import fakelib

        for action, expected in (("once", 1), ("module", 1), ("always", 3)):
            with warnings.catch_warnings(record=True) as seen:
                warnings.simplefilter(action)
                for _ in range(3):
                    fakelib.quiet_deprecation()
            assert len(seen) == expected, action


def test_builtin_string_filters_are_matched_exactly(make_recorder):
    """CPython's default filters store the module as a plain string, not a regex."""
    with make_recorder() as recorder:
        import fakelib

        with warnings.catch_warnings(record=True) as seen:
            warnings.resetwarnings()
            warnings.filters.insert(0, ("ignore", None, DeprecationWarning, __name__, 0))
            warnings.simplefilter("always", append=True)
            fakelib.quiet_deprecation()
    assert seen == []
    assert recorder.tape.errors == []
    assert len(recorder.tape.calls[0]["warnings"]) == 1


def test_reassigned_attributes_are_not_clobbered_on_stop(make_recorder):
    import fakelib.core

    def replacement(a, b):
        return "user patch"

    with make_recorder() as recorder:
        fakelib.core.add = replacement
    assert fakelib.core.add is replacement  # SAMANTA did not undo the user's change
    assert any(e["phase"] == "uninstall" and "fakelib.core.add" in e["error"] for e in recorder.tape.errors)
