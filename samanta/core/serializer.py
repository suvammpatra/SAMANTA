"""Safe, JSON-compatible encoding of arbitrary Python values.

Design rules
------------
* Encoding never fails: values that cannot be represented faithfully are
  stored as a *summary* (class name, ``repr`` and shallow state) and flagged as
  not reconstructable. Errors raised by a value's ``__repr__`` are recorded in
  the summary, never hidden.
* Decoding never executes code and never imports modules. References to
  classes, functions and enum members are resolved only against modules that
  are *already* present in ``sys.modules``.
* No pickle, no ``eval``.

Encoded form
------------
JSON primitives (``None``, ``bool``, ``int``, ``str``, finite ``float``) and
plain lists are stored as-is. A plain dict whose keys are all strings that do
not start with ``$`` is stored as a JSON object. Everything else is a *tagged*
JSON object carrying a ``"$type"`` key, e.g. ``{"$type": "tuple", "items": [...]}``.
See docs/tape-format.md for the full table.
"""

from __future__ import annotations

import base64
import collections
import datetime as dt
import decimal
import enum
import hashlib
import inspect
import json
import math
import pathlib
import re
import sys
import types
import uuid
from dataclasses import dataclass, field
from typing import Any

TAG = "$type"

DEFAULT_REDACT_KEYS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "auth",
    "cookie",
    "credential",
    "private_key",
)

_ADDRESS_RE = re.compile(r"0x[0-9a-fA-F]+")


REDACTED_MARK = "[REDACTED]"

# Keys that name a *quantity* of a sensitive thing (max_tokens, password_length)
# hold numbers, not secrets; redacting them would only hide useful data.
_QUANTITY_KEY_RE = re.compile(r"^(?:max|min|num|n|count|total|limit)_|_(?:count|limit|len|length|size|min|max)$")

# Python refuses to convert ints longer than ~4300 decimal digits to str by default.
_MAX_DECIMAL_INT_BITS = 12_000

# Secrets recognisable by their *value*, wherever they appear in a string.
#
# Every pattern must run in linear time on hostile input (strings come from
# arbitrary libraries). Rules followed, and checked by tests/test_security.py:
# * a pattern may only *start* at the beginning of a run of the characters it
#   consumes (a negative lookbehind instead of ``\b``), so a long run is never
#   rescanned from each of its positions;
# * repetitions that can fail after scanning are bounded or possessive.
_VALUE_PATTERNS: tuple[tuple[str, str], ...] = (
    # PEM private keys
    (r"-----BEGIN [A-Z0-9 ]{0,64}PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]{0,64}PRIVATE KEY-----|$)", REDACTED_MARK),
    # credentials embedded in URLs: scheme://user:password@host
    (r"(?i)(?<![a-z0-9+.\-])([a-z][a-z0-9+.\-]{0,31}://[^\s/:@]{1,256}:)[^\s/@]{1,512}@", r"\1" + REDACTED_MARK + "@"),
    # HTTP authorization schemes: "Bearer <token>", "Basic <b64>"
    (r"(?i)(?<![A-Za-z0-9])(bearer|basic|digest|token)(\s{1,16})[A-Za-z0-9._~+/\-]{8,}+=*", r"\1\2" + REDACTED_MARK),
    # well-known token formats
    (r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])", REDACTED_MARK),
    (r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{30,}+|github_pat_[A-Za-z0-9_]{40,}+)", REDACTED_MARK),
    (r"(?<![A-Za-z0-9\-])xox[abprs]-[A-Za-z0-9\-]{10,}+", REDACTED_MARK),
    (r"(?<![A-Za-z0-9_\-])eyJ[A-Za-z0-9_\-]{8,}+\.eyJ[A-Za-z0-9_\-]{8,}+\.[A-Za-z0-9_\-]{8,}+", REDACTED_MARK),
    (r"(?<![A-Za-z0-9_\-])sk[-_][A-Za-z0-9_\-]{20,}+", REDACTED_MARK),
    (r"(?<![A-Za-z0-9_\-])AIza[0-9A-Za-z_\-]{35}", REDACTED_MARK),
    # GitLab, Hugging Face, npm and PyPI tokens; Google OAuth access tokens
    (r"(?<![A-Za-z0-9_\-])glpat-[A-Za-z0-9_\-]{20,}+", REDACTED_MARK),
    (r"(?<![A-Za-z0-9_])hf_[A-Za-z0-9]{30,}+", REDACTED_MARK),
    (r"(?<![A-Za-z0-9_])npm_[A-Za-z0-9]{36,}+", REDACTED_MARK),
    (r"(?<![A-Za-z0-9_\-])pypi-[A-Za-z0-9_\-]{50,}+", REDACTED_MARK),
    (r"(?<![A-Za-z0-9_.])ya29\.[A-Za-z0-9_\-]{20,}+", REDACTED_MARK),
    # Slack/Discord-style webhook URLs carry their secret in the path
    (r"(?i)(https://hooks\.slack\.com/services/)[A-Za-z0-9/]{10,}+", r"\1" + REDACTED_MARK),
    (r"(?i)(https://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/)[A-Za-z0-9/_\-]{10,}+", r"\1" + REDACTED_MARK),
    # Azure storage / service bus connection strings
    (r"(?i)((?:AccountKey|SharedAccessKey|SharedAccessSignature)=)[^;\s'\"]{8,}+", r"\1" + REDACTED_MARK),
)

