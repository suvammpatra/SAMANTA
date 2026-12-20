"""Generators, async generators and async functions: recording and replay (0.2)."""

from __future__ import annotations

import asyncio
import warnings

import pytest

from samanta.core.comparator import compare_tapes
from samanta.core.recorder import Recorder
from samanta.core.replay import CHANGED, MATCH, SKIPPED, replay_tape

from conftest import TESTS_DIR, rewrite_module, unload

STREAMLIB = '''
import warnings


class Item:
    def __init__(self, n):
        self.n = n

    def double(self):
        return self.n * 2


def numbers(n):
    for i in range(n):
        yield i * 10
    return "done"


def items(n):
    for i in range(n):
        yield Item(i)


def broken(n):
    yield 1
    raise ValueError(f"broken after {n}")


def echo():
    received = yield "ready"
    while True:
        received = yield f"got {received}"


def noisy():
    warnings.warn("streaming is deprecated", DeprecationWarning, stacklevel=2)
    yield 1


def writer(path):
    yield "start"
    with open(path, "w") as handle:
        handle.write("x")
    yield "written"


async def fetch(value):
    await asyncio_sleep()
    return value + 1


async def explode(value):
    await asyncio_sleep()
    raise KeyError(value)


async def ticks(n):
    for i in range(n):
        await asyncio_sleep()
        yield i


async def asyncio_sleep():
    import asyncio
    await asyncio.sleep(0)
'''


@pytest.fixture
def streamlib(make_package):
    package = make_package("streamlib", {"__init__.py": STREAMLIB})
    import streamlib

    return streamlib, package


def record(func):
    with Recorder(["streamlib"], project_roots=[TESTS_DIR]) as recorder:
        func()
    return recorder.tape


def only(tape, target):
    (call,) = [c for c in tape.calls if c["target"] == f"streamlib:{target}"]
    return call


def test_generator_items_and_return_value_are_recorded_and_replayed(streamlib):
    lib, _ = streamlib
    tape = record(lambda: list(lib.numbers(3)))
    call = only(tape, "numbers")
    assert call["stream"] == {"kind": "generator", "items": [0, 10, 20], "count": 3, "end": {"status": "returned", "value": "done"}}
    assert [r.status for r in replay_tape(tape).results] == [MATCH]


def test_generator_behaviour_change_is_detected(streamlib):
    lib, package = streamlib
    tape = record(lambda: list(lib.numbers(3)))
    rewrite_module(package / "__init__.py", STREAMLIB.replace("yield i * 10", "yield i * 11"))
    unload("streamlib")
    (result,) = replay_tape(tape).results
    assert result.status == CHANGED
    assert {d.path for d in result.differences} == {"stream.items[1]", "stream.items[2]"}


def test_exception_raised_while_iterating_is_part_of_the_stream(streamlib):
    lib, package = streamlib

    def run():
        try:
            list(lib.broken(3))
        except ValueError:
            pass

    tape = record(run)
    end = only(tape, "broken")["stream"]["end"]
    assert end["status"] == "raised" and end["exception"]["class"] == "builtins.ValueError"
    assert replay_tape(tape).results[0].status == MATCH
    rewrite_module(package / "__init__.py", STREAMLIB.replace('raise ValueError(f"broken after {n}")', 'raise TypeError(f"broken after {n}")'))
    unload("streamlib")
    (result,) = replay_tape(tape).results
    assert result.status == CHANGED and any(d.path == "stream.end.exception.class" for d in result.differences)


def test_partially_consumed_generators_replay_the_same_prefix(streamlib):
    lib, _ = streamlib

    kept = []

    def run():
        gen = lib.numbers(100)
        assert next(gen) == 0 and next(gen) == 10
        gen.close()
        kept.append(lib.numbers(5))
        next(kept[0])  # still open when recording stops (a local would be closed by garbage collection)

    tape = record(run)
    assert next(kept[0]) == 10  # iteration after the recording stopped is not recorded
    assert tape.calls[1]["stream"]["count"] == 1
    closed, still_open = tape.calls
    assert closed["stream"]["count"] == 2 and closed["stream"]["end"] == {"status": "closed"}
    assert still_open["stream"]["count"] == 1 and still_open["stream"]["end"] == {"status": "open"}
    assert [r.status for r in replay_tape(tape).results] == [MATCH, MATCH]


