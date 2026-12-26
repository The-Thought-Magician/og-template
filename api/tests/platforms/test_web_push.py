"""Our own push: Web Push with VAPID (RFC 8292) and message encryption (RFC 8291)."""

import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from samples import assert_nothing_private

from app.platforms import PlatformError
from app.platforms.push import Notification
from app.platforms.push.web_push import connect, encrypt


def decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def private_key(text: str) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(decode(text)), ec.SECP256R1())


def point(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


# RFC 8291, section 5 and appendix A.
PLAINTEXT = b"When I grow up, I want to be a watermelon"
AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
RECEIVER_PRIVATE = "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"
RECEIVER_PUBLIC = (
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
)
SENDER_PRIVATE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"
SALT = "DGv6ra1nlYgDCS1FRnbzlw"
ENCRYPTED = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
    "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
    "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
)

ENDPOINT = "https://push.example.net/push/JzLQ3raZJfFBR0aqvOMsLrt54w4rJUsV"
VAPID_PRIVATE = encode((1234567).to_bytes(32))
SUBSCRIPTION = json.dumps({"endpoint": ENDPOINT, "keys": {"p256dh": RECEIVER_PUBLIC, "auth": AUTH}})
NOTIFICATION = Notification(SUBSCRIPTION, "Test title", "Test text", "https://app.test/page")
PRIVATE = [ENDPOINT, AUTH, "Test title", "Test text", VAPID_PRIVATE]


def test_the_encryption_is_the_one_in_the_rfc() -> None:
    body = encrypt(
        PLAINTEXT,
        decode(RECEIVER_PUBLIC),
        decode(AUTH),
        private=private_key(SENDER_PRIVATE),
        salt=decode(SALT),
    )
    assert body == decode(ENCRYPTED)


def read_as_the_browser(body: bytes) -> bytes:
    """Decrypt with the receiver's key, from the header of RFC 8188 and the keys of RFC 8291."""
    salt, sender = body[:16], body[21 : 21 + body[20]]
    receiver = private_key(RECEIVER_PRIVATE)
    shared = receiver.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender)
    )

    def derive(salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
        return HKDF(hashes.SHA256(), length, salt, info).derive(secret)

    info = b"WebPush: info\0" + point(receiver) + sender
    ikm = derive(decode(AUTH), shared, info, 32)
    key = derive(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = derive(salt, ikm, b"Content-Encoding: nonce\0", 12)
    padded = AESGCM(key).decrypt(nonce, body[21 + body[20] :], None)
    assert padded.endswith(b"\x02")
    return padded[:-1]


def configure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAPID_PRIVATE_KEY", VAPID_PRIVATE)
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:owner@example.com")


async def send(
    notification: Notification, status: int = 201, fail: bool = False
) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if fail:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(status)

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        await connect(http).send(notification)
    return requests


async def test_sends_an_encrypted_message_signed_for_the_push_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(monkeypatch)
    [first] = await send(NOTIFICATION)
    [second] = await send(NOTIFICATION)
    assert (first.method, str(first.url)) == ("POST", ENDPOINT)
    assert first.headers["TTL"] == "86400"
    assert first.headers["Content-Encoding"] == "aes128gcm"
    assert json.loads(read_as_the_browser(first.content)) == {
        "title": "Test title",
        "text": "Test text",
        "link": "https://app.test/page",
    }
    # A new salt and a new key each time.
    assert first.content[:16] != second.content[:16]
    assert first.content[21:86] != second.content[21:86]

    scheme, _, pairs = first.headers["Authorization"].partition(" ")
    given = dict(pair.split("=", 1) for pair in pairs.split(", "))
    assert scheme == "vapid"
    assert decode(given["k"]) == point(private_key(VAPID_PRIVATE))
    header, claims, signature = given["t"].split(".")
    assert json.loads(decode(header)) == {"typ": "JWT", "alg": "ES256"}
    read = json.loads(decode(claims))
    assert read["aud"] == "https://push.example.net"
    assert read["sub"] == "mailto:owner@example.com"
    now = datetime.now(UTC)
    assert now < datetime.fromtimestamp(read["exp"], UTC) <= now + timedelta(hours=24)
    raw = decode(signature)
    assert len(raw) == 64
    private_key(VAPID_PRIVATE).public_key().verify(
        utils.encode_dss_signature(int.from_bytes(raw[:32]), int.from_bytes(raw[32:])),
        f"{header}.{claims}".encode(),
        ec.ECDSA(hashes.SHA256()),
    )


@pytest.mark.parametrize(("status", "fail"), [(400, False), (410, False), (500, False), (0, True)])
async def test_a_failure_holds_nothing_private(
    status: int, fail: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    configure(monkeypatch)
    with pytest.raises(PlatformError) as caught:
        await send(NOTIFICATION, status, fail)
    assert caught.value.platform == "Web Push"
    assert_nothing_private(caught.value, PRIVATE, caplog.text)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://push.example.net/x",
        "https://localhost/x",
        "https://api.localhost/x",
        "https://printer.local/x",
        "https://db.internal/x",
        "https://intranet/x",
        "https://127.0.0.1/x",
        "https://10.0.0.8/x",
        "https://[::1]/x",
        "https://2130706433/x",
        "https://[::ffff:8.8.8.8]/x",
        "https://0x7f.0.0.0x1/x",
        "https://127.1/x",
        "https://push.example.net./x",
        "https://user@push.example.net/x",
        "https://[::1/x",
    ],
)
async def test_a_subscription_that_points_inside_is_refused(
    endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(monkeypatch)
    subscription = json.dumps(
        {"endpoint": endpoint, "keys": {"p256dh": RECEIVER_PUBLIC, "auth": AUTH}}
    )
    with pytest.raises(PlatformError) as caught:
        await send(Notification(subscription, "a", "b", "c"))
    assert caught.value.code == "bad_subscription"


@pytest.mark.parametrize(
    "to",
    [
        "not json",
        "{}",
        json.dumps({"endpoint": ENDPOINT, "keys": {"p256dh": "AAAA", "auth": AUTH}}),
    ],
)
async def test_a_broken_subscription_is_refused(to: str, monkeypatch: pytest.MonkeyPatch) -> None:
    configure(monkeypatch)
    with pytest.raises(PlatformError) as caught:
        await send(Notification(to, "a", "b", "c"))
    assert caught.value.code == "bad_subscription"


async def test_a_message_too_long_for_a_push_service_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure(monkeypatch)
    with pytest.raises(PlatformError) as caught:
        await send(Notification(SUBSCRIPTION, "a", "b" * 4000, "c"))
    assert caught.value.code == "too_long"


def test_a_bad_key_stops_the_start_without_showing_it(monkeypatch: pytest.MonkeyPatch) -> None:
    configure(monkeypatch)
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "not-a-key")
    with pytest.raises(ValueError) as caught:
        connect(httpx.AsyncClient())
    assert str(caught.value) == "VAPID_PRIVATE_KEY is not a P-256 private key in base64url."