# User-supplied patterns (samanta.toml, or a tape's metadata) are checked
# before use; see regex_problem().
MAX_REDACT_PATTERNS = 64
MAX_REDACT_PATTERN_LENGTH = 500

# Strings longer than this are not scanned in full for secrets when deciding
# whether a fingerprint (sha256) of the whole value may be stored.
MAX_SCAN_FOR_HASH = 200_000


@dataclass(frozen=True)
class SerializerLimits:
    """Bounds and redaction settings that keep tapes small, fast and free of secrets."""

    max_depth: int = 6
    max_items: int = 100
    max_string: int = 10_000
    max_repr: int = 500
    redact_keys: tuple[str, ...] = field(default=DEFAULT_REDACT_KEYS)
    redact_values: bool = True
    redact_patterns: tuple[str, ...] = ()
    call_repr: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_depth": self.max_depth,
            "max_items": self.max_items,
            "max_string": self.max_string,
            "max_repr": self.max_repr,
            "redact_keys": list(self.redact_keys),
            "redact_values": self.redact_values,
            "redact_patterns": list(self.redact_patterns),
            "call_repr": self.call_repr,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SerializerLimits:
        """Limits stored in a tape. Raises ``ValueError`` for malformed values."""
        for key in ("redact_keys", "redact_patterns"):
            value = data.get(key, ())
            if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"{key} must be a list of strings")
        problem = redact_patterns_problem(data.get("redact_patterns", ()))
        if problem:
            raise ValueError(f"redact_patterns: {problem}")
        for key in ("max_depth", "max_items", "max_string", "max_repr"):
            value = data.get(key, 1)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= LIMIT_CEILINGS[key]:
                raise ValueError(f"{key} must be an integer from 1 to {LIMIT_CEILINGS[key]}, got {value!r}")
        return cls(
            max_depth=int(data.get("max_depth", cls.max_depth)),
            max_items=int(data.get("max_items", cls.max_items)),
            max_string=int(data.get("max_string", cls.max_string)),
            max_repr=int(data.get("max_repr", cls.max_repr)),
            redact_keys=tuple(data.get("redact_keys", DEFAULT_REDACT_KEYS)),
            redact_values=bool(data.get("redact_values", True)),
            redact_patterns=tuple(data.get("redact_patterns", ())),
            call_repr=bool(data.get("call_repr", True)),
        )


# Upper bounds for SerializerLimits values read from configuration or tapes.
LIMIT_CEILINGS = {"max_depth": 50, "max_items": 100_000, "max_string": 10_000_000, "max_repr": 1_000_000}


def regex_problem(pattern: str) -> str | None:
    """Why a user-supplied redaction pattern is refused, or ``None`` if it is accepted.

    Patterns are applied to every recorded string, including ones from a
    tape someone else wrote, so they must not be able to take exponential
    time. Refused: invalid syntax, very long patterns, backreferences, a
    variable-length repetition nested inside an unbounded one (``(a+)+``) and
    an alternation whose branches can start with the same character inside an
    unbounded repetition (``(a|ab)*``). This is a conservative static check;
    rewrite a refused pattern with possessive quantifiers or atomic groups.
    """
    if not isinstance(pattern, str):
        return f"pattern must be a string, got {type(pattern).__name__}"
    if len(pattern) > MAX_REDACT_PATTERN_LENGTH:
        return f"pattern is longer than {MAX_REDACT_PATTERN_LENGTH} characters"
    try:
        re.compile(pattern)
    except re.error as exc:
        return f"invalid regular expression {pattern!r} ({exc})"
    try:
        from re import _parser  # CPython's regex parser (3.11+); used read-only
        tree = _parser.parse(pattern)
    except Exception:  # an interpreter without it: fall back to a textual check
        if re.search(r"\\[1-9]|\(\?P=|\([^()]*[+*}]\)[+*{]", pattern):
            return f"pattern {pattern!r} may take exponential time (nested repetition or backreference)"
        return None
    reason = _regex_tree_problem(tree, _parser, inside_unbounded=False)
    return f"pattern {pattern!r} may take exponential time: {reason}" if reason else None


