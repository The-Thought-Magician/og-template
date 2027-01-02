"""Identity Platform's tokens over REST: an ID token is read only when this server signed it for the
project and it has not run out; a refresh token gives a new ID token while its account is live and
its sessions are not ended; a custom token of a service account must be one of ours and be fresh.
The certificate and the key of the tokens are served at their addresses. A token the tests need
is signed with the server's key or the service account's key, and no cloud is called."""

import base64
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import FastAPI

from app.cloud.identity import google_routes, google_tokens
from app.cloud.topics import signing
from app.config import Settings

from .identity_google_support import (
    PROJECT,
    SERVICE,
    admin_headers,
    message,
    project_key,
    service_key,
    signed_jwt,
    turn_on,
)
from .secrets_support import store_key

ACCOUNTS = f"/v1/projects/{PROJECT}/accounts"
LOOKUP = "/v1/accounts:lookup"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


async def server_token(
    cloud: FastAPI,
    settings: Settings,
    claims: Any,
    header: dict[str, str] | None = None,
) -> str:
    """An ID token signed with this server's key, with any claims the test gives."""
    async with cloud.state.sessions.begin() as session:
        private = await signing.private_key(session, settings, google_tokens.KEY_NAME)
        kid = google_tokens.kid_of(private)
    head = _b64(json.dumps(header or {"alg": "RS256", "kid": kid, "typ": "JWT"}).encode())
    body = _b64(json.dumps(claims).encode())
    signature = signing.sign_rsa(private, f"{head}.{body}".encode(), "sha256")
    return f"{head}.{body}.{_b64(signature)}"


def id_claims(sub: str, **changes: object) -> dict[str, object]:
    now = int(time.time())
    claims: dict[str, object] = {
        "iss": f"https://securetoken.google.com/{PROJECT}",
        "aud": PROJECT,
        "sub": sub,
        "iat": now,
        "exp": now + 600,
    }
    return claims | changes


@pytest.fixture
def signing_key() -> rsa.RSAPrivateKey:
    return service_key()


@pytest.fixture
async def web(cloud: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    turn_on(monkeypatch)
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def admin(cloud: FastAPI, signing_key: rsa.RSAPrivateKey) -> dict[str, str]:
    return await admin_headers(cloud, signing_key)


@pytest.fixture
async def api_key(web: httpx.AsyncClient, admin: dict[str, str]) -> str:
    return await project_key(web, admin)


async def make_user(web: httpx.AsyncClient, admin: dict[str, str], local_id: str) -> None:
    made = await web.post(
        ACCOUNTS,
        headers=admin,
        json={
            "localId": local_id,
            "email": f"{local_id}@example.test",
            "password": "correct horse",
        },
    )
    assert made.status_code == 200, made.text


async def sign_in(web: httpx.AsyncClient, key: str, local_id: str) -> dict[str, Any]:
    reply = await web.post(
        f"/v1/accounts:signInWithPassword?key={key}",
        json={"email": f"{local_id}@example.test", "password": "correct horse"},
    )
    assert reply.status_code == 200, reply.text
    return dict(reply.json())


async def test_a_server_signed_id_token_is_read_for_its_own_project(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    cloud: FastAPI,
    cloud_settings: Settings,
) -> None:
    await make_user(web, admin, "ada")
    good = await server_token(cloud, cloud_settings, id_claims("ada"))
    found = await web.post(f"{LOOKUP}?key={api_key}", json={"idToken": good})
    assert found.status_code == 200, found.text
    assert found.json()["users"][0]["localId"] == "ada"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"exp": 1}, "TOKEN_EXPIRED"),
        ({"iat": int(time.time()) + 3600, "exp": int(time.time()) + 7200}, "INVALID_ID_TOKEN"),
        ({"exp": "soon"}, "INVALID_ID_TOKEN"),
        ({"iss": "https://securetoken.google.com/other"}, "INVALID_ID_TOKEN"),
        ({"aud": "another-project"}, "INVALID_ID_TOKEN"),
    ],
)
async def test_an_id_token_with_the_wrong_times_or_names_is_refused(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    cloud: FastAPI,
    cloud_settings: Settings,
    changes: dict[str, object],
    code: str,
) -> None:
    await make_user(web, admin, "ada")
    token = await server_token(cloud, cloud_settings, id_claims("ada", **changes))
    refused = await web.post(f"{LOOKUP}?key={api_key}", json={"idToken": token})
    assert refused.status_code == 400 and message(refused).startswith(code), changes


