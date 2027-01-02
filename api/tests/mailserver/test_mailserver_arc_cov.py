"""ARC paths the other ARC tests do not reach: a chain whose fields cannot be read (bad instance
number, a repeated field, a missing field, too many instances), a seal that names the wrong
algorithm or instance, a key that is missing, revoked or cannot be read, a seal whose signature is
bad or does not match, a chain where an earlier hop already failed, a DNS error on the newest
message signature, and the refusals when sealing."""

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.mailserver import arc
from app.mailserver.resolver import DnsError
from tests.mailserver.fakes import FakeLookup
from tests.mailserver.test_mailserver_dkim_arc import MESSAGE, NOW, _lookup

NO_FROM = b"To: bob@example.net\r\nSubject: Hi\r\n\r\nHello.\r\n"


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _sealed(key: rsa.RSAPrivateKey, cv: str = "none") -> bytes:
    return arc.seal(MESSAGE, "example.com", "mail", key, "mx.example.com; spf=pass", cv, NOW)


def _chain_headers(count: int) -> bytes:
    """Headers for `count` ARC sets with placeholder values. Only the structure is read here."""
    lines = []
    for number in range(1, count + 1):
        lines.append(f"ARC-Authentication-Results: i={number}; mx; spf=pass\r\n")
        lines.append(
            f"ARC-Message-Signature: i={number}; a=rsa-sha256; d=example.com; s=mail; b=x\r\n"
        )
        lines.append(f"ARC-Seal: i={number}; a=rsa-sha256; cv=none; d=example.com; s=mail; b=x\r\n")
    return "".join(lines).encode("ascii") + MESSAGE


async def test_instance_number_that_is_not_a_number_fails(key: rsa.RSAPrivateKey) -> None:
    sealed = _sealed(key).replace(b"i=1;", b"i=one;")
    outcome = await arc.verify(sealed, _lookup(key), NOW)
    assert outcome == arc.Outcome("fail", "an ARC field has no valid instance number")


async def test_two_seals_for_one_instance_fail(key: rsa.RSAPrivateKey) -> None:
    sealed = _sealed(key)
    duplicate = b"ARC-Seal: i=1; a=rsa-sha256; cv=none; d=example.com; s=mail; t=1; b=x\r\n"
    outcome = await arc.verify(duplicate + sealed, _lookup(key), NOW)
    assert outcome == arc.Outcome("fail", "instance 1 has two arc-seal fields")


async def test_set_with_a_field_left_out_fails(key: rsa.RSAPrivateKey) -> None:
    sealed = _sealed(key)
    start = sealed.index(b"ARC-Message-Signature:")
    end = sealed.index(b"ARC-Authentication-Results:", start)
    outcome = await arc.verify(sealed[:start] + sealed[end:], _lookup(key), NOW)
    assert outcome == arc.Outcome("fail", "instance 1 is missing a field")


async def test_more_than_fifty_instances_fail() -> None:
    outcome = await arc.verify(_chain_headers(51), FakeLookup(), NOW)
    assert outcome == arc.Outcome("fail", "there are more than 50 ARC instances")


async def test_seal_with_a_leading_zero_instance_is_not_valid(key: rsa.RSAPrivateKey) -> None:
    sealed = _sealed(key).replace(b"ARC-Seal: i=1;", b"ARC-Seal: i=01;")
    outcome = await arc.verify(sealed, _lookup(key), NOW)
    assert outcome == arc.Outcome("fail", "the seal of instance 1 is not valid")


async def test_seal_with_an_unknown_algorithm_is_not_valid(key: rsa.RSAPrivateKey) -> None:
    sealed = _sealed(key).replace(b"ARC-Seal: i=1; a=rsa-sha256;", b"ARC-Seal: i=1; a=md5;")
    outcome = await arc.verify(sealed, _lookup(key), NOW)
    assert outcome == arc.Outcome("fail", "the seal of instance 1 is not valid")