def redact_patterns_problem(patterns: Any) -> str | None:
    if not isinstance(patterns, (list, tuple)):
        return "must be a list of strings"
    if len(patterns) > MAX_REDACT_PATTERNS:
        return f"at most {MAX_REDACT_PATTERNS} patterns are allowed"
    for pattern in patterns:
        problem = regex_problem(pattern)
        if problem:
            return problem
    return None


def _regex_tree_problem(tree: Any, parser: Any, inside_unbounded: bool) -> str | None:
    constants = parser._constants if hasattr(parser, "_constants") else parser
    maxrepeat = constants.MAXREPEAT
    for op, av in tree:
        name = str(op)
        if name in ("GROUPREF", "GROUPREF_EXISTS"):
            return "backreferences are not allowed"
        if name in ("MAX_REPEAT", "MIN_REPEAT"):
            low, high, sub = av
            unbounded = high is maxrepeat or high > 1000
            if inside_unbounded and high != low:
                return "a repetition is nested inside an unbounded repetition"
            if unbounded and _ambiguous_branch(sub, parser):
                return "an alternation with overlapping branches is repeated without bound"
            reason = _regex_tree_problem(sub, parser, inside_unbounded or unbounded)
            if reason:
                return reason
        elif name == "POSSESSIVE_REPEAT" or name == "ATOMIC_GROUP":
            sub = av[2] if name == "POSSESSIVE_REPEAT" else av
            reason = _regex_tree_problem(sub, parser, False)  # no backtracking into these
            if reason:
                return reason
        elif name == "SUBPATTERN":
            reason = _regex_tree_problem(av[-1], parser, inside_unbounded)
            if reason:
                return reason
        elif name == "BRANCH":
            for branch in av[1]:
                reason = _regex_tree_problem(branch, parser, inside_unbounded)
                if reason:
                    return reason
        elif name in ("ASSERT", "ASSERT_NOT"):
            reason = _regex_tree_problem(av[1], parser, False)
            if reason:
                return reason
    return None


def _first_chars(tree: Any) -> set[int] | None:
    """Characters a subpattern can start with; ``None`` = unknown / any."""
    for op, av in tree:
        name = str(op)
        if name == "LITERAL":
            return {av}
        if name == "SUBPATTERN":
            return _first_chars(av[-1])
        if name in ("AT",):
            continue  # anchors consume nothing
        return None
    return set()


def _ambiguous_branch(tree: Any, parser: Any) -> bool:
    """Does a repeated body contain an alternation whose branches may start alike?

    Empty branches (``a|ab`` is parsed as ``a(?:|b)``) and branches whose first
    character is not a plain literal count as ambiguous: conservative.
    """
    for op, av in tree:
        name = str(op)
        if name == "SUBPATTERN" and _ambiguous_branch(av[-1], parser):
            return True
        if name == "BRANCH":
            seen: set[int] = set()
            for branch in av[1]:
                first = _first_chars(branch)
                if not first or first & seen:
                    return True
                seen |= first
            for branch in av[1]:
                if _ambiguous_branch(branch, parser):
                    return True
    return False


class Scrubber:
    """Replaces secret-looking substrings with ``[REDACTED]``."""

    def __init__(self, limits: SerializerLimits) -> None:
        self.enabled = limits.redact_values or bool(limits.redact_patterns)
        rules: list[tuple[re.Pattern[str], str]] = []
        if limits.redact_values:
            rules += [(re.compile(pattern), replacement) for pattern, replacement in _VALUE_PATTERNS]
            if limits.redact_keys:
                keys = "|".join(re.escape(key).replace("_", "[_\\-]?") for key in limits.redact_keys)
                # key=value / key: value / "key": "value" / ?key=value with a sensitive key name.
                # The marker must end the name or be followed by a separator ("access_token",
                # "secret_key", "password") so that e.g. "tokenizer=" is left alone.
                rules.append((
                    re.compile(
                        r"(?i)((?<![A-Za-z0-9])(?:" + keys + r")s?(?:[_\-.][A-Za-z0-9_\-.]{0,64})?"
                        r"['\"]?\s{0,16}[=:]\s{0,16}['\"]?)([^\s'\"&;,}]+)"
                    ),
                    r"\1" + REDACTED_MARK,
                ))
        problem = redact_patterns_problem(limits.redact_patterns)
        if problem:
            raise ValueError(f"redact_patterns: {problem}")
        rules += [(re.compile(pattern), REDACTED_MARK) for pattern in limits.redact_patterns]
        self._rules = rules

    def scrub(self, text: str) -> str:
        if not self.enabled:
            return text
        for pattern, replacement in self._rules:
            text = pattern.sub(replacement, text)
        return text


