"""DKIM keys of the domains we serve, and the DNS records a domain needs for this server.

A DKIM private key is stored encrypted with a Fernet key from MAILSERVER_KEY_SECRET. Without that
setting no key can be made, and `DomainError` says so. Keys are 2048-bit RSA. The DNS records
returned by `expected_records` are what the owner should publish; the DNS step that changes the
zone is a separate part (not in this file), and it never runs without `--yes`.
"""

import asyncio
import base64
from datetime import UTC, datetime

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver.tables_mail import MailDomain

KEY_BITS = 2048


class DomainError(Exception):
    """The key cannot be made or read. The text is a plain sentence for the owner."""


def cipher(secret: str | None) -> Fernet:
    if not secret:
        raise DomainError("MAILSERVER_KEY_SECRET is not set, so no DKIM key can be kept")
    try:
        return Fernet(secret.encode("ascii"))
    except (ValueError, UnicodeError) as error:
        raise DomainError("MAILSERVER_KEY_SECRET is not a valid Fernet key") from error


def make_key() -> rsa.RSAPrivateKey:
    """Blocking, about a second on a small machine. Run it in a thread from async code."""
    return rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)


def public_value(key: rsa.RSAPrivateKey) -> str:
    """The p= value of the DKIM record: base64 of the DER public key."""
    der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return base64.b64encode(der).decode("ascii")


def encrypt_key(key: rsa.RSAPrivateKey, fernet: Fernet) -> bytes:
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return fernet.encrypt(pem)


def decrypt_key(blob: bytes, fernet: Fernet) -> rsa.RSAPrivateKey:
    try:
        pem = fernet.decrypt(blob)
    except InvalidToken as error:
        raise DomainError("the DKIM key cannot be opened with MAILSERVER_KEY_SECRET") from error
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise DomainError("the stored DKIM key is not an RSA key")
    return key


async def ensure_key(session: AsyncSession, domain: MailDomain, secret: str | None) -> MailDomain:
    """Make the domain's DKIM key if it has none. An existing key is never replaced here."""
    if domain.dkim_private is not None:
        return domain
    fernet = cipher(secret)
    key = await asyncio.to_thread(make_key)
    domain.dkim_private = encrypt_key(key, fernet)
    domain.dkim_public = public_value(key)
    await session.flush()
    return domain


def signing_key(domain: MailDomain, secret: str | None) -> tuple[str, rsa.RSAPrivateKey]:
    """The selector and the private key to sign with. Raises DomainError when there is none."""
    if domain.dkim_private is None:
        raise DomainError("this domain has no DKIM key yet")
    return domain.dkim_selector, decrypt_key(domain.dkim_private, cipher(secret))


def sts_id(now: datetime) -> str:
    """An MTA-STS policy id. It changes each time the policy text changes."""
    return now.astimezone(UTC).strftime("%Y%m%d%H%M%S")


def expected_records(
    hostname: str,
    domain: str,
    selector: str,
    public: str | None,
    now: datetime,
) -> dict[str, list[str]]:
    """The records the domain should publish, keyed by the name under the domain.

    These are defaults that the owner can change. The SPF record lists only the MX hosts, and a
    domain that sends through another service must add that service to it.
    """
    records: dict[str, list[str]] = {
        "@ MX": [f"10 {hostname}."],
        "@ TXT": ["v=spf1 mx -all"],
        "_dmarc TXT": [f"v=DMARC1; p=none; rua=mailto:postmaster@{domain}"],
        "_mta-sts TXT": [f"v=STSv1; id={sts_id(now)}"],
        "_smtp._tls TXT": [f"v=TLSRPTv1; rua=mailto:postmaster@{domain}"],
    }
    if public:
        records[f"{selector}._domainkey TXT"] = [f"v=DKIM1; k=rsa; p={public}"]
    return records
