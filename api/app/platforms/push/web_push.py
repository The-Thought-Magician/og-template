"""Web Push, straight to the browser's push service, with no company in between.

`to` is the browser's PushSubscription as JSON. The service worker gets JSON with title, text
and link. https://www.rfc-editor.org/rfc/rfc8030 (the request and TTL),
https://www.rfc-editor.org/rfc/rfc8291 (encryption), https://www.rfc-editor.org/rfc/rfc8188
(the aes128gcm coding) and https://www.rfc-editor.org/rfc/rfc8292 (VAPID).
"""

import base64
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import BaseModel, SecretStr, ValidationError

from app.platforms import PlatformError, PlatformSettings, call
from app.platforms.push import Notification, Pusher

NAME = "Web Push"
RECORD_SIZE = 4096
# A push service need only take a 4096 byte body: 86 of header, 17 of padding mark and tag.
MAX_PAYLOAD = RECORD_SIZE - 86 - 17
# Hostnames that are never a public push service.
INSIDE = (".localhost", ".local", ".internal")


class Settings(PlatformSettings):
    vapid_private_key: SecretStr
    # A mailto: or https: address where a push service can reach you.
    vapid_subject: str


class Keys(BaseModel):
    p256dh: str
    auth: str


class Subscription(BaseModel):
    endpoint: str
    keys: Keys


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def _derive(salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
    return HKDF(hashes.SHA256(), length, salt, info).derive(secret)


def encrypt(
    plaintext: bytes,
    receiver: bytes,
    auth: bytes,
    *,
    private: ec.EllipticCurvePrivateKey,
    salt: bytes,
) -> bytes:
    """One aes128gcm record. `private` and `salt` must be new for every message."""
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver)
    sender = _point(private.public_key())
    shared = private.exchange(ec.ECDH(), public)
    ikm = _derive(auth, shared, b"WebPush: info\0" + receiver + sender, 32)
    key = _derive(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _derive(salt, ikm, b"Content-Encoding: nonce\0", 12)
    header = salt + RECORD_SIZE.to_bytes(4) + bytes([len(sender)]) + sender
    # 2 marks the last record.
    return header + AESGCM(key).encrypt(nonce, plaintext + b"\x02", None)


def _public_origin(endpoint: str) -> str:
    """The origin of a push service. The address comes from a browser, so it may not point
    at this machine or this network by name or number."""
    url = httpx.URL(endpoint)
    host = url.host
    labels = host.split(".")
    named = (
        len(labels) > 1
        and all(labels)
        # A colon is an IPv6 address. A last part that starts with a digit is an IPv4 address,
        # which a resolver also reads as 127.1 or 0x7f.0.0.0x1.
        and ":" not in host
        and labels[-1][:1].isalpha()
        and not host.endswith(INSIDE)
    )
    if url.scheme != "https" or url.userinfo or not named:
        raise ValueError
    return f"https://{url.netloc.decode()}"


@dataclass(frozen=True)
class WebPush:
    http: httpx.AsyncClient
    key: ec.EllipticCurvePrivateKey
    subject: str

    def _vapid(self, audience: str) -> str:
        expires = datetime.now(UTC) + timedelta(hours=12)
        claims = {"aud": audience, "exp": int(expires.timestamp()), "sub": self.subject}
        header = {"typ": "JWT", "alg": "ES256"}
        signed = ".".join(_encode(json.dumps(part).encode()) for part in (header, claims))
        # A JWT holds the two numbers of the signature side by side, not in DER.
        r, s = utils.decode_dss_signature(self.key.sign(signed.encode(), ec.ECDSA(hashes.SHA256())))
        signature = _encode(r.to_bytes(32) + s.to_bytes(32))
        return f"vapid t={signed}.{signature}, k={_encode(_point(self.key.public_key()))}"

    async def send(self, notification: Notification) -> None:
        payload = json.dumps(
            {"title": notification.title, "text": notification.text, "link": notification.link}
        ).encode()
        if len(payload) > MAX_PAYLOAD:
            raise PlatformError(NAME, code="too_long")
        try:
            subscription = Subscription.model_validate_json(notification.to)
            audience = _public_origin(subscription.endpoint)
            body = encrypt(
                payload,
                _decode(subscription.keys.p256dh),
                _decode(subscription.keys.auth),
                private=ec.generate_private_key(ec.SECP256R1()),
                salt=os.urandom(16),
            )
        except (ValidationError, ValueError, httpx.InvalidURL):
            # The subscription is private, so nothing of the error is passed on.
            raise PlatformError(NAME, code="bad_subscription") from None
        request = self.http.build_request(
            "POST",
            subscription.endpoint,
            content=body,
            headers={
                "Authorization": self._vapid(audience),
                "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream",
                # How long the push service keeps it for a device that is away, in seconds.
                "TTL": "86400",
            },
        )
        await call(NAME, self.http, request)


def connect(http: httpx.AsyncClient) -> Pusher:
    settings = Settings.read()
    try:
        number = int.from_bytes(_decode(settings.vapid_private_key.get_secret_value()))
        key = ec.derive_private_key(number, ec.SECP256R1())
    except ValueError:
        raise ValueError("VAPID_PRIVATE_KEY is not a P-256 private key in base64url.") from None
    return WebPush(http, key, settings.vapid_subject)