class NotReconstructable(Exception):
    """An encoded value cannot be turned back into an equivalent Python object."""


def qualified_name(obj: Any) -> str:
    module = getattr(obj, "__module__", None) or "<unknown>"
    qualname = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", None) or "<unknown>"
    return f"{module}.{qualname}"


def describe_error(exc: BaseException) -> str:
    """``"ExceptionClass: message"``; never raises, even if ``str(exc)`` does."""
    try:
        name = type(exc).__name__
    except Exception:
        name = "<unknown exception>"
    try:
        message = str(exc)
    except Exception as inner:
        try:
            message = f"<str() failed: {type(inner).__name__}>"
        except Exception:
            message = "<str() failed>"
    if not isinstance(message, str):
        message = "<str() returned a non-string>"
    return f"{name}: {message}"


def safe_repr(value: Any, limit: int) -> tuple[str | None, str | None]:
    """Return ``(repr, error)``. Exactly one of them is not ``None``."""
    try:
        text = repr(value)
    except Exception as exc:  # repr() of third-party objects may fail; report it.
        return None, describe_error(exc)
    if not isinstance(text, str):
        return None, f"TypeError: __repr__ returned {type(text).__name__}"
    if len(text) > limit:
        text = text[:limit] + "..."
    return text, None


def safe_str(value: Any, limit: int) -> str:
    try:
        text = str(value)
    except Exception as exc:
        return f"<str() failed: {describe_error(exc)}>"
    return text if len(text) <= limit else text[:limit] + "..."


def normalize_key(key: str) -> str:
    """``accessToken`` / ``X-Api-Key`` / ``db.password`` -> ``access_token`` / ``x_api_key`` / ``db_password``."""
    key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    return re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")


def normalize_repr(text: str) -> str:
    """Remove memory addresses so reprs of equal objects compare equal across runs."""
    return _ADDRESS_RE.sub("0x?", text)


def canonical_json(data: Any) -> str:
    """Deterministic JSON string of already-encoded data (memory addresses removed)."""
    return json.dumps(_strip_addresses(data), sort_keys=True, separators=(",", ":"))


def _strip_addresses(data: Any) -> Any:
    if isinstance(data, list):
        return [_strip_addresses(item) for item in data]
    if isinstance(data, dict):
        out = {}
        for key, value in data.items():
            if key in ("produced_by", "produced_path"):
                continue  # lineage links are tape-local
            if key == "repr" and isinstance(value, str):
                out[key] = normalize_repr(value)
            else:
                out[key] = _strip_addresses(value)
        return out
    return data


