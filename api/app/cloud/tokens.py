"""Access tokens for the Google and Azure calls, signed by the server with HMAC-SHA256.

The signing key is derived from CLOUD_SECRET for this purpose alone, so a token never shows
the key that encrypts the values. A token names its cloud, so one cloud's token is refused by
the other, and it lasts one hour.
"""

import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

LIFETIME = timedelta(hours=1)
# A clock a little ahead of ours is not a reason to refuse a token.
SKEW = 300


class TokenError(Exception):
    """The message says why, and never shows the token."""


def _key(server_secret: str) -> bytes:
    derived = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"cloud secrets access token"
    )
    return derived.derive(server_secret.encode())


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(server_secret: str, payload: str) -> str:
    digest = hmac.new(_key(server_secret), payload.encode(), hashlib.sha256).digest()
    return _encode(digest)


def issue(server_secret: str, cloud: str, claims: dict[str, Any], now: datetime) -> str:
    """`claims` names the key and the audience. The cloud, and the times, are added here."""
    body = claims | {
        "cloud": cloud,
        "iat": int(now.timestamp()),
        "exp": int((now + LIFETIME).timestamp()),
    }
    payload = _encode(json.dumps(body, sort_keys=True, separators=(",", ":")).encode())
    return f"{payload}.{_mac(server_secret, payload)}"


def check(server_secret: str, token: str, cloud: str, now: datetime) -> dict[str, Any]:
    payload, dot, mac = token.partition(".")
    if not dot or "." in mac or not payload:
        raise TokenError("The token is not in the form this server gives out.")
    if not hmac.compare_digest(_mac(server_secret, payload).encode(), mac.encode()):
        raise TokenError("The token's signature does not match.")
    try:
        claims: object = json.loads(_decode(payload))
    except ValueError:
        raise TokenError("The token's contents cannot be read.") from None
    if not isinstance(claims, dict) or claims.get("cloud") != cloud:
        raise TokenError("The token was given out for another cloud.")
    issued, expires = claims.get("iat"), claims.get("exp")
    if not isinstance(issued, int) or not isinstance(expires, int):
        raise TokenError("The token has no valid times.")
    if issued > now.timestamp() + SKEW:
        raise TokenError("The token is dated in the future.")
    if now.timestamp() >= expires:
        raise TokenError("The token has expired. Ask for a new one.")
    return claims