def test_generators_driven_with_send_are_recorded_but_not_replayed(streamlib):
    lib, _ = streamlib

    def run():
        gen = lib.echo()
        assert next(gen) == "ready"
        assert gen.send("hi") == "got hi"
        gen.close()

    tape = record(run)
    assert only(tape, "echo")["stream"]["interactions"] == ["send"]
    (result,) = replay_tape(tape).results
    assert result.status == SKIPPED and "send()/throw()" in result.reason


def test_proxy_keeps_generator_semantics_for_the_caller(streamlib):
    lib, _ = streamlib
    with Recorder(["streamlib"], project_roots=[TESTS_DIR]):
        gen = lib.echo()
        assert next(gen) == "ready"
        assert gen.send(5) == "got 5"
        with pytest.raises(KeyError):
            gen.throw(KeyError("x"))
        assert list(lib.numbers(2)) == [0, 10]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            list(lib.noisy())
    assert caught and caught[0].filename == __file__  # still attributed to the consuming code


def test_side_effects_while_iterating_are_attributed_to_the_call(streamlib, tmp_path):
    lib, _ = streamlib
    target = tmp_path / "out.txt"
    tape = record(lambda: list(lib.writer(str(target))))
    assert "file-write" in only(tape, "writer")["effects"]
    (result,) = replay_tape(tape).results
    assert result.status == SKIPPED and "file-write" in result.reason


def test_objects_yielded_by_generators_can_be_receivers(streamlib):
    lib, _ = streamlib

    def run():
        for item in lib.items(3):
            if item.n == 2:
                item.double()

    tape = record(run)
    double = only(tape, "Item.double")
    assert double["replay"]["replayable"], double["replay"]
    assert double["receiver"]["produced_path"] == [["item", 2]]
    assert [r.status for r in replay_tape(tape).results] == [MATCH, MATCH]


def test_async_functions_and_async_exceptions_replay(streamlib):
    lib, package = streamlib

    async def main():
        assert await lib.fetch(1) == 2
        with pytest.raises(KeyError):
            await lib.explode("k")

    tape = record(lambda: asyncio.run(main()))
    fetch, explode = only(tape, "fetch"), only(tape, "explode")
    assert fetch["async"] and fetch["outcome"] == {"status": "returned", "value": 2}
    assert explode["outcome"]["status"] == "raised"
    assert [r.status for r in replay_tape(tape).results] == [MATCH, MATCH]
    rewrite_module(package / "__init__.py", STREAMLIB.replace("return value + 1", "return value + 2"))
    unload("streamlib")
    statuses = {r.target: r.status for r in replay_tape(tape).results}
    assert statuses == {"streamlib:fetch": CHANGED, "streamlib:explode": MATCH}


def test_async_generators_are_recorded_and_replayed(streamlib):
    lib, _ = streamlib

    async def main():
        return [i async for i in lib.ticks(3)]

    tape = record(lambda: asyncio.run(main()))
    call = only(tape, "ticks")
    assert call["stream"]["kind"] == "async-generator" and call["stream"]["items"] == [0, 1, 2]
    assert call["effects"] is None  # async iteration interleaves: effects cannot be attributed
    assert [r.status for r in replay_tape(tape).results] == [MATCH]
    assert [r.status for r in replay_tape(tape, isolate=True, timeout=60).results] == [MATCH]


def test_tape_comparison_includes_streams(streamlib):
    lib, package = streamlib
    first = record(lambda: list(lib.numbers(2)))
    rewrite_module(package / "__init__.py", STREAMLIB.replace('return "done"', 'return "finished"'))
    unload("streamlib")
    import streamlib as reloaded

    second = record(lambda: list(reloaded.numbers(2)))
    comparison = compare_tapes(first, second)
    (changed,) = comparison.changed
    assert [d.path for d in changed.differences] == ["stream.end.return"]
