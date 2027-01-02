"""Which project key a request sends: header, query, envelope DSN, and refusals. No network."""

from urllib.parse import urlencode

import pytest
from fastapi import Request

from app.errors import keys
from app.errors.envelope import Malformed

KEY = "0" * 32
OTHER = "f" * 32


def _request(headers: dict[str, str] | None = None, query: dict[str, str] | None = None) -> Request:
    raw_headers = [
        (name.lower().encode(), value.encode()) for name, value in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": raw_headers,
        "query_string": urlencode(query or {}).encode(),
    }
    return Request(scope)


def test_key_from_the_sentry_auth_header() -> None:
    header = f"Sentry sentry_version=7, sentry_key={KEY}, sentry_client=x/1"
    assert keys.one_key(_request({"X-Sentry-Auth": header})) == KEY


def test_key_from_the_query_string() -> None:
    assert keys.one_key(_request(query={"sentry_key": KEY})) == KEY


def test_key_from_the_envelope_dsn() -> None:
    dsn = f"https://{KEY}@errors.example.com/1"
    assert keys.one_key(_request(), dsn) == KEY


def test_same_key_in_two_places_is_accepted() -> None:
    header = f"Sentry sentry_key={KEY}"
    assert keys.one_key(_request({"X-Sentry-Auth": header}, {"sentry_key": KEY})) == KEY


def test_different_keys_in_two_places_are_refused() -> None:
    header = f"Sentry sentry_key={KEY}"
    with pytest.raises(keys.Refused, match="do not match"):
        keys.one_key(_request({"X-Sentry-Auth": header}, {"sentry_key": OTHER}))


def test_no_key_is_refused() -> None:
    with pytest.raises(keys.Refused, match="Send the project key"):
        keys.one_key(_request())


def test_key_that_is_not_32_hex_is_refused() -> None:
    with pytest.raises(keys.Refused, match="not valid"):
        keys.one_key(_request(query={"sentry_key": "short"}))


def test_auth_header_of_another_scheme_has_no_key() -> None:
    assert (
        keys.one_key(_request({"X-Sentry-Auth": f"Bearer sentry_key={KEY}"}, {"sentry_key": KEY}))
        == KEY
    )


def test_dsn_key_reads_the_user_part() -> None:
    assert keys.dsn_key(f"https://{KEY}@host/1") == KEY
    assert keys.dsn_key("https://host/1") is None


def test_envelope_header_dsn_must_be_text() -> None:
    assert keys.envelope_header_dsn({}) is None
    assert keys.envelope_header_dsn({"dsn": "https://x@h/1"}) == "https://x@h/1"
    with pytest.raises(Malformed, match="not text"):
        keys.envelope_header_dsn({"dsn": 5})


def test_sentry_header_with_no_key_gives_no_key() -> None:
    with pytest.raises(keys.Refused, match="Send the project key"):
        keys.one_key(_request({"X-Sentry-Auth": "Sentry sentry_version=7, sentry_client=x/1"}))


def test_a_dsn_that_does_not_parse_has_no_key() -> None:
    assert keys.dsn_key("https://[::1/1") is None
