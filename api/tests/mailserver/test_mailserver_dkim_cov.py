"""DKIM paths the other DKIM tests do not reach: a signature that names a header the message lacks,
a message without From that cannot be signed, Ed25519 keys, RSA keys that are too small or not RSA,
and each refusal a checked signature can get (wrong key type, unknown algorithm or canonicalisation,
From not signed, expired, bad values, a DNS error, a revoked key, an unusable key, too many
signatures)."""

import base64
import hashlib

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from app.mailserver import dkim, message
from app.mailserver.resolver import DnsError
from tests.mailserver.fakes import FakeLookup
from tests.mailserver.test_mailserver_dkim_arc import MESSAGE, NOW, _lookup

NO_FROM = b"To: bob@example.net\r\nSubject: Hi\r\n\r\nHello.\r\n"


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class BrokenLookup(FakeLookup):
    async def txt(self, name: str) -> list[str]:
        raise DnsError("the resolver timed out")


def _public_text(key: rsa.RSAPrivateKey) -> str:
    der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return base64.b64encode(der).decode("ascii")


def _sign_ed25519(raw: bytes, key: ed25519.Ed25519PrivateKey) -> bytes:
    """A DKIM-Signature with Ed25519-SHA256 over From, To and Subject (RFC 8463)."""
    _, body = message.split(raw)
    body_hash = base64.b64encode(hashlib.sha256(message.relaxed_body(body)).digest()).decode()
    names = ["from", "to", "subject"]
    template = (
        f"v=1; a=ed25519-sha256; c=relaxed/relaxed; d=example.com; s=ed; t={NOW}; "
        f"h={':'.join(names)}; bh={body_hash}; b="
    )
    unsigned = message.Field("dkim-signature", b"DKIM-Signature: " + template.encode("ascii"))
    data = dkim.header_input(raw, names, "relaxed") + message.relaxed_field(unsigned).rstrip(
        b"\r\n"
    )
    signature = base64.b64encode(key.sign(data)).decode("ascii")
    return message.prepend(raw, f"DKIM-Signature: {template}{signature}\r\n".encode("ascii"))


def _ed_lookup(key: ed25519.Ed25519PrivateKey) -> FakeLookup:
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    record = f"v=DKIM1; k=ed25519; p={base64.b64encode(public).decode('ascii')}"
    return FakeLookup(txt={"ed._domainkey.example.com": [record]})


def test_header_input_adds_an_empty_field_for_a_missing_name_in_simple_form() -> None:
    assert dkim.header_input(MESSAGE, ["x-absent"], "simple") == b""


def test_header_input_adds_the_name_for_a_missing_name_in_relaxed_form() -> None:
    assert dkim.header_input(MESSAGE, ["x-absent"], "relaxed") == b"x-absent:\r\n"


def test_sign_refuses_a_message_without_from(key: rsa.RSAPrivateKey) -> None:
    with pytest.raises(ValueError, match="without From"):
        dkim.sign(NO_FROM, "example.com", "mail", key, NOW)


async def test_ed25519_signed_message_passes() -> None:
    private = ed25519.Ed25519PrivateKey.generate()
    signed = _sign_ed25519(MESSAGE, private)
    outcomes = await dkim.verify(signed, _ed_lookup(private), NOW)
    assert [outcome.status for outcome in outcomes] == ["pass"]


async def test_ed25519_signature_over_other_data_fails() -> None:
    private = ed25519.Ed25519PrivateKey.generate()
    signed = _sign_ed25519(MESSAGE, private)
    tampered = signed.replace(b"Subject: Hello", b"Subject: Pay")
    outcomes = await dkim.verify(tampered, _ed_lookup(private), NOW)
    assert outcomes[0].status == "fail"
    assert outcomes[0].reason == "the signature does not match"


async def test_rsa_key_below_the_minimum_size_is_permerror(
    key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dkim, "MIN_RSA_BITS", 4096)
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(signed, _lookup(key), NOW)
    assert outcomes[0].status == "permerror"
    assert outcomes[0].reason == "the key record is not usable"