class Encoder:
    """Turn Python values into JSON-compatible data. Never raises for user values.

    ``origin_of`` (optional) maps an object to the id of the recorded call
    that produced it; object summaries then carry ``"produced_by"`` so replay
    can stand in the live object rebuilt from that call.
    """

    def __init__(self, limits: SerializerLimits | None = None, origin_of: Any = None) -> None:
        self.limits = limits or SerializerLimits()
        self._redact = tuple(key.lower().replace("-", "_") for key in self.limits.redact_keys)
        self._redact_re = (
            re.compile(r"(?:^|_)(?:" + "|".join(re.escape(key) for key in self._redact) + r")s?(?:$|_)") if self._redact else None
        )
        self.scrubber = Scrubber(self.limits)
        self._origin_of = origin_of

    def scrub(self, text: str) -> str:
        return self.scrubber.scrub(text)

    # -- public -----------------------------------------------------------
    def encode(self, value: Any) -> Any:
        return self._encode(value, 0, set())

    def is_sensitive_key(self, key: Any) -> bool:
        if isinstance(key, (bytes, bytearray)):
            key = bytes(key).decode("latin-1")
        if not isinstance(key, str) or self._redact_re is None:
            return False
        normalized = normalize_key(key)
        return self._redact_re.search(normalized) is not None and _QUANTITY_KEY_RE.search(normalized) is None

    def redacted(self) -> dict[str, Any]:
        return {TAG: "redacted"}

    # -- implementation ---------------------------------------------------
    def _encode(self, value: Any, depth: int, active: set[int]) -> Any:
        # Dispatch on type(value), never isinstance(): objects can spoof __class__.
        kind = type(value)
        if value is None or kind is bool:
            return value
        if kind is int:
            if value.bit_length() > _MAX_DECIMAL_INT_BITS:
                # json cannot write ints beyond sys.get_int_max_str_digits(); hex has no such limit.
                return {TAG: "int", "hex": hex(value)}
            return value
        if kind is float:
            if math.isfinite(value):
                return value
            return {TAG: "float", "value": "nan" if math.isnan(value) else ("inf" if value > 0 else "-inf")}
        if kind is str:
            return self._encode_str(value)
        try:
            return self._encode_other(value, kind, depth, active)
        except Exception as exc:  # hostile __len__/__iter__/items()/args...: summarise, never raise
            return {TAG: "object", "class": qualified_name(kind), "encode_error": self.scrub(describe_error(exc))}

    def _encode_other(self, value: Any, kind: type, depth: int, active: set[int]) -> Any:
        limits = self.limits
        if kind is bytes or kind is bytearray:
            tag = "bytes" if kind is bytes else "bytearray"
            if len(value) <= limits.max_string:
                return {TAG: tag, "base64": base64.b64encode(value).decode("ascii")}
            return {TAG: tag, "truncated": True, "length": len(value), "sha256": hashlib.sha256(value).hexdigest()}
        if kind is complex:
            return {TAG: "complex", "real": self._encode(value.real, depth, active), "imag": self._encode(value.imag, depth, active)}
        if issubclass(kind, enum.Enum):
            return {TAG: "enum", "class": qualified_name(kind), "name": value.name, "value": self._encode(value.value, depth + 1, active)}
        if kind is decimal.Decimal:
            return {TAG: "decimal", "value": str(value)}
        if kind is dt.datetime or kind is dt.time:
            result: dict[str, Any] = {TAG: "datetime" if kind is dt.datetime else "time", "value": value.isoformat()}
            if value.fold:
                result["fold"] = value.fold
            if value.tzinfo is not None and type(value.tzinfo) is not dt.timezone:
                # zoneinfo/pytz/custom tzinfo: isoformat() keeps only the current offset.
                result["tzinfo"] = qualified_name(type(value.tzinfo))
            return result
        if kind is dt.date:
            return {TAG: "date", "value": value.isoformat()}
        if kind is dt.timedelta:
            return {TAG: "timedelta", "days": value.days, "seconds": value.seconds, "microseconds": value.microseconds}
        if kind is uuid.UUID:
            return {TAG: "uuid", "value": str(value)}
        if issubclass(kind, pathlib.PurePath):
            return {TAG: "path", "class": kind.__name__, "value": self.scrub(str(value))}
        if issubclass(kind, BaseException):
            return self._encode_exception(value, depth, active)
        if issubclass(kind, types.ModuleType):
            return {TAG: "module", "name": value.__name__}
        if issubclass(kind, type) or kind is types.FunctionType or _is_module_builtin(value):
            return {TAG: "ref", "kind": "class" if issubclass(kind, type) else "function", "name": _ref_name(value)}
        if issubclass(kind, (list, tuple, set, frozenset, dict)):
            if id(value) in active:
                return {TAG: "cycle", "class": qualified_name(kind)}
            if depth >= limits.max_depth:
                return {TAG: "truncated", "reason": "max_depth", "class": qualified_name(kind)}
            active.add(id(value))
            try:
                return self._encode_container(value, kind, depth, active)
            finally:
                active.discard(id(value))
        return self._encode_object(value, depth, active)

    def _encode_container(self, value: Any, kind: type, depth: int, active: set[int]) -> Any:
        limits = self.limits
        length = len(value)
        truncated = length > limits.max_items

        if issubclass(kind, dict):
            pairs = []
            plain = kind is dict
            for index, (key, item) in enumerate(dict.items(value) if kind is dict else value.items()):
                if index >= limits.max_items:
                    break
                if not isinstance(key, str) or key.startswith("$"):
                    plain = False
                encoded_item = self.redacted() if self.is_sensitive_key(key) else self._encode(item, depth + 1, active)
                pairs.append((key, encoded_item))
            if plain and not truncated:
                return {key: item for key, item in pairs}
            result: dict[str, Any] = {
                TAG: "dict",
                "items": [[self._encode(key, depth + 1, active), item] for key, item in pairs],
            }
            if kind is not dict:
                result["class"] = qualified_name(kind)
            if truncated:
                result.update(truncated=True, length=length)
            return result

        if issubclass(kind, (set, frozenset)):
            tag = "frozenset" if issubclass(kind, frozenset) else "set"
            if truncated:
                # Set iteration order depends on hash seeds, so a partial item list would
                # differ between runs. Large sets are stored by size only.
                result = {TAG: tag, "items": [], "items_omitted": True}
            else:
                items = [self._encode(item, depth + 1, active) for item in value]
                items.sort(key=canonical_json)
                result = {TAG: tag, "items": items}
        else:
            items = [self._encode(item, depth + 1, active) for item in _take(value, limits.max_items)]
            if length == 2 and self.is_sensitive_key(value[0]):
                items[1] = self.redacted()  # ("Authorization", "Bearer ...") header-style pairs
            if kind is list and not truncated:
                return items
            result = {TAG: "tuple" if issubclass(kind, tuple) else "list", "items": items}
            fields = getattr(kind, "_fields", None)
            if issubclass(kind, tuple) and isinstance(fields, tuple):
                result["fields"] = list(fields)
        if kind not in (list, tuple, set, frozenset):
            result["class"] = qualified_name(kind)
        if truncated:
            result.update(truncated=True, length=length)
        return result

    def _encode_str(self, value: str) -> Any:
        limits = self.limits
        if len(value) <= limits.max_string:
            scrubbed = self.scrub(value)
            if scrubbed == value:
                return value
            return {TAG: "str", "redacted": True, "value": scrubbed}
        # Only the stored prefix is kept, so only the prefix needs scrubbing (the
        # whole string could be huge). A fingerprint of the full value is stored
        # only when the full value was scanned and holds nothing secret-looking.
        raw_prefix = value[: limits.max_string]
        prefix = self.scrub(raw_prefix)
        result: dict[str, Any] = {TAG: "str", "truncated": True, "length": len(value), "prefix": prefix}
        if prefix != raw_prefix:
            result["redacted"] = True
        elif len(value) > MAX_SCAN_FOR_HASH:
            result["sha256_omitted"] = "too long to scan for secrets"
        elif self.scrub(value) != value:
            result["redacted"] = True
        else:
            result["sha256"] = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()
        return result

    def _encode_exception(self, exc: BaseException, depth: int, active: set[int]) -> dict[str, Any]:
        return {
            TAG: "exception",
            "class": qualified_name(type(exc)),
            "message": self.scrub(safe_str(exc, self.limits.max_repr)),
            "args": [self._encode(arg, depth + 1, active) for arg in _take(BaseException.__dict__["args"].__get__(exc), self.limits.max_items)],
        }

    def _encode_object(self, value: Any, depth: int, active: set[int]) -> dict[str, Any]:
        result: dict[str, Any] = {TAG: "object", "class": qualified_name(type(value))}
        if self.limits.call_repr:
            text, error = safe_repr(value, self.limits.max_repr)
            if error is None:
                result["repr"] = self.scrub(text)
            else:
                result["repr_error"] = self.scrub(error)
        if self._origin_of is not None:
            origin = self._origin_of(value)
            if origin is not None:
                result["produced_by"], path = origin
                if path:
                    result["produced_path"] = [list(step) for step in path]
        if id(value) in active or depth >= self.limits.max_depth:
            return result
        state, state_error = object_state(value)
        if state_error is not None:
            result["state_error"] = state_error
        elif state:
            active.add(id(value))
            try:
                encoded_state = {}
                for index, (key, item) in enumerate(state.items()):
                    if index >= self.limits.max_items:
                        result["state_truncated"] = True
                        break
                    encoded_state[key] = self.redacted() if self.is_sensitive_key(key) else self._encode(item, depth + 1, active)
                result["state"] = encoded_state
            finally:
                active.discard(id(value))
        return result


