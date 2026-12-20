"""Object reconstruction through lineage paths: objects inside containers and attributes."""

from __future__ import annotations

import pytest

from samanta.core.recorder import Recorder
from samanta.core.replay import CHANGED, MATCH, SKIPPED, replay_tape

from conftest import TESTS_DIR, rewrite_module, unload

NESTLIB = '''
class Counter:
    def __init__(self, start):
        self.value = start

    def bump(self, by=1):
        self.value += by
        return self.value

    def spawn(self):
        return Counter(self.value * 10)

    @property
    def twin(self):
        return Counter(self.value)


class Pair:
    def __init__(self, left, right):
        self.left = Counter(left)
        self.right = Counter(right)


class Tagged(list):
    pass


def many(n):
    return [Counter(i) for i in range(n)]


def registry():
    return {"a": Counter(1), "b": Counter(2), "nested": {"deep": [Counter(3)]}}


def tagged():
    return Tagged([Counter(5)])
'''


@pytest.fixture
def nestlib(make_package):
    package = make_package("nestlib", {"__init__.py": NESTLIB})
    import nestlib

    return nestlib, package


def record(func):
    with Recorder(["nestlib"], project_roots=[TESTS_DIR]) as recorder:
        func()
    return recorder.tape


def bump_calls(tape):
    return [c for c in tape.calls if c["target"] == "nestlib:Counter.bump"]


def test_objects_inside_lists_are_rebuilt(nestlib):
    lib, _ = nestlib
    tape = record(lambda: (items := lib.many(3)) and items[2].bump(4))
    (bump,) = bump_calls(tape)
    assert bump["replay"]["replayable"], bump["replay"]
    assert bump["receiver"]["produced_by"] == tape.calls[0]["id"]
    assert bump["receiver"]["produced_path"] == [["index", 2]]
    assert [r.status for r in replay_tape(tape).results] == [MATCH, MATCH]


def test_objects_inside_nested_dicts_are_rebuilt(nestlib):
    lib, _ = nestlib

    def run():
        reg = lib.registry()
        reg["b"].bump()
        reg["nested"]["deep"][0].bump(2)

    tape = record(run)
    paths = [c["receiver"]["produced_path"] for c in bump_calls(tape)]
    assert paths == [[["key", "b"]], [["key", "nested"], ["key", "deep"], ["index", 0]]]
    assert all(r.status == MATCH for r in replay_tape(tape).results)


def test_objects_held_in_attributes_of_other_objects_are_rebuilt(nestlib):
    lib, _ = nestlib
    tape = record(lambda: lib.Pair(1, 2).right.bump())
    (bump,) = bump_calls(tape)
    assert bump["receiver"]["produced_path"] == [["attr", "right"]]
    assert all(r.status == MATCH for r in replay_tape(tape).results)


def test_constructor_chains_through_methods_replay(nestlib):
    lib, _ = nestlib

    def run():
        child = lib.Counter(2).spawn()
        grandchild = child.spawn()
        grandchild.bump()

    tape = record(run)
    assert all(c["replay"]["replayable"] for c in tape.calls)
    assert [r.status for r in replay_tape(tape).results] == [MATCH] * 4


def test_behaviour_change_of_a_contained_object_is_detected(nestlib):
    lib, package = nestlib
    tape = record(lambda: lib.many(2)[1].bump())
    rewrite_module(package / "__init__.py", NESTLIB.replace("self.value += by", "self.value -= by"))
    unload("nestlib")
    results = replay_tape(tape).results
    assert results[1].status == CHANGED


def test_changed_result_shape_skips_dependent_calls_with_a_reason(nestlib):
    lib, package = nestlib
    tape = record(lambda: lib.many(3)[2].bump())
    rewrite_module(package / "__init__.py", NESTLIB.replace("return [Counter(i) for i in range(n)]", "return [Counter(i) for i in range(n - 1)]"))
    unload("nestlib")
    many, bump = replay_tape(tape).results
    assert many.status == CHANGED
    assert bump.status == SKIPPED and "item [2] is missing" in bump.reason


def test_objects_from_properties_and_container_subclasses_are_not_rebuilt(nestlib):
    lib, _ = nestlib

    def run():
        lib.Counter(1).twin.bump()  # property: computed outside any recorded call
        lib.tagged()[0].bump()  # list subclass: SAMANTA does not index into it

    tape = record(run)
    bumps = bump_calls(tape)
    assert len(bumps) == 2
    for bump in bumps:
        assert not bump["replay"]["replayable"]
        assert "receiver was not created by a recorded call" in bump["replay"]["reason"]


def test_malformed_paths_in_a_tape_are_reported_not_followed(nestlib):
    lib, _ = nestlib
    tape = record(lambda: lib.many(2)[1].bump())
    bump_calls(tape)[0]["receiver"]["produced_path"] = [["attr", "__class__"], ["call", "os.system"]]
    results = replay_tape(tape).results
    assert results[1].status == SKIPPED and "cannot rebuild inputs" in results[1].reason
