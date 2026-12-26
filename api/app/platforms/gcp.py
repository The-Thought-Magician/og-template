"""Google Cloud service accounts: a signed JWT is traded for an access token.

https://developers.google.com/identity/protocols/oauth2/service-account
"""

import base64
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from app.platforms import PlatformSettings
from app.platforms.tokens import Tokens


class Settings(PlatformSettings):
    google_application_credentials: str


@dataclass(frozen=True)
class ServiceAccount:
    email: str
    key_id: str
    token_uri: str
    private_key: rsa.RSAPrivateKey = field(repr=False)


def read_account(path: str) -> ServiceAccount:
    try:
        data = json.loads(Path(path).read_bytes())
        key = load_pem_private_key(data["private_key"].encode(), None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise TypeError
        return ServiceAccount(data["client_email"], data["private_key_id"], data["token_uri"], key)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # A parse error can quote the file, so none of it is passed on.
        raise ValueError(
            "GOOGLE_APPLICATION_CREDENTIALS does not name a readable service account key."
        ) from None


def assertion(account: ServiceAccount, scope: str, now: datetime) -> str:
    """Return the signed JWT. Several scopes are separated by spaces."""
    issued = int(now.timestamp())
    header = {"typ": "JWT", "alg": "RS256", "kid": account.key_id}
    claims = {
        "iat": issued,
        "exp": issued + 3600,
        "iss": account.email,
        "aud": account.token_uri,
        "scope": scope,
    }
    content = f"{_encode(json.dumps(header).encode())}.{_encode(json.dumps(claims).encode())}"
    signature = account.private_key.sign(content.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{content}.{_encode(signature)}"


def tokens(http: httpx.AsyncClient, settings: Settings, scope: str) -> Tokens:
    account = read_account(settings.google_application_credentials)
    return Tokens(
        "Google Cloud",
        http,
        account.token_uri,
        lambda now: {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion(account, scope, now),
        },
    )


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
