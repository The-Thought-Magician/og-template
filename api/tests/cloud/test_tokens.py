"""The access tokens: signed by the server, for one cloud, lasting one hour. A token is refused when
it is not in the form the server gives out, when its signature or contents do not hold, when it
is another cloud's, when its times are not valid, when it is dated ahead, and when it has expired.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.cloud import tokens

SECRET = "a test secret of some length"
NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _signed(body: object) -> str:
    """A token whose payload is `body` as JSON, signed as the server signs its own."""
    payload = tokens._encode(json.dumps(body).encode())
    return f"{payload}.{tokens._mac(SECRET, payload)}"


def test_an_issued_token_is_checked_for_its_cloud_and_lasts_one_hour() -> None:
    token = tokens.issue(SECRET, "google", {"key": "k"}, NOW)
    claims = tokens.check(SECRET, token, "google", NOW)
    assert claims == {
        "key": "k",
        "cloud": "google",
        "iat": int(NOW.timestamp()),
        "exp": int(NOW.timestamp()) + 3600,
    }


def test_a_token_of_another_cloud_is_refused() -> None:
    token = tokens.issue(SECRET, "google", {}, NOW)
    with pytest.raises(tokens.TokenError, match="another cloud"):
        tokens.check(SECRET, token, "azure", NOW)


@pytest.mark.parametrize("token", ["nodot", ".signature", "a.b.c"])
def test_a_token_not_in_the_form_the_server_gives_is_refused(token: str) -> None:
    with pytest.raises(tokens.TokenError, match="not in the form"):
        tokens.check(SECRET, token, "google", NOW)


def test_a_token_signed_with_another_secret_is_refused() -> None:
    token = tokens.issue("another secret of some length", "google", {}, NOW)
    with pytest.raises(tokens.TokenError, match="signature does not match"):
        tokens.check(SECRET, token, "google", NOW)


def test_a_signed_payload_that_is_not_json_is_refused() -> None:
    payload = tokens._encode(b"not json")
    token = f"{payload}.{tokens._mac(SECRET, payload)}"
    with pytest.raises(tokens.TokenError, match="cannot be read"):
        tokens.check(SECRET, token, "google", NOW)


def test_a_signed_payload_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(tokens.TokenError, match="another cloud"):
        tokens.check(SECRET, _signed(["google"]), "google", NOW)


@pytest.mark.parametrize(
    "times",
    [
        {"iat": "x", "exp": 1},
        {"iat": 1, "exp": 1.5},
        {"exp": 1},
    ],
)
def test_a_token_without_whole_number_times_is_refused(times: dict[str, Any]) -> None:
    with pytest.raises(tokens.TokenError, match="no valid times"):
        tokens.check(SECRET, _signed({"cloud": "google", **times}), "google", NOW)


def test_a_token_dated_ahead_beyond_the_allowance_is_refused() -> None:
    token = tokens.issue(SECRET, "google", {}, NOW + timedelta(seconds=tokens.SKEW + 1))
    with pytest.raises(tokens.TokenError, match="dated in the future"):
        tokens.check(SECRET, token, "google", NOW)


def test_a_token_dated_ahead_within_the_allowance_is_accepted() -> None:
    token = tokens.issue(SECRET, "google", {}, NOW + timedelta(seconds=tokens.SKEW))
    assert tokens.check(SECRET, token, "google", NOW)["cloud"] == "google"


def test_a_token_is_refused_from_the_moment_it_expires() -> None:
    token = tokens.issue(SECRET, "google", {}, NOW)
    assert tokens.check(SECRET, token, "google", NOW + tokens.LIFETIME - timedelta(seconds=1))
    with pytest.raises(tokens.TokenError, match="expired"):
        tokens.check(SECRET, token, "google", NOW + tokens.LIFETIME)
