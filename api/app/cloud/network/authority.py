"""Our own certificate authority: one root, made on first use, and the certificates it signs.

`issue(session, names, days)` returns the certificate for the names, and its chain, both as PEM
text. The certificate is for server authentication and lists the names as its alternative names.
Its key is made and not kept: no listener of this server serves TLS yet, so nothing could use it.

The root's key is kept encrypted with CLOUD_SECRET, through auth.box. The server gives the secret
to this module at start with `use_secret`, because a call here has no settings. When an ACME
address is set (settings_acme.py), `issue_keyed` asks that server instead, and our root is not
used; every caller of this module takes that path without a change.
"""

import datetime as dt
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.network import acme_account
from app.cloud.network.settings_acme import acme_settings
from app.cloud.network.tables_azure import AzureAuthority

ROOT_ID = "root"
ROOT_DAYS = 3650
LEAF_MAX_DAYS = 397
KEY_BITS = 2048
ROOT_NAME = "Local network authority"
PEM = serialization.Encoding.PEM
_secret: str | None = None


def use_secret(secret: str) -> None:
    """Gives the module CLOUD_SECRET, which encrypts the root's key. The server calls this once."""
    global _secret
    _secret = secret


def _box() -> Any:
    if _secret is None:
        raise RuntimeError("The certificate authority has no secret yet; the server sets it.")
    return auth.box(_secret)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _root_cert(key: rsa.RSAPrivateKey) -> x509.Certificate:
    """The self-signed root: a certificate authority that may sign end entities only."""
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ROOT_NAME)])
    now = _now()
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=ROOT_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )


async def _root(session: AsyncSession) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    """The root's certificate and key. The first call makes them and stores them encrypted."""
    row = await session.get(AzureAuthority, ROOT_ID)
    if row is None:
        key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
        cert = _root_cert(key)
        pem = key.private_bytes(
            PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        # A call that finds no root makes one; a parallel call may insert it first, and then
        # this insert does nothing, so the root is read again below and never duplicated.
        await session.execute(
            pg_insert(AzureAuthority)
            .values(
                id=ROOT_ID,
                cert_pem=cert.public_bytes(PEM).decode(),
                key_enc=_box().encrypt(pem),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )
        row = (
            await session.execute(
                select(AzureAuthority)
                .where(AzureAuthority.id == ROOT_ID)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
    cert = x509.load_pem_x509_certificate(row.cert_pem.encode())
    loaded = serialization.load_pem_private_key(_box().decrypt(row.key_enc), password=None)
    if not isinstance(loaded, rsa.RSAPrivateKey):
        raise RuntimeError("The stored authority key is not an RSA key.")
    return cert, loaded


async def issue(session: AsyncSession, names: list[str], days: int) -> tuple[str, str]:
    """A certificate for the names, for `days` days, and the chain of the root, as PEM text. The
    key is not returned: the Amazon, Google and Azure parts keep none. Raises ValueError for no
    names or a lifetime longer than the longest we make."""
    cert_pem, _key_pem, chain_pem = await issue_keyed(session, names, days)
    return cert_pem, chain_pem


async def issue_keyed(session: AsyncSession, names: list[str], days: int) -> tuple[str, str, str]:
    """As `issue`, and the private key of the certificate too, as PEM text, for the one part that
    returns keys (Oracle). The triple is (certificate, key, chain)."""
    if not names or not 1 <= days <= LEAF_MAX_DAYS:
        raise ValueError(f"A certificate needs names and 1 to {LEAF_MAX_DAYS} days.")
    settings = acme_settings()
    if settings.network_acme_directory:
        # The ACME server lists its own lifetime, so `days` is only checked, as for our root.
        return await acme_account.issue_keyed(session, _box(), settings, names)
    root, root_key = await _root(session)
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
        .issuer_name(root.subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name) for name in names]), critical=False
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(root_key, hashes.SHA256())
    )
    key_pem = leaf_key.private_bytes(
        PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return cert.public_bytes(PEM).decode(), key_pem.decode(), root.public_bytes(PEM).decode()
