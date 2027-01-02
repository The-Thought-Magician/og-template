"""The signed tokens of Amazon Cognito on this machine: RS256 JWTs, each pool with its own key.

Each user pool and each identity pool has one RSA key, made when the pool is made.
Its private half is kept encrypted (app/cloud/auth.py `box`). Its public half is published as a
JWK in the pool's key set. A token is checked against that key, its key id and its times.
The library does the RSA; this file only puts the bytes in the form JWTs use.
"""

import base64
import json
import secrets
from datetime import datetime
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.cloud.auth import box

# Tokens of a clock a little ahead of ours are not refused, as in app/cloud/tokens.py.
SKEW = 300


class TokenRefused(Exception):
    """The message says why, and never shows the token."""


class PoolKey:
    """A pool's key pair as kept in the database: the sealed private half and the public PEM."""

    def __init__(self, sealed: bytes, public_pem: str, key_id: str) -> None:
        self.sealed = sealed
        self.public_pem = public_pem
        self.key_id = key_id


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:
        raise TokenRefused("The token's contents cannot be read.") from None


def _json(data: dict[str, Any]) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def _read(part: str) -> dict[str, Any]:
    try:
        data: object = json.loads(_unb64(part))
    # A token is read before it is checked, so a deeply nested body must be refused, not crash.
    except (ValueError, RecursionError):
        raise TokenRefused("The token's contents cannot be read.") from None
    if not isinstance(data, dict):
        raise TokenRefused("The token's contents cannot be read.")
    return data


def new_key(server_secret: str) -> PoolKey:
    """A new key pair. The private half is sealed with CLOUD_SECRET before it is returned."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return PoolKey(
        sealed=box(server_secret).encrypt(pem),
        public_pem=public.decode(),
        key_id=secrets.token_urlsafe(16),
    )


def _private(server_secret: str, sealed: bytes) -> rsa.RSAPrivateKey:
    pem = box(server_secret).decrypt(sealed)
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("The stored key is not an RSA key.")
    return key


def sign(server_secret: str, key: PoolKey, claims: dict[str, Any]) -> str:
    """An RS256 JWT with the key id in its header."""
    header = {"alg": "RS256", "kid": key.key_id, "typ": "JWT"}
    signing = f"{_b64(_json(header))}.{_b64(_json(claims))}"
    private = _private(server_secret, key.sealed)
    signature = private.sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing}.{_b64(signature)}"


def verify(key: PoolKey, token: str, now: datetime) -> dict[str, Any]:
    """The claims of a token this key signed, once its signature, key id and times pass."""
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise TokenRefused("The token is not in the form this server gives out.")
    head, body, signature = parts
    header = _read(head)
    if header.get("alg") != "RS256" or header.get("kid") != key.key_id:
        raise TokenRefused("The token was signed with another key.")
    public = serialization.load_pem_public_key(key.public_pem.encode())
    if not isinstance(public, rsa.RSAPublicKey):
        raise ValueError("The stored key is not an RSA key.")
    try:
        public.verify(
            _unb64(signature),
            f"{head}.{body}".encode(),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except InvalidSignature:
        raise TokenRefused("The token's signature does not match.") from None
    claims = _read(body)
    _times(claims, now)
    return claims


def peek(token: str) -> dict[str, Any]:
    """The claims of a token, read but not checked. Only to find which key checks it."""
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenRefused("The token is not in the form this server gives out.")
    return _read(parts[1])


def _times(claims: dict[str, Any], now: datetime) -> None:
    issued, expires = claims.get("iat"), claims.get("exp")
    if not isinstance(issued, int) or not isinstance(expires, int):
        raise TokenRefused("The token has no valid times.")
    if issued > now.timestamp() + SKEW:
        raise TokenRefused("The token is dated in the future.")
    if now.timestamp() >= expires:
        raise TokenRefused("The token has expired. Ask for a new one.")


def _int_b64(value: int) -> str:
    return _b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def jwk(key: PoolKey) -> dict[str, str]:
    """The public key as a JSON Web Key, for a key set."""
    public = serialization.load_pem_public_key(key.public_pem.encode())
    if not isinstance(public, rsa.RSAPublicKey):
        raise ValueError("The stored key is not an RSA key.")
    numbers = public.public_numbers()
    return {
        "alg": "RS256",
        "e": _int_b64(numbers.e),
        "kid": key.key_id,
        "kty": "RSA",
        "n": _int_b64(numbers.n),
        "use": "sig",
    }
