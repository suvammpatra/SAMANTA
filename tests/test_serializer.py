import collections
import datetime as dt
import decimal
import enum
import json
import math
import pathlib
import uuid

import pytest

from samanta.core.serializer import (
    TAG,
    Encoder,
    NotReconstructable,
    SerializerLimits,
    canonical_json,
    decode,
    normalize_repr,
    reconstruct_error,
)


class Shade(enum.Enum):
    LIGHT = 1
    DARK = 2


def roundtrip(value, limits=None):
    encoded = Encoder(limits).encode(value)
    text = json.dumps(encoded, allow_nan=False)  # must be strict JSON
    return decode(json.loads(text))


@pytest.mark.parametrize(
    "value",
    [
        None, True, False, 0, -7, 2**80, 1.5, "text", "", [1, "a", None], {"a": 1, "b": [2, 3]},
        (1, 2), (), {1, 2, 3}, frozenset({"x"}), {1: "int key"}, {(1, 2): "tuple key"}, {"$type": "dollar key"},
        b"\x00\xff", bytearray(b"abc"), complex(1, -2), decimal.Decimal("1.10"),
        dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC), dt.date(2026, 1, 2), dt.time(3, 4),
        dt.timedelta(days=1, seconds=5, microseconds=7), uuid.UUID(int=5), pathlib.PurePosixPath("/a/b"),
        collections.OrderedDict(a=1), Shade.DARK, [[[1]]], {"nested": {"deep": (1, [2, {3}])}},
    ],
)
def test_roundtrip_preserves_value_and_type(value):
    result = roundtrip(value)
    assert result == value
    assert type(result) is type(value)


def test_bool_is_not_confused_with_int():
    assert roundtrip(True) is True
    assert roundtrip([1, True]) == [1, True] and roundtrip([1, True])[1] is True


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_non_finite_floats(value):
    result = roundtrip(value)
    assert (math.isnan(result) and math.isnan(value)) or result == value


def test_plain_dicts_and_lists_stay_readable_json():
    assert Encoder().encode({"a": [1, 2], "b": None}) == {"a": [1, 2], "b": None}


def test_objects_are_summaries_and_not_reconstructable():
    class Thing:
        def __init__(self):
            self.size = 3
            self._hidden = "x"

        def __repr__(self):
            return "<Thing size=3>"

    encoded = Encoder().encode(Thing())
    assert encoded[TAG] == "object"
    assert encoded["class"].endswith("Thing")
    assert encoded["repr"] == "<Thing size=3>"
    assert encoded["state"] == {"size": 3, "_hidden": "x"}
    with pytest.raises(NotReconstructable, match="summaries"):
        decode(encoded)


def test_slots_state_is_captured():
    class Slotted:
        __slots__ = ("a", "b")

        def __init__(self):
            self.a = 1  # b intentionally unset

    assert Encoder().encode(Slotted())["state"] == {"a": 1}


def test_failing_repr_is_recorded_not_raised():
    class Broken:
        def __repr__(self):
            raise RuntimeError("no repr for you")

    encoded = Encoder().encode(Broken())
    assert "repr" not in encoded
    assert encoded["repr_error"] == "RuntimeError: no repr for you"


def test_cycles_are_detected():
    items = [1]
    items.append(items)
    encoded = Encoder().encode(items)
    assert encoded[1] == {TAG: "cycle", "class": "builtins.list"}
    assert "cycle" in reconstruct_error(encoded)


def test_limits_truncate_and_mark_values():
    limits = SerializerLimits(max_depth=2, max_items=3, max_string=5)
    encoder = Encoder(limits)
    long_text = encoder.encode("abcdefgh")
    assert long_text["truncated"] and long_text["length"] == 8 and long_text["prefix"] == "abcde"
    long_list = encoder.encode(list(range(10)))
    assert long_list["truncated"] and long_list["length"] == 10 and long_list["items"] == [0, 1, 2]
    deep = encoder.encode([[[1]]])
    assert deep[0][0] == {TAG: "truncated", "reason": "max_depth", "class": "builtins.list"}
    for value in (long_text, long_list, deep):
        assert reconstruct_error(value) is not None


def test_exceptions_are_encoded_with_class_message_and_args():
    encoded = Encoder().encode(KeyError("missing", 2))
    assert encoded == {TAG: "exception", "class": "builtins.KeyError", "message": "('missing', 2)", "args": ["missing", 2]}


def test_sensitive_keys_are_redacted():
    encoded = Encoder().encode({"user": "bob", "Password": "hunter2", "headers": {"Authorization": "Bearer x"}})
    assert encoded["user"] == "bob"
    assert encoded["Password"] == {TAG: "redacted"}
    assert encoded["headers"]["Authorization"] == {TAG: "redacted"}
    assert "hunter2" not in json.dumps(encoded)
    assert "redacted" in reconstruct_error(encoded)


def test_redaction_can_be_disabled():
    encoded = Encoder(SerializerLimits(redact_keys=())).encode({"password": "x"})
    assert encoded == {"password": "x"}


def test_references_resolve_only_for_imported_modules():
    encoded = Encoder().encode(json.dumps)
    assert encoded == {TAG: "ref", "kind": "function", "name": "json:dumps"}
    assert decode(encoded) is json.dumps
    with pytest.raises(NotReconstructable, match="not imported"):
        decode({TAG: "ref", "kind": "function", "name": "surely_not_imported_module_xyz:func"})


def test_decoding_never_imports(monkeypatch):
    import sys

    monkeypatch.delitem(sys.modules, "colorsys", raising=False)
    with pytest.raises(NotReconstructable):
        decode({TAG: "ref", "kind": "function", "name": "colorsys:rgb_to_hls"})
    assert "colorsys" not in sys.modules


def test_bound_builtin_methods_are_summaries_not_references():
    encoded = Encoder().encode([].append)
    assert encoded[TAG] == "object"


def test_namedtuple_is_a_summary_with_fields():
    Pair = collections.namedtuple("Pair", "a b")
    encoded = Encoder().encode(Pair(1, 2))
    assert encoded[TAG] == "tuple" and encoded["fields"] == ["a", "b"] and encoded["items"] == [1, 2]
    assert "summary" in reconstruct_error(encoded)


def test_unknown_tag_is_not_reconstructable():
    with pytest.raises(NotReconstructable, match="unknown"):
        decode({TAG: "mystery"})


def test_canonical_json_ignores_memory_addresses():
    a = {TAG: "object", "class": "x.Y", "repr": "<Y at 0x7f00aa>"}
    b = {TAG: "object", "class": "x.Y", "repr": "<Y at 0x1234ff>"}
    assert canonical_json(a) == canonical_json(b)
    assert normalize_repr("<obj at 0xDEADBEEF>") == "<obj at 0x?>"


def test_set_encoding_is_deterministic():
    assert Encoder().encode({"b", "a", "c"}) == Encoder().encode({"c", "a", "b"})