async def test_rsa_record_holding_an_ed25519_key_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    other = (
        ed25519.Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    record = f"v=DKIM1; k=rsa; p={base64.b64encode(other).decode('ascii')}"
    lookup = FakeLookup(txt={"mail._domainkey.example.com": [record]})
    outcomes = await dkim.verify(signed, lookup, NOW)
    assert outcomes[0].status == "permerror"


async def test_key_type_that_does_not_match_the_algorithm_is_permerror(
    key: rsa.RSAPrivateKey,
) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    record = f"v=DKIM1; k=ed25519; p={_public_text(key)}"
    lookup = FakeLookup(txt={"mail._domainkey.example.com": [record]})
    outcomes = await dkim.verify(signed, lookup, NOW)
    assert outcomes[0].status == "permerror"
    assert outcomes[0].reason == "the key record is not usable"


async def test_signature_with_another_version_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(signed.replace(b"v=1;", b"v=2;", 1), _lookup(key), NOW)
    assert outcomes[0].status == "permerror"
    assert outcomes[0].reason == "the signature lacks v, d or s"


async def test_unknown_algorithm_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(
        signed.replace(b"a=rsa-sha256", b"a=md5-sha1", 1), _lookup(key), NOW
    )
    assert outcomes[0].reason == "the algorithm is not supported"


async def test_unknown_canonicalisation_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(
        signed.replace(b"c=relaxed/relaxed", b"c=loose/relaxed", 1), _lookup(key), NOW
    )
    assert outcomes[0].reason == "the canonicalisation is not known"


async def test_signature_that_does_not_sign_from_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(signed.replace(b"h=from:", b"h=to:", 1), _lookup(key), NOW)
    assert outcomes[0].reason == "From is not signed"


async def test_expired_signature_fails(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    expired = signed.replace(b"t=%d;" % NOW, b"t=%d; x=%d;" % (NOW, NOW - 1), 1)
    outcomes = await dkim.verify(expired, _lookup(key), NOW)
    assert outcomes[0].status == "fail"
    assert outcomes[0].reason == "the signature has expired"


async def test_expiry_that_is_not_a_number_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(
        signed.replace(b"t=%d;" % NOW, b"t=%d; x=soon;" % NOW, 1), _lookup(key), NOW
    )
    assert outcomes[0].status == "permerror"
    assert "not base64" in outcomes[0].reason


async def test_body_hash_that_is_not_base64_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    start = signed.index(b"bh=") + 3
    end = signed.index(b";", start)
    broken = signed[:start] + b"!!!!" + signed[end:]
    outcomes = await dkim.verify(broken, _lookup(key), NOW)
    assert outcomes[0].status == "permerror"


async def test_key_record_that_cannot_be_read_is_temperror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(signed, BrokenLookup(), NOW)
    assert outcomes[0].status == "temperror"
    assert outcomes[0].reason == "the key record could not be read"


async def test_revoked_key_record_fails(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    lookup = FakeLookup(txt={"mail._domainkey.example.com": ["v=DKIM1; k=rsa; p="]})
    outcomes = await dkim.verify(signed, lookup, NOW)
    assert outcomes[0].status == "fail"
    assert outcomes[0].reason == "the key is revoked"


async def test_key_record_with_a_bad_key_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    lookup = FakeLookup(txt={"mail._domainkey.example.com": ["v=DKIM1; k=rsa; p=!!!!"]})
    outcomes = await dkim.verify(signed, lookup, NOW)
    assert outcomes[0].status == "permerror"
    assert outcomes[0].reason == "the key record is not usable"


async def test_more_than_ten_signatures_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    many = signed
    for _ in range(dkim.MAX_SIGNATURES):
        many = dkim.sign(many, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(many, _lookup(key), NOW)
    assert [outcome.status for outcome in outcomes] == ["permerror"]
    assert outcomes[0].reason == "too many DKIM signatures"


async def test_signature_that_repeats_a_tag_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    outcomes = await dkim.verify(signed.replace(b"v=1;", b"v=1; v=1;", 1), _lookup(key), NOW)
    assert outcomes[0].status == "permerror"
    assert outcomes[0].reason == "the tag v is repeated"


async def test_key_record_that_repeats_a_tag_is_permerror(key: rsa.RSAPrivateKey) -> None:
    signed = dkim.sign(MESSAGE, "example.com", "mail", key, NOW)
    record = f"v=DKIM1; k=rsa; k=rsa; p={_public_text(key)}"
    lookup = FakeLookup(txt={"mail._domainkey.example.com": [record]})
    outcomes = await dkim.verify(signed, lookup, NOW)
    assert outcomes[0].status == "permerror"
    assert outcomes[0].reason == "the key record is missing or repeated"