async def test_an_id_token_that_is_not_ours_or_not_readable_is_refused(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    cloud: FastAPI,
    cloud_settings: Settings,
) -> None:
    await make_user(web, admin, "ada")
    good = await server_token(cloud, cloud_settings, id_claims("ada"))
    head, body, sig = good.split(".")
    forged_sig = _b64(b"0" * 256)
    cases = {
        "not three parts": "a.b",
        "not base64": "a.b.c",
        "bad signature": f"{head}.{body}.{forged_sig}",
        "not an rs256 header": f"{_b64(b'{"alg":"HS256"}')}.{body}.{sig}",
        "another key id": await server_token(
            cloud, cloud_settings, id_claims("ada"), {"alg": "RS256", "kid": "nope"}
        ),
        "claims that are not an object": await server_token(cloud, cloud_settings, ["ada"]),
    }
    for name, token in cases.items():
        refused = await web.post(f"{LOOKUP}?key={api_key}", json={"idToken": token})
        assert refused.status_code == 400, name
        assert message(refused).startswith("INVALID_ID_TOKEN"), name


async def test_a_refresh_token_gives_a_new_id_token_until_the_account_is_blocked(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make_user(web, admin, "ada")
    signed = await sign_in(web, api_key, "ada")
    form = f"grant_type=refresh_token&refresh_token={signed['refreshToken']}"
    refreshed = await web.post(f"/v1/token?key={api_key}", content=form, headers=FORM)
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["user_id"] == "ada" and refreshed.json()["id_token"]
    await web.post(
        f"{ACCOUNTS}:update", headers=admin, json={"localId": "ada", "disableUser": True}
    )
    blocked = await web.post(f"/v1/token?key={api_key}", content=form, headers=FORM)
    assert blocked.status_code == 400 and message(blocked).startswith("USER_DISABLED")


async def test_a_refresh_token_is_refused_when_its_form_or_its_session_is_wrong(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make_user(web, admin, "ada")
    signed = await sign_in(web, api_key, "ada")
    token = signed["refreshToken"]
    url = f"/v1/token?key={api_key}"
    wrong_grant = await web.post(
        url, content=f"grant_type=password&refresh_token={token}", headers=FORM
    )
    assert message(wrong_grant).startswith("INVALID_GRANT_TYPE")
    missing = await web.post(url, content="grant_type=refresh_token", headers=FORM)
    assert message(missing).startswith("MISSING_REFRESH_TOKEN")
    long_one = await web.post(
        url, content="grant_type=refresh_token&refresh_token=" + "x" * 513, headers=FORM
    )
    assert message(long_one).startswith("MISSING_REFRESH_TOKEN")
    unknown = await web.post(
        url, content="grant_type=refresh_token&refresh_token=nope", headers=FORM
    )
    assert message(unknown).startswith("INVALID_REFRESH_TOKEN")
    await web.post(
        f"{ACCOUNTS}:update",
        headers=admin,
        json={"localId": "ada", "validSince": str(int(time.time()) + 3600)},
    )
    ended = await web.post(
        url, content=f"grant_type=refresh_token&refresh_token={token}", headers=FORM
    )
    assert message(ended).startswith("TOKEN_EXPIRED")


async def test_the_certificate_and_the_key_of_the_tokens_are_served_without_a_key(
    web: httpx.AsyncClient, api_key: str
) -> None:
    del api_key
    certificate = await web.get(google_routes.X509_PATH)
    assert certificate.status_code == 200, certificate.text
    [(kid, pem)] = certificate.json().items()
    assert pem.startswith("-----BEGIN CERTIFICATE-----") and len(kid) == 40
    jwks = await web.get(google_routes.JWK_PATH)
    assert jwks.status_code == 200, jwks.text
    [key] = jwks.json()["keys"]
    assert key["kid"] == kid and key["kty"] == "RSA"


def _custom(now: int, signing_key: rsa.RSAPrivateKey, **changes: object) -> str:
    claims: dict[str, object] = {
        "iss": SERVICE,
        "sub": SERVICE,
        "aud": google_tokens.CUSTOM_AUDIENCE,
        "iat": now,
        "exp": now + 600,
        "uid": "robot-9",
    } | changes
    return signed_jwt(signing_key, claims)


async def test_a_custom_token_must_be_one_of_ours_and_fresh(
    web: httpx.AsyncClient, api_key: str, signing_key: rsa.RSAPrivateKey, admin: dict[str, str]
) -> None:
    del admin
    url = f"/v1/accounts:signInWithCustomToken?key={api_key}"
    now = int(time.time())
    other_key = service_key()
    sealed = _b64(b"sig")
    cases: dict[str, tuple[str, str]] = {
        "not readable": ("a.b", "cannot be read"),
        "not rs256": (f"{_b64(b'{"alg":"HS256"}')}.{_b64(b'{}')}.{sealed}", "Only RS256"),
        "claims not an object": (
            f"{_b64(b'{"alg":"RS256"}')}.{_b64(b'[1]')}.{sealed}",
            "has no claims",
        ),
        "unknown service": (
            _custom(now, signing_key, iss="nobody@elsewhere.test", sub="nobody@elsewhere.test"),
            "not known here",
        ),
        "made for another audience": (
            _custom(now, signing_key, aud="other"),
            "made for this service",
        ),
        "subject is not the service": (
            _custom(now, signing_key, sub="someone@else"),
            "made for this service",
        ),
        "times that are not numbers": (_custom(now, signing_key, iat="now"), "no valid times"),
        "a lifetime over an hour": (_custom(now, signing_key, exp=now + 7200), "one hour at most"),
        "issued in the future": (
            _custom(now, signing_key, iat=now + 3600, exp=now + 4000),
            "not valid now",
        ),
        "expired": (_custom(now, signing_key, iat=now - 1200, exp=now - 600), "not valid now"),
        "no uid": (_custom(now, signing_key, uid=""), "needs a uid"),
        "signed by another key": (_custom(now, other_key), "signature does not match"),
    }
    for name, (token, sentence) in cases.items():
        refused = await web.post(url, json={"token": token})
        assert refused.status_code == 400, name
        assert message(refused).startswith("INVALID_CUSTOM_TOKEN"), name
        assert sentence in message(refused), (name, message(refused))


async def test_a_service_account_with_a_key_that_is_not_rsa_cannot_sign_in(
    web: httpx.AsyncClient, api_key: str, cloud: FastAPI
) -> None:
    curve = ec.generate_private_key(ec.SECP256R1())
    pem = curve.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    await store_key(
        cloud,
        id="ec-service",
        cloud="google",
        public_key=pem.decode(),
        identity_prefix="p",
        settings={"client_email": "ec@test.example", "project_id": "local"},
    )
    now = int(time.time())
    token = signed_jwt(
        service_key(),
        {
            "iss": "ec@test.example",
            "sub": "ec@test.example",
            "aud": google_tokens.CUSTOM_AUDIENCE,
            "iat": now,
            "exp": now + 600,
            "uid": "robot-ec",
        },
    )
    refused = await web.post(
        f"/v1/accounts:signInWithCustomToken?key={api_key}", json={"token": token}
    )
    assert refused.status_code == 400 and message(refused).startswith("INVALID_CUSTOM_TOKEN")


async def test_a_service_account_with_two_keys_is_not_known_here(
    web: httpx.AsyncClient, api_key: str, cloud: FastAPI, signing_key: rsa.RSAPrivateKey
) -> None:
    public = (
        signing_key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    await store_key(
        cloud,
        id="twin-service",
        cloud="google",
        public_key=public,
        identity_prefix="p",
        settings={"client_email": SERVICE, "project_id": "local"},
    )
    now = int(time.time())
    token = _custom(now, signing_key)
    refused = await web.post(
        f"/v1/accounts:signInWithCustomToken?key={api_key}", json={"token": token}
    )
    assert refused.status_code == 400 and message(refused).startswith("INVALID_CUSTOM_TOKEN")
