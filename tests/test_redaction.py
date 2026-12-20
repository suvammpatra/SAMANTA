"""Secret redaction: by name (redact_keys) and by value (redact_values, redact_patterns)."""

from __future__ import annotations

import warnings

import pytest

from samanta.core.recorder import Recorder, redact_command
from samanta.core.serializer import TAG, Encoder, NotReconstructable, SerializerLimits, decode

from conftest import TESTS_DIR

SECRETS = {
    "url password": ("connecting to postgres://admin:hunter2@db.internal:5432/app", "hunter2"),
    "bearer": ("Authorization: Bearer abcdef0123456789xyz", "abcdef0123456789xyz"),
    "basic": ("header Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
    "query token": ("GET /api?access_token=s3cr3tvalue&page=2", "s3cr3tvalue"),
    "key value": ("api_key = 'abc123def456'", "abc123def456"),
    "json pair": ('{"client_secret": "zzz999yyy"}', "zzz999yyy"),
    "aws key": ("key id AKIAIOSFODNN7EXAMPLE in config", "AKIAIOSFODNN7EXAMPLE"),
    "github": ("token ghp_" + "a" * 36, "a" * 36),
    "slack": ("xoxb-1234567890-abcdefghij", "xoxb-1234567890"),
    "jwt": ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U", "dozjgNryP4J3jVmNHl0w5N"),
    "openai style": ("sk-proj-" + "b" * 30, "b" * 30),
    "pem": ("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----", "MIIEow"),
}


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_value_patterns_mask_secrets(name):
    text, secret = SECRETS[name]
    scrubbed = Encoder(SerializerLimits()).scrub(text)
    assert secret not in scrubbed and "[REDACTED]" in scrubbed


@pytest.mark.parametrize(
    "text",
    [
        "tokenizer=bert-base",
        "author=Jane Doe",
        "max_tokens is 512",
        "https://example.com/path?page=2",
        "Version 1.2.3 is out",
        "sha256:" + "0" * 64,
    ],
)
def test_ordinary_text_is_left_alone(text):
    assert Encoder(SerializerLimits()).scrub(text) == text


def test_redacted_strings_are_tagged_and_not_reconstructable():
    encoded = Encoder(SerializerLimits()).encode("dsn postgres://u:pw12345@host/db")
    assert encoded == {TAG: "str", "redacted": True, "value": "dsn postgres://u:[REDACTED]@host/db"}
    with pytest.raises(NotReconstructable):
        decode(encoded)


def test_redact_values_can_be_disabled_and_patterns_added():
    plain = Encoder(SerializerLimits(redact_values=False))
    assert plain.encode("Bearer abcdef0123456789") == "Bearer abcdef0123456789"
    custom = Encoder(SerializerLimits(redact_values=False, redact_patterns=(r"EMP-\d{6}",)))
    assert custom.encode("employee EMP-123456 left") == {TAG: "str", "redacted": True, "value": "employee [REDACTED] left"}


def test_long_strings_are_scrubbed_after_truncation():
    secret_tail = "x" * 95 + " Bearer abcdef0123456789"
    encoded = Encoder(SerializerLimits(max_string=100)).encode(secret_tail)
    assert "abcdef0123456789" not in str(encoded)


@pytest.mark.parametrize(
    "key, sensitive",
    [
        ("password", True), ("Password", True), ("passwords", True), ("api_key", True), ("X-Api-Key", True),
        ("accessToken", True), ("refresh-token", True), ("client_secret", True), ("auth", True),
        ("Set-Cookie", True), (b"Authorization", True),
        ("tokenizer", False), ("author", False), ("max_tokens", False), ("token_count", False),
        ("keyboard", False), ("username", False), (42, False),
    ],
)
def test_key_matching(key, sensitive):
    assert Encoder(SerializerLimits()).is_sensitive_key(key) is sensitive


def test_exceptions_warnings_and_reprs_are_scrubbed(make_package):
    make_package(
        "leaklib",
        {
            "__init__.py": '''
            import warnings

            class Client:
                def __init__(self, dsn):
                    self.dsn = dsn

                def __repr__(self):
                    return f"Client({self.dsn})"

            def connect(dsn):
                warnings.warn(f"insecure connection to {dsn}", UserWarning, stacklevel=2)
                raise ConnectionError(f"cannot reach {dsn}")

            def client(dsn):
                return Client(dsn)
            '''
        },
    )
    import leaklib

    dsn = "postgres://bob:pa55w0rd@db/app"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with Recorder(["leaklib"], project_roots=[TESTS_DIR]) as recorder:
            with pytest.raises(ConnectionError):
                leaklib.connect(dsn)
            leaklib.client(dsn)
    text = str(recorder.tape.to_dict())
    assert "pa55w0rd" not in text
    assert "[REDACTED]" in recorder.tape.calls[0]["outcome"]["exception"]["message"]
    assert "[REDACTED]" in recorder.tape.calls[0]["warnings"][0]["message"]


def test_command_lines_are_redacted():
    encoder = Encoder(SerializerLimits())
    argv = ["deploy.py", "--token", "abc", "--password=hunter2", "--url", "https://u:pw@host/x", "--verbose", "plain"]
    assert redact_command(argv, encoder) == [
        "deploy.py", "--token", "[REDACTED]", "--password=[REDACTED]", "--url", "https://u:[REDACTED]@host/x", "--verbose", "plain",
    ]


def test_header_pairs_are_redacted():
    encoded = Encoder(SerializerLimits()).encode([("Authorization", "Bearer abc"), ("Accept", "json")])
    assert encoded[0][TAG] == "tuple" and encoded[0]["items"] == ["Authorization", {TAG: "redacted"}]
    assert encoded[1] == {TAG: "tuple", "items": ["Accept", "json"]}
