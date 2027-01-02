"""Identity Platform's calls over REST, in process: the client's sign-up and sign-in, the token
service, the admin calls, the second factor, the lockout, the custom tokens and the refusals."""

import base64
import json
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI

from app.cloud import tokens as cloud_tokens
from app.cloud.identity import (
    google_routes,
    google_tokens,
    google_totp,
    tables_google,  # noqa: F401  (registers the tables on Base)
)
from app.models import CloudKey

from .conftest import SECRET

PROJECT = "p1"
SERVICE = "svc@test.example"
PASSWORD = "correct horse battery"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _message(response: httpx.Response) -> str:
    return str(response.json()["error"]["message"])


@pytest.fixture
def identity_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IDENTITY_GOOGLE_ENABLED", "true")
    monkeypatch.setenv("IDENTITY_GOOGLE_EMAIL", "false")


@pytest.fixture
def service_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
async def web(cloud: FastAPI, identity_on: None) -> AsyncIterator[httpx.AsyncClient]:
    del identity_on
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def admin(cloud: FastAPI, service_key: rsa.RSAPrivateKey) -> dict[str, str]:
    """A Google key with the prefix `p`, so it covers the project `p1`, and its bearer token."""
    pem = (
        service_key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    key_id = "google-identity-test"
    async with cloud.state.sessions.begin() as session:
        session.add(
            CloudKey(
                id=key_id,
                cloud="google",
                public_key=pem,
                identity_prefix="p",
                settings={"client_email": SERVICE, "project_id": "local"},
            )
        )
    token = cloud_tokens.issue(SECRET, "google", {"key": key_id}, datetime.now(UTC))
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def api_key(web: httpx.AsyncClient, admin: dict[str, str]) -> str:
    response = await web.post(
        f"/v2/projects/{PROJECT}/identityPlatform:initializeAuth", headers=admin, json={}
    )
    assert response.status_code == 200, response.text
    return str(response.json()["apiKey"])


async def _sign_up(web: httpx.AsyncClient, key: str, email: str) -> dict[str, Any]:
    response = await web.post(
        f"/v1/accounts:signUp?key={key}",
        json={"email": email, "password": PASSWORD, "returnSecureToken": True},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


async def test_off_by_default(web: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IDENTITY_GOOGLE_ENABLED", raising=False)
    response = await web.post("/v1/accounts:signUp?key=x", json={})
    assert response.status_code == 400
    assert "OPERATION_NOT_ALLOWED" in _message(response)


async def test_sign_up_sign_in_lookup_and_refresh(web: httpx.AsyncClient, api_key: str) -> None:
    signed_up = await _sign_up(web, api_key, "Ana@Example.test")
    assert signed_up["email"] == "ana@example.test"
    again = await web.post(
        f"/v1/accounts:signUp?key={api_key}",
        json={"email": "ana@example.test", "password": PASSWORD},
    )
    assert "EMAIL_EXISTS" in _message(again)
    signed_in = await web.post(
        f"/v1/accounts:signInWithPassword?key={api_key}",
        json={"email": "ana@example.test", "password": PASSWORD},
    )
    assert signed_in.status_code == 200, signed_in.text
    token = signed_in.json()["idToken"]
    looked = await web.post(f"/v1/accounts:lookup?key={api_key}", json={"idToken": token})
    assert looked.json()["users"][0]["email"] == "ana@example.test"
    refreshed = await web.post(
        f"/v1/token?key={api_key}",
        content=f"grant_type=refresh_token&refresh_token={signed_in.json()['refreshToken']}",
        headers=FORM,
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["id_token"]


async def test_wrong_password_and_unknown_email_give_the_same_answer(
    web: httpx.AsyncClient, api_key: str
) -> None:
    await _sign_up(web, api_key, "bo@example.test")
    wrong = await web.post(
        f"/v1/accounts:signInWithPassword?key={api_key}",
        json={"email": "bo@example.test", "password": "not the password"},
    )
    unknown = await web.post(
        f"/v1/accounts:signInWithPassword?key={api_key}",
        json={"email": "nobody@example.test", "password": PASSWORD},
    )
    assert "INVALID_LOGIN_CREDENTIALS" in _message(wrong)
    assert _message(wrong) == _message(unknown)


async def test_five_wrong_tries_lock_the_account(web: httpx.AsyncClient, api_key: str) -> None:
    await _sign_up(web, api_key, "cy@example.test")
    bad = {"email": "cy@example.test", "password": "wrong wrong wrong"}
    for _ in range(4):
        response = await web.post(f"/v1/accounts:signInWithPassword?key={api_key}", json=bad)
        assert "INVALID_LOGIN_CREDENTIALS" in _message(response)
    locked = await web.post(f"/v1/accounts:signInWithPassword?key={api_key}", json=bad)
    assert "TOO_MANY_ATTEMPTS_TRY_LATER" in _message(locked)
    right = await web.post(
        f"/v1/accounts:signInWithPassword?key={api_key}",
        json={"email": "cy@example.test", "password": PASSWORD},
    )
    assert "TOO_MANY_ATTEMPTS_TRY_LATER" in _message(right)


async def test_codes_are_refused_while_mail_is_off(web: httpx.AsyncClient, api_key: str) -> None:
    await _sign_up(web, api_key, "di@example.test")
    response = await web.post(
        f"/v1/accounts:sendOobCode?key={api_key}",
        json={"requestType": "PASSWORD_RESET", "email": "di@example.test"},
    )
    assert "OPERATION_NOT_ALLOWED" in _message(response)


async def test_admin_link_needs_no_mail(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await _sign_up(web, api_key, "ed@example.test")
    response = await web.post(
        f"/v1/projects/{PROJECT}/accounts:sendOobCode",
        headers=admin,
        json={"requestType": "PASSWORD_RESET", "email": "ed@example.test"},
    )
    assert response.status_code == 200, response.text
    assert "oobLink" in response.json()


async def test_admin_creates_looks_up_lists_and_deletes(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    del api_key
    created = await web.post(
        f"/v1/projects/{PROJECT}/accounts",
        headers=admin,
        json={"localId": "fo1", "email": "fo@example.test", "password": PASSWORD},
    )
    assert created.json()["localId"] == "fo1"
    found = await web.post(
        f"/v1/projects/{PROJECT}/accounts:lookup", headers=admin, json={"localId": ["fo1"]}
    )
    assert found.json()["users"][0]["email"] == "fo@example.test"
    listed = await web.get(
        f"/v1/projects/{PROJECT}/accounts:batchGet", headers=admin, params={"maxResults": "10"}
    )
    assert [user["localId"] for user in listed.json()["users"]] == ["fo1"]
    deleted = await web.post(
        f"/v1/projects/{PROJECT}/accounts:delete", headers=admin, json={"localId": "fo1"}
    )
    assert deleted.status_code == 200


async def test_custom_token_signs_in_a_service_account_uid(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str], service_key: rsa.RSAPrivateKey
) -> None:
    del admin
    now = int(time.time())
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = _b64(
        json.dumps(
            {
                "iss": SERVICE,
                "sub": SERVICE,
                "aud": google_tokens.CUSTOM_AUDIENCE,
                "iat": now,
                "exp": now + 600,
                "uid": "robot-1",
            }
        ).encode()
    )
    signature = service_key.sign(f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
    token = f"{header}.{claims}.{_b64(signature)}"
    response = await web.post(
        f"/v1/accounts:signInWithCustomToken?key={api_key}",
        json={"token": token, "returnSecureToken": True},
    )
    assert response.status_code == 200, response.text
    assert response.json()["localId"] == "robot-1"


async def test_totp_enrolls_and_then_asks_for_the_code(
    web: httpx.AsyncClient, api_key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The step is fixed, so the codes of this test are known: this step and the next.
    monkeypatch.setattr(google_totp, "_step", lambda call: 1000)
    signed_up = await _sign_up(web, api_key, "fi@example.test")
    token = signed_up["idToken"]
    started = await web.post(
        f"/v2/accounts/mfaEnrollment:start?key={api_key}",
        json={"idToken": token, "totpEnrollmentInfo": {}},
    )
    info = started.json()["totpSessionInfo"]
    shared = info["sharedSecretKey"]
    secret = base64.b32decode(shared + "=" * (-len(shared) % 8))
    finished = await web.post(
        f"/v2/accounts/mfaEnrollment:finalize?key={api_key}",
        json={
            "idToken": token,
            "displayName": "phone",
            "totpVerificationInfo": {
                "sessionInfo": info["sessionInfo"],
                "verificationCode": google_totp.code_at(secret, 1000),
            },
        },
    )
    assert finished.status_code == 200, finished.text
    pending = await web.post(
        f"/v1/accounts:signInWithPassword?key={api_key}",
        json={"email": "fi@example.test", "password": PASSWORD},
    )
    body = pending.json()
    assert body["mfaPendingCredential"]
    done = await web.post(
        f"/v2/accounts/mfaSignIn:finalize?key={api_key}",
        json={
            "mfaPendingCredential": body["mfaPendingCredential"],
            "mfaEnrollmentId": body["mfaInfo"][0]["mfaEnrollmentId"],
            "totpVerificationInfo": {"verificationCode": google_totp.code_at(secret, 1001)},
        },
    )
    assert done.status_code == 200, done.text
    assert done.json()["idToken"]


async def test_unbuilt_calls_are_refused_with_a_sentence(
    web: httpx.AsyncClient, api_key: str
) -> None:
    response = await web.post(f"/v1/accounts:signInWithPhoneNumber?key={api_key}", json={})
    assert response.status_code == 400
    assert "OPERATION_NOT_ALLOWED" in _message(response)
    assert google_routes.REFUSED["phone"] in _message(response)


async def test_unknown_project_key_is_refused(web: httpx.AsyncClient) -> None:
    response = await web.post("/v1/accounts:signUp?key=AIzaNotAKey", json={})
    assert "API_KEY_NOT_VALID" in _message(response)