async def test_seal_whose_key_is_missing_fails(key: rsa.RSAPrivateKey) -> None:
    outcome = await arc.verify(_sealed(key), FakeLookup(), NOW)
    assert outcome == arc.Outcome("fail", "the key of instance 1 is missing")


async def test_seal_whose_key_is_revoked_fails(key: rsa.RSAPrivateKey) -> None:
    lookup = FakeLookup(txt={"mail._domainkey.example.com": ["v=DKIM1; k=rsa; p="]})
    outcome = await arc.verify(_sealed(key), lookup, NOW)
    assert outcome == arc.Outcome("fail", "the key of instance 1 is missing")


async def test_seal_whose_key_cannot_be_read_is_temperror(key: rsa.RSAPrivateKey) -> None:
    class BrokenLookup(FakeLookup):
        async def txt(self, name: str) -> list[str]:
            raise DnsError("the resolver timed out")

    outcome = await arc.verify(_sealed(key), BrokenLookup(), NOW)
    assert outcome == arc.Outcome("temperror", "the key of instance 1 could not be read")


async def test_seal_with_a_bad_signature_value_fails(key: rsa.RSAPrivateKey) -> None:
    sealed = _sealed(key).replace(b"t=%d; b=" % NOW, b"t=%d; b=!!!!" % NOW)
    outcome = await arc.verify(sealed, _lookup(key), NOW)
    assert outcome == arc.Outcome("fail", "the seal of instance 1 has a bad key or value")


async def test_seal_over_changed_authentication_results_fails(key: rsa.RSAPrivateKey) -> None:
    sealed = _sealed(key).replace(b"spf=pass", b"spf=fail", 1)
    outcome = await arc.verify(sealed, _lookup(key), NOW)
    assert outcome == arc.Outcome("fail", "the seal of instance 1 does not match")


async def test_hop_that_saw_a_failed_chain_fails(key: rsa.RSAPrivateKey) -> None:
    outcome = await arc.verify(_sealed(key, cv="fail"), _lookup(key), NOW)
    assert outcome == arc.Outcome("fail", "instance 1 says the chain had already failed")


async def test_newest_message_signature_with_unreadable_key_is_temperror(
    key: rsa.RSAPrivateKey,
) -> None:
    class SecondReadBroken(FakeLookup):
        """The seal's key reads fine; the message signature's key read fails."""

        def __init__(self) -> None:
            super().__init__(txt=_lookup(key).texts)
            self.reads = 0

        async def txt(self, name: str) -> list[str]:
            self.reads += 1
            if self.reads == 2:
                raise DnsError("the resolver timed out")
            return await super().txt(name)

    outcome = await arc.verify(_sealed(key), SecondReadBroken(), NOW)
    assert outcome == arc.Outcome("temperror", "the key record could not be read")


async def test_newest_message_signature_that_fails_is_reported(key: rsa.RSAPrivateKey) -> None:
    tampered = _sealed(key).replace(b"Hello there.", b"Other.")
    outcome = await arc.verify(tampered, _lookup(key), NOW)
    assert outcome == arc.Outcome(
        "fail", "the newest message signature: the body hash does not match"
    )


def test_seal_refuses_a_chain_that_is_full(key: rsa.RSAPrivateKey) -> None:
    with pytest.raises(ValueError, match="the chain is full"):
        arc.seal(_chain_headers(50), "example.com", "mail", key, "x", "none", NOW)


def test_seal_refuses_a_message_without_from(key: rsa.RSAPrivateKey) -> None:
    with pytest.raises(ValueError, match="without From"):
        arc.seal(NO_FROM, "example.com", "mail", key, "x", "none", NOW)


def test_collect_reads_a_chain_of_hand_made_fields() -> None:
    sets = arc.collect(arc.message.fields(_chain_headers(2)))
    assert sorted(sets) == [1, 2]
    assert sorted(sets[2]) == ["aar", "ams", "as"]
