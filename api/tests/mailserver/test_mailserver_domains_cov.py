"""DKIM keys of a mail domain (app/mailserver/domains.py): the Fernet cipher from the key secret
refuses a missing or broken secret; a key is stored encrypted and opened again only with the same
secret; a key is made once and never replaced; a domain with no key cannot sign; and the DNS records
leave out the DKIM record while there is no public key."""

import base64
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.mailserver import domains
from app.mailserver.tables_mail import MailDomain

NOW = datetime(2027, 1, 1, tzinfo=UTC)


class FlushSession:
    def __init__(self) -> None:
        self.flushes = 0

    async def flush(self) -> None:
        self.flushes += 1


def _domain() -> MailDomain:
    """A domain with no DKIM key yet, as an added domain is."""
    fields = {
        "domain": "example.com",
        "dkim_selector": "mail",
        "dkim_private": None,
        "dkim_public": None,
    }
    return cast(MailDomain, SimpleNamespace(**fields))


def test_no_secret_means_no_key_can_be_kept() -> None:
    with pytest.raises(domains.DomainError, match="MAILSERVER_KEY_SECRET is not set"):
        domains.cipher(None)
    with pytest.raises(domains.DomainError, match="MAILSERVER_KEY_SECRET is not set"):
        domains.cipher("")


@pytest.mark.parametrize("secret", ["not-a-fernet-key", "clé-non-ascii-ünïcode"])
def test_a_broken_secret_is_refused_as_not_a_fernet_key(secret: str) -> None:
    with pytest.raises(domains.DomainError, match="not a valid Fernet key"):
        domains.cipher(secret)


def test_a_valid_secret_makes_a_cipher_that_round_trips() -> None:
    secret = Fernet.generate_key().decode("ascii")
    token = domains.cipher(secret).encrypt(b"text")
    assert Fernet(secret.encode("ascii")).decrypt(token) == b"text"


def test_the_public_value_is_the_base64_of_the_public_key_der() -> None:
    key = domains.make_key()
    value = domains.public_value(key)
    der = base64.b64decode(value)
    loaded = serialization.load_der_public_key(der)
    assert cast(rsa.RSAPublicKey, loaded).public_numbers() == key.public_key().public_numbers()


def test_a_stored_key_opens_again_with_the_same_secret_only() -> None:
    fernet = domains.cipher(Fernet.generate_key().decode("ascii"))
    key = domains.make_key()
    blob = domains.encrypt_key(key, fernet)
    assert b"PRIVATE KEY" not in blob
    opened = domains.decrypt_key(blob, fernet)
    assert opened.private_numbers() == key.private_numbers()
    other = domains.cipher(Fernet.generate_key().decode("ascii"))
    with pytest.raises(domains.DomainError, match="cannot be opened"):
        domains.decrypt_key(blob, other)


def test_a_stored_key_that_is_not_rsa_is_refused() -> None:
    fernet = domains.cipher(Fernet.generate_key().decode("ascii"))
    ec_key = ec.generate_private_key(ec.SECP256R1())
    pem = ec_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with pytest.raises(domains.DomainError, match="not an RSA key"):
        domains.decrypt_key(fernet.encrypt(pem), fernet)


async def test_a_domain_without_a_key_gets_one_made_and_stored_encrypted() -> None:
    secret = Fernet.generate_key().decode("ascii")
    session = FlushSession()
    row = _domain()
    result = await domains.ensure_key(cast(Any, session), row, secret)
    assert result is row
    assert row.dkim_private is not None and b"PRIVATE KEY" not in row.dkim_private
    assert row.dkim_public is not None
    assert session.flushes == 1
    selector, key = domains.signing_key(row, secret)
    assert selector == "mail"
    assert domains.public_value(key) == row.dkim_public


async def test_a_domain_that_has_a_key_keeps_it() -> None:
    secret = Fernet.generate_key().decode("ascii")
    session = FlushSession()
    row = _domain()
    await domains.ensure_key(cast(Any, session), row, secret)
    stored, public = row.dkim_private, row.dkim_public
    await domains.ensure_key(cast(Any, session), row, secret)
    assert (row.dkim_private, row.dkim_public) == (stored, public)
    assert session.flushes == 1


async def test_a_key_is_not_made_without_a_secret_to_keep_it() -> None:
    session = FlushSession()
    row = _domain()
    with pytest.raises(domains.DomainError, match="MAILSERVER_KEY_SECRET is not set"):
        await domains.ensure_key(cast(Any, session), row, None)
    assert row.dkim_private is None
    assert session.flushes == 0


def test_a_domain_with_no_key_cannot_sign() -> None:
    with pytest.raises(domains.DomainError, match="has no DKIM key yet"):
        domains.signing_key(_domain(), Fernet.generate_key().decode("ascii"))


def test_the_dns_records_leave_out_the_dkim_record_while_there_is_no_public_key() -> None:
    records = domains.expected_records("mx.example.com", "example.com", "mail", None, NOW)
    assert not any("_domainkey" in name for name in records)
    assert records["@ MX"] == ["10 mx.example.com."]