def _take(iterable: Any, limit: int) -> list[Any]:
    out = []
    for index, item in enumerate(iterable):
        if index >= limit:
            break
        out.append(item)
    return out


def _is_module_builtin(value: Any) -> bool:
    """A C function defined at module level (not a bound method of some object)."""
    if not isinstance(value, types.BuiltinFunctionType):
        return False
    owner = getattr(value, "__self__", None)
    return owner is None or isinstance(owner, types.ModuleType)


def _ref_name(obj: Any) -> str:
    module = getattr(obj, "__module__", None) or "builtins"
    qualname = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", "<unknown>")
    return f"{module}:{qualname}"


def object_state(value: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Shallow instance state from ``__dict__`` and ``__slots__``. Does not call user methods."""
    state: dict[str, Any] = {}
    try:
        instance_dict = object.__getattribute__(value, "__dict__")
    except AttributeError:
        instance_dict = None
    except Exception as exc:
        return None, describe_error(exc)
    if isinstance(instance_dict, dict):
        for key, item in instance_dict.items():
            if isinstance(key, str):
                state[key] = item
    for klass in type(value).__mro__:
        slots = klass.__dict__.get("__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for slot in slots:
            if slot in ("__dict__", "__weakref__") or slot in state:
                continue
            try:
                state[slot] = object.__getattribute__(value, slot)
            except AttributeError:
                continue  # unset slot: genuinely absent, nothing to record
            except Exception as exc:
                return None, describe_error(exc)
    return state, None


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

def decode(data: Any, resolve: Any = None) -> Any:
    """Rebuild a Python value from encoded data.

    Raises :class:`NotReconstructable` for summaries (objects, truncated
    values, redacted values, exceptions) and for references whose module is
    not already imported. ``resolve(call_id, summary)``, when given, is asked
    for object summaries carrying ``"produced_by"``: it returns the live
    object rebuilt by replaying that call, or raises NotReconstructable.
    """
    try:
        return _decode(data, resolve, 0)
    except RecursionError as exc:
        raise NotReconstructable("value is nested too deeply to rebuild") from exc
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        # Malformed or hand-edited tape data: report it as unbuildable, never crash.
        raise NotReconstructable(f"malformed encoded value ({type(exc).__name__}: {exc})") from exc


def _decode(data: Any, resolve: Any, depth: int) -> Any:
    if data is None or isinstance(data, (bool, int, float, str)):
        return data
    if isinstance(data, list):
        return [_decode(item, resolve, depth + 1) for item in data]
    if not isinstance(data, dict):
        raise NotReconstructable(f"unexpected JSON value of type {type(data).__name__}")
    tag = data.get(TAG)
    if tag is None:
        return {key: _decode(item, resolve, depth + 1) for key, item in data.items()}
    if data.get("truncated"):
        raise NotReconstructable(f"{tag} value was truncated when recorded")
    if data.get("redacted"):
        raise NotReconstructable(f"{tag} value contained redacted secrets")
    if tag == "object" and "produced_by" in data and resolve is not None:
        return resolve(data["produced_by"], data)
    if "class" in data and tag in ("list", "tuple", "set", "frozenset", "dict"):
        return _decode_subclass_container(data, tag, resolve, depth)
    handler = _DECODERS.get(tag)
    if handler is None:
        raise NotReconstructable(_SUMMARY_REASONS.get(tag, f"unknown encoded type {tag!r}"))
    return handler(data, resolve, depth)


def reconstruct_error(data: Any, resolve: Any = None) -> str | None:
    """Return why ``data`` cannot be decoded, or ``None`` if it can."""
    try:
        decode(data, resolve)
    except NotReconstructable as exc:
        return str(exc)
    return None


def _decode_float(data: dict[str, Any], resolve: Any = None, depth: int = 0) -> float:
    if data["value"] not in ("nan", "inf", "-inf"):
        raise ValueError(f"unexpected special float {data['value']!r}")
    return float(data["value"])


def _decode_dict(data: dict[str, Any], resolve: Any = None, depth: int = 0) -> dict[Any, Any]:
    result = {}
    for key, item in data["items"]:
        decoded_key = _decode(key, resolve, depth + 1)
        try:
            hash(decoded_key)
        except TypeError as exc:
            raise NotReconstructable(f"dict key is not hashable after decoding: {exc}") from exc
        result[decoded_key] = _decode(item, resolve, depth + 1)
    return result


def _decode_items(data: dict[str, Any], resolve: Any, depth: int) -> list[Any]:
    return [_decode(item, resolve, depth + 1) for item in data["items"]]


def _decode_subclass_container(data: dict[str, Any], tag: str, resolve: Any = None, depth: int = 0) -> Any:
    if data["class"] == "collections.OrderedDict" and tag == "dict":
        return collections.OrderedDict(_decode_dict(data, resolve, depth))
    raise NotReconstructable(f"container subclass {data['class']} is recorded as a summary only")


def _decode_set(data: dict[str, Any], resolve: Any, depth: int, kind: type) -> Any:
    items = _decode_items(data, resolve, depth)
    try:
        return kind(items)
    except TypeError as exc:
        raise NotReconstructable(f"set element is not hashable after decoding: {exc}") from exc


def _decode_clock(data: dict[str, Any], kind: type) -> Any:
    if "tzinfo" in data:
        raise NotReconstructable(f"time zone {data['tzinfo']} was recorded as a fixed offset only")
    value = kind.fromisoformat(data["value"])
    return value.replace(fold=int(data.get("fold", 0)))


def _decode_path(data: dict[str, Any], resolve: Any = None, depth: int = 0) -> pathlib.PurePath:
    classes = {
        "PurePath": pathlib.PurePath,
        "PurePosixPath": pathlib.PurePosixPath,
        "PureWindowsPath": pathlib.PureWindowsPath,
        "Path": pathlib.Path,
        type(pathlib.Path()).__name__: pathlib.Path,
    }
    klass = classes.get(data["class"])
    if klass is None:
        raise NotReconstructable(f"path class {data['class']} is not available on this platform")
    return klass(data["value"])


def _lookup(name: str) -> Any:
    module_name, _, qualname = name.partition(":")
    if not qualname or "<" in qualname:
        raise NotReconstructable(f"{name} is not addressable by name")
    module = sys.modules.get(module_name)
    if module is None:
        raise NotReconstructable(f"module {module_name!r} is not imported; SAMANTA never imports modules while decoding")
    obj: Any = module
    for part in qualname.split("."):
        # Static lookup: never trigger module __getattr__ (PEP 562), which may import
        # submodules, nor descriptors / __getattr__ on classes.
        namespace = vars(obj) if isinstance(obj, types.ModuleType) else None
        if namespace is not None:
            if part not in namespace:
                raise NotReconstructable(f"{name} no longer exists (or is provided lazily)")
            obj = namespace[part]
            continue
        if not isinstance(obj, type):
            raise NotReconstructable(f"{name}: {part!r} is not looked up on a class or module")
        try:
            raw = inspect.getattr_static(obj, part)
        except AttributeError as exc:
            raise NotReconstructable(f"{name} no longer exists") from exc
        obj = raw.__func__ if isinstance(raw, (staticmethod, classmethod)) else raw
    return obj


def _decode_enum(data: dict[str, Any], resolve: Any = None, depth: int = 0) -> enum.Enum:
    # Enum classes are stored as "module.Qualname"; try the longest imported module prefix.
    parts = data["class"].split(".")
    for split in range(len(parts) - 1, 0, -1):
        module_name = ".".join(parts[:split])
        if module_name in sys.modules:
            klass = _lookup(f"{module_name}:{'.'.join(parts[split:])}")
            if not (isinstance(klass, type) and issubclass(klass, enum.Enum)):
                raise NotReconstructable(f"{data['class']} is not an enum class")
            try:
                return klass[data["name"]]
            except KeyError:
                pass
            try:
                return klass(_decode(data["value"], None, 0))  # composite Flag values ("R|W") have no member name
            except (ValueError, TypeError) as exc:
                raise NotReconstructable(f"enum member {data['class']}.{data['name']} not found") from exc
    raise NotReconstructable(f"enum class {data['class']} is not importable without importing modules")


_DECODERS = {
    "float": _decode_float,
    "bytes": lambda d, r, n: base64.b64decode(d["base64"], validate=True),
    "bytearray": lambda d, r, n: bytearray(base64.b64decode(d["base64"], validate=True)),
    "complex": lambda d, r, n: complex(_decode(d["real"], r, n + 1), _decode(d["imag"], r, n + 1)),
    "tuple": lambda d, r, n: tuple(_decode_items(d, r, n)),
    "list": lambda d, r, n: _decode_items(d, r, n),
    "set": lambda d, r, n: _decode_set(d, r, n, set),
    "frozenset": lambda d, r, n: _decode_set(d, r, n, frozenset),
    "dict": _decode_dict,
    "int": lambda d, r, n: int(d["hex"], 16),
    "decimal": lambda d, r, n: decimal.Decimal(d["value"]),
    "datetime": lambda d, r, n: _decode_clock(d, dt.datetime),
    "date": lambda d, r, n: dt.date.fromisoformat(d["value"]),
    "time": lambda d, r, n: _decode_clock(d, dt.time),
    "timedelta": lambda d, r, n: dt.timedelta(days=d["days"], seconds=d["seconds"], microseconds=d["microseconds"]),
    "uuid": lambda d, r, n: uuid.UUID(d["value"]),
    "path": _decode_path,
    "enum": _decode_enum,
    "ref": lambda d, r, n: _lookup(d["name"]),
    "module": lambda d, r, n: _lookup_module(d["name"]),
}

_SUMMARY_REASONS = {
    "object": "objects are recorded as summaries (class, repr, state), not reconstructable values",
    "instance-under-construction": "constructor receivers are not values",
    "exception": "exceptions are recorded as summaries",
    "redacted": "value was redacted because its key looks sensitive",
    "cycle": "value contains a reference cycle",
    "truncated": "value exceeded the maximum recording depth",
}


def _lookup_module(name: str) -> types.ModuleType:
    module = sys.modules.get(name)
    if module is None:
        raise NotReconstructable(f"module {name!r} is not imported")
    return module
