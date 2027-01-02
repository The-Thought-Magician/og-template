"""Akamai's EdgeGrid signing: an Authorization header that signs the method, host, path and body.

Written once, for every Akamai platform. Steps from the docs, with the source:
https://techdocs.akamai.com/developer/docs/authenticate-with-edgegrid
"""

import base64
import hashlib
import hmac
import secrets
from datetime import UTC, datetime

import httpx

ALGORITHM = "EG1-HMAC-SHA256"


def timestamp(now: datetime) -> str:
    """UTC, in the form the docs give: yyyyMMddTHH:mm:ss+0000."""
    # A naive time would be read as this machine's zone, and Akamai rejects a clock that is off.
    if now.tzinfo is None:
        raise ValueError("The time must say its time zone.")
    return now.astimezone(UTC).strftime("%Y%m%dT%H:%M:%S+0000")


def new_nonce() -> str:
    """Random per request, so that a captured request cannot be sent again."""
    return secrets.token_hex(16)


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _body_hash(body: bytes) -> str:
    # The docs leave the hash empty when the request has no body, such as a GET.
    return _b64(hashlib.sha256(body).digest()) if body else ""


def header(
    request: httpx.Request,
    *,
    client_token: str,
    client_secret: str,
    access_token: str,
    when: str,
    nonce: str,
) -> str:
    """The full Authorization value for this request. `request.content` must be final."""
    base = (
        f"{ALGORITHM} client_token={client_token};access_token={access_token};"
        f"timestamp={when};nonce={nonce};"
    )
    # The signing key is the base64 text itself, as bytes: the docs feed that text to HMAC.
    signing_key = _b64(hmac.new(client_secret.encode(), when.encode(), hashlib.sha256).digest())
    fields = [
        request.method,
        request.url.scheme,
        request.url.host,
        # The path with its query, so that a changed query cannot reuse the signature.
        request.url.raw_path.decode(),
        "",
        _body_hash(request.content),
        base,
    ]
    to_sign = "\t".join(fields).encode()
    digest = hmac.new(signing_key.encode(), to_sign, hashlib.sha256).digest()
    return f"{base}signature={_b64(digest)}"
