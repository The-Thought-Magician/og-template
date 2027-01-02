"""The server's own signing keys, for signed pushes: one RSA key per name, made once and kept
encrypted with CLOUD_SECRET. The private key is never shown. The certificate and the public
key are public, so they are served as they are."""

import base64
import datetime as dt
import secrets
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import box, public_key_pem, server_secret
from app.config import Settings
from app.models import CloudKey

# A signing key's row is kept apart from the access keys: no sign-in accepts its cloud name.
KIND = "signing"
LIFETIME = dt.timedelta(days=3650)


def _row_id(name: str) -> str:
    return f"{KIND}:{name}"


async def _row(session: AsyncSession, settings: Settings, name: str) -> CloudKey:
    """The row of this signing key, made the first time it is asked for."""
    key_id = _row_id(name)
    row = await session.get(CloudKey, key_id)
    if row is not None:
        return row
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    row = CloudKey(
        id=key_id,
        cloud=KIND,
        secret=box(server_secret(settings)).encrypt(pem),
        public_key=public_key_pem(private),
        settings={},
    )
    session.add(row)
    # Flushed now, so a second look in the same transaction finds the row and makes no other.
    await session.flush()
    return row


def _private(row: CloudKey, settings: Settings) -> rsa.RSAPrivateKey:
    assert row.secret is not None
    pem = box(server_secret(settings)).decrypt(row.secret)
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("The signing key is not an RSA key.")
    return key


async def private_key(session: AsyncSession, settings: Settings, name: str) -> rsa.RSAPrivateKey:
    return _private(await _row(session, settings, name), settings)


async def certificate_pem(
    session: AsyncSession, settings: Settings, name: str, subject: str
) -> str:
    """A self-signed certificate for the signing key, made once and kept in its row."""
    row = await _row(session, settings, name)
    if "certificate" not in row.settings:
        private = _private(row, settings)
        now = dt.datetime.now(dt.UTC)
        issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)])
        certificate = (
            x509.CertificateBuilder()
            .subject_name(issuer)
            .issuer_name(issuer)
            .public_key(private.public_key())
            .serial_number(secrets.randbits(63))
            .not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + LIFETIME)
            .sign(private, hashes.SHA256())
        )
        pem = certificate.public_bytes(serialization.Encoding.PEM).decode()
        row.settings = {**row.settings, "certificate": pem}
    return str(row.settings["certificate"])


def sign_rsa(key: rsa.RSAPrivateKey, data: bytes, algorithm: str) -> bytes:
    """RSA with PKCS #1 v1.5, as SNS, Oracle and Google's JWTs use it. `algorithm` is sha1 or
    sha256; sha1 is for the older SNS signature only."""
    if algorithm not in ("sha1", "sha256"):
        raise ValueError("The algorithm is not one of sha1 and sha256.")
    hashing: hashes.HashAlgorithm = hashes.SHA1() if algorithm == "sha1" else hashes.SHA256()
    return key.sign(data, padding.PKCS1v15(), hashing)


def jwk(key: rsa.RSAPublicKey, kid: str) -> dict[str, Any]:
    """The public key as a JSON Web Key, for the address that serves the keys of our tokens."""

    def encode(number: int) -> str:
        size = (number.bit_length() + 7) // 8
        return base64.urlsafe_b64encode(number.to_bytes(size, "big")).rstrip(b"=").decode()

    numbers = key.public_numbers()
    return {
        "kty": "RSA",
        "alg": "RS256",
        "use": "sig",
        "kid": kid,
        "n": encode(numbers.n),
        "e": encode(numbers.e),
    }
