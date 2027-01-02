"""Certificates and their private keys for the Google network calls. A certificate's PEM is kept
in its document; its private key is sealed with CLOUD_SECRET and kept in its own row, so that a
read of the document never shows a key, as Google never shows one. The key and the certificate
are checked to belong together before either is kept."""

from datetime import datetime

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import box, server_secret
from app.cloud.network.google_values import invalid
from app.cloud.network.tables_google import NetworkGoogleResource, NetworkGoogleSealed
from app.config import Settings

MAX_PEM = 64 * 1024
Key = rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey | ed25519.Ed25519PrivateKey


def _fernet(settings: Settings) -> Fernet:
    return box(server_secret(settings))


def check_pair(certificate_pem: str, key_pem: str) -> tuple[x509.Certificate, datetime]:
    """The certificate and its not-after time, when the key is the certificate's own."""
    if len(certificate_pem) > MAX_PEM or len(key_pem) > MAX_PEM:
        raise invalid("The certificate or its key is too large.")
    try:
        certificate = x509.load_pem_x509_certificate(certificate_pem.encode())
    except ValueError:
        raise invalid("The certificate is not a PEM certificate.") from None
    try:
        key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise invalid("The private key is not an unencrypted PEM private key.") from None
    if not isinstance(
        key, (rsa.RSAPrivateKey, ec.EllipticCurvePrivateKey, ed25519.Ed25519PrivateKey)
    ):
        raise invalid("The private key type is not supported here.")
    spki = serialization.PublicFormat.SubjectPublicKeyInfo
    der = serialization.Encoding.DER
    if certificate.public_key().public_bytes(der, spki) != key.public_key().public_bytes(der, spki):
        raise invalid("The private key does not belong to the certificate.")
    return certificate, certificate.not_valid_after_utc


def pem_of(certificate: x509.Certificate) -> str:
    return certificate.public_bytes(serialization.Encoding.PEM).decode()


def leaf_expiry(certificate_pem: str) -> datetime:
    """The not-after time of the first certificate of a PEM text, such as a chain's leaf."""
    try:
        certificate = x509.load_pem_x509_certificate(certificate_pem.encode())
    except ValueError:
        raise invalid("The certificate from the authority is not a PEM certificate.") from None
    return certificate.not_valid_after_utc.replace(tzinfo=None)


async def seal(
    session: AsyncSession, settings: Settings, row: NetworkGoogleResource, key_pem: str
) -> None:
    """Keeps the key of a certificate, sealed, in its own row."""
    token = _fernet(settings).encrypt(key_pem.encode())
    session.add(NetworkGoogleSealed(resource_id=row.id, sealed=token))
    await session.flush()
