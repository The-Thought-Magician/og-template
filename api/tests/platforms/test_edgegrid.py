"""EdgeGrid signing, checked against the steps in Akamai's docs, written out again here by hand."""

import base64
import hashlib
import hmac
from datetime import UTC, datetime, timedelta, timezone

import httpx
import pytest

from app.platforms import edgegrid

WHEN = "20270101T12:00:05+0000"
HOST = "akab-test.luna.akamaiapis.net"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _sign(fields: list[str], signing_key: str) -> str:
    data = "\t".join(fields).encode()
    return _b64(hmac.new(signing_key.encode(), data, hashlib.sha256).digest())


def test_timestamp_is_utc_in_the_documented_form() -> None:
    assert edgegrid.timestamp(datetime(2027, 1, 1, 12, 0, 5, tzinfo=UTC)) == WHEN


def test_timestamp_converts_another_zone_to_utc() -> None:
    zone = timezone(timedelta(hours=5, minutes=30))
    assert edgegrid.timestamp(datetime(2027, 1, 1, 17, 30, 5, tzinfo=zone)) == WHEN


def test_a_naive_time_is_refused_instead_of_guessed() -> None:
    with pytest.raises(ValueError, match="time zone"):
        edgegrid.timestamp(datetime(2027, 1, 1, 12, 0, 5))


def test_nonce_is_random_hex_of_sixteen_bytes() -> None:
    first, second = edgegrid.new_nonce(), edgegrid.new_nonce()
    assert len(first) == 32
    assert set(first) <= set("0123456789abcdef")
    assert first != second


def test_header_signs_the_documented_fields() -> None:
    body = b'{"objects":["https://shop.example.com/a.css"]}'
    request = httpx.Request(
        "POST",
        f"https://{HOST}/ccu/v3/invalidate/url/production",
        content=body,
    )
    value = edgegrid.header(
        request,
        client_token="ct",
        client_secret="cs",
        access_token="at",
        when=WHEN,
        nonce="n1",
    )
    base = f"EG1-HMAC-SHA256 client_token=ct;access_token=at;timestamp={WHEN};nonce=n1;"
    signing_key = _b64(hmac.new(b"cs", WHEN.encode(), hashlib.sha256).digest())
    body_hash = _b64(hashlib.sha256(body).digest())
    fields = [
        "POST",
        "https",
        HOST,
        "/ccu/v3/invalidate/url/production",
        "",
        body_hash,
        base,
    ]
    assert value == base + "signature=" + _sign(fields, signing_key)


def test_a_request_without_a_body_has_an_empty_body_hash() -> None:
    request = httpx.Request("GET", f"https://{HOST}/ccu/v3/invalidate/url/production")
    value = edgegrid.header(
        request,
        client_token="ct",
        client_secret="cs",
        access_token="at",
        when=WHEN,
        nonce="n1",
    )
    base = f"EG1-HMAC-SHA256 client_token=ct;access_token=at;timestamp={WHEN};nonce=n1;"
    signing_key = _b64(hmac.new(b"cs", WHEN.encode(), hashlib.sha256).digest())
    fields = ["GET", "https", HOST, "/ccu/v3/invalidate/url/production", "", "", base]
    assert value == base + "signature=" + _sign(fields, signing_key)


def test_a_changed_query_changes_the_signature() -> None:
    first = httpx.Request("GET", f"https://{HOST}/ccu/v3/status?a=1")
    second = httpx.Request("GET", f"https://{HOST}/ccu/v3/status?a=2")
    kwargs = {
        "client_token": "ct",
        "client_secret": "cs",
        "access_token": "at",
        "when": WHEN,
        "nonce": "n1",
    }
    assert edgegrid.header(first, **kwargs) != edgegrid.header(second, **kwargs)
