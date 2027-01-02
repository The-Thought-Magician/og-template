"""DKIM signing and checking, and ARC sealing and checking, with a key made in the test."""

import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.mailserver import arc, dkim
from tests.mailserver.fakes import FakeLookup

NOW = 1798761600
MESSAGE = (
    b"From: Ann <ann@example.com>\r\n"
    b"To: bob@example.net\r\n"
    b"Subject: Hello\r\n"
    b"Date: Fri, 01 Jan 2027 00:00:00 +0000\r\n"
    b"Message-ID: <1@example.com>\r\n"
    b"\r\n"
    b"Hello there.\r\n"
)


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _lookup(
    key: rsa.RSAPrivateKey, selector: str = "mail", domain: str = "example.com"
) -> FakeLookup:
    der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    public = base64.b64encode(der).decode("ascii")
    return FakeLookup(txt={f"{selector}._domainkey.{domain}": [f"v=DKIM1; k=rsa; p={public}"]})


async def test_signed_message_passes(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(signed, _lookup(key), NOW)
    assert [outcome.status for outcome in outcomes] == ["pass"]
    assert outcomes[0].domain == "example.com"


async def test_changed_body_fails(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    tampered = signed.replace(b"Hello there.", b"Send money now.")
    outcomes = await dkim.verify(tampered, _lookup(key), NOW)
    assert outcomes[0].status == "fail"


async def test_changed_header_fails(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    tampered = signed.replace(b"Subject: Hello", b"Subject: Pay")
    outcomes = await dkim.verify(tampered, _lookup(key), NOW)
    assert outcomes[0].status == "fail"


async def test_no_signature_is_none(key: rsa.RSAPrivateKey) -> None:
    outcomes = await dkim.verify(MESSAGE, _lookup(key), NOW)
    assert outcomes[0].status == "none"


async def test_body_length_limit_is_refused(key: rsa.RSAPrivateKey) -> None:
    bad = (
        b"DKIM-Signature: v=1; a=rsa-sha256; d=example.com; s=mail; h=from; bh=x; b=y; l=5\r\n"
        + MESSAGE
    )
    outcomes = await dkim.verify(bad, _lookup(key), NOW)
    assert outcomes[0].status == "permerror"


async def test_missing_key_record_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(signed, FakeLookup(), NOW)
    assert outcomes[0].status == "permerror"


async def test_arc_seal_then_verify_passes(key: rsa.RSAPrivateKey) -> None:
    sealed = arc.seal(MESSAGE, "example.com", "mail", key, "mx.example.com; spf=pass", "none", NOW)
    outcome = await arc.verify(sealed, _lookup(key), NOW)
    assert outcome.status == "pass"


async def test_arc_two_hops_pass(key: rsa.RSAPrivateKey) -> None:
    first = arc.seal(MESSAGE, "example.com", "mail", key, "mx.example.com; spf=pass", "none", NOW)
    second = arc.seal(first, "example.com", "mail", key, "mx.example.com; dkim=pass", "pass", NOW)
    outcome = await arc.verify(second, _lookup(key), NOW)
    assert outcome.status == "pass"


async def test_arc_tampered_body_fails(key: rsa.RSAPrivateKey) -> None:
    sealed = arc.seal(MESSAGE, "example.com", "mail", key, "mx.example.com; spf=pass", "none", NOW)
    outcome = await arc.verify(sealed.replace(b"Hello there.", b"Other."), _lookup(key), NOW)
    assert outcome.status == "fail"


async def test_arc_none_without_fields(key: rsa.RSAPrivateKey) -> None:
    outcome = await arc.verify(MESSAGE, _lookup(key), NOW)
    assert outcome.status == "none"


async def test_arc_gap_in_instances_fails(key: rsa.RSAPrivateKey) -> None:
    sealed = arc.seal(MESSAGE, "example.com", "mail", key, "mx.example.com; spf=pass", "none", NOW)
    sets = arc.collect(arc.message.fields(sealed))
    assert sorted(sets) == [1]
    outcome = await arc.verify(sealed.replace(b"i=1;", b"i=3;"), _lookup(key), NOW)
    assert outcome.status == "fail"


def test_arc_seal_refuses_a_bad_cv(key: rsa.RSAPrivateKey) -> None:
    with pytest.raises(ValueError):
        arc.seal(MESSAGE, "example.com", "mail", key, "x", "maybe", NOW)
