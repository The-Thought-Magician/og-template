"""Identity Platform's second factor over REST: an authenticator app is enrolled with a code, a
sign-in asks for a code after the password, a code works once, wrong codes lock the account for a
while, and an enrollment can be withdrawn by its own account only. The step is fixed in these
tests, so the codes are known."""

import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud import tokens as cloud_tokens
from app.cloud.auth import server_secret
from app.cloud.call import Call
from app.cloud.identity import google_tokens, google_totp
from app.cloud.identity.tables_google import CloudIdentityFactor
from app.config import Settings

from .identity_google_support import (
    PROJECT,
    admin_headers,
    message,
    project_key,
    service_key,
    turn_on,
)

STEP = 1000
# Read before any test fixture patches it, so the real clock function is tested.
REAL_STEP = google_totp._step
ACCOUNTS = f"/v1/projects/{PROJECT}/accounts"
PASSWORD = "correct horse battery"


@pytest.fixture
async def web(cloud: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    turn_on(monkeypatch)
    monkeypatch.setattr(google_totp, "_step", lambda call: STEP)
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def admin(cloud: FastAPI) -> dict[str, str]:
    return await admin_headers(cloud, service_key())


@pytest.fixture
async def api_key(web: httpx.AsyncClient, admin: dict[str, str]) -> str:
    return await project_key(web, admin)


async def make_user(web: httpx.AsyncClient, admin: dict[str, str], local_id: str) -> None:
    made = await web.post(
        ACCOUNTS,
        headers=admin,
        json={"localId": local_id, "email": f"{local_id}@example.test", "password": PASSWORD},
    )
    assert made.status_code == 200, made.text


async def password_sign_in(web: httpx.AsyncClient, key: str, local_id: str) -> dict[str, Any]:
    reply = await web.post(
        f"/v1/accounts:signInWithPassword?key={key}",
        json={"email": f"{local_id}@example.test", "password": PASSWORD},
    )
    assert reply.status_code == 200, reply.text
    return dict(reply.json())


def _secret_of(shared: str) -> bytes:
    return base64.b32decode(shared + "=" * (-len(shared) % 8))


async def enroll(web: httpx.AsyncClient, key: str, local_id: str) -> bytes:
    """Enrolls an authenticator app for the account, and returns its secret."""
    token = str((await password_sign_in(web, key, local_id))["idToken"])
    started = await web.post(
        f"/v2/accounts/mfaEnrollment:start?key={key}",
        json={"idToken": token, "totpEnrollmentInfo": {}},
    )
    assert started.status_code == 200, started.text
    info = started.json()["totpSessionInfo"]
    secret = _secret_of(info["sharedSecretKey"])
    finished = await web.post(
        f"/v2/accounts/mfaEnrollment:finalize?key={key}",
        json={
            "idToken": token,
            "displayName": "phone",
            "totpVerificationInfo": {
                "sessionInfo": info["sessionInfo"],
                "verificationCode": google_totp.code_at(secret, STEP),
            },
        },
    )
    assert finished.status_code == 200, finished.text
    return secret


async def enrollment_id(web: httpx.AsyncClient, key: str, local_id: str) -> str:
    pending = await password_sign_in(web, key, local_id)
    return str(pending["mfaInfo"][0]["mfaEnrollmentId"])


async def test_enrollment_takes_an_authenticator_app_and_has_room(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str], cloud: FastAPI
) -> None:
    await make_user(web, admin, "ada")
    token = str((await password_sign_in(web, api_key, "ada"))["idToken"])
    start = f"/v2/accounts/mfaEnrollment:start?key={api_key}"
    phone = await web.post(
        start, json={"idToken": token, "phoneEnrollmentInfo": {"phoneNumber": "+15550001"}}
    )
    assert message(phone).startswith("OPERATION_NOT_ALLOWED")
    no_app = await web.post(start, json={"idToken": token})
    assert message(no_app).startswith("MISSING_TOTP_ENROLLMENT")
    async with cloud.state.sessions.begin() as session:
        for number in range(google_totp.MAX_FACTORS):
            session.add(
                CloudIdentityFactor(
                    enrollment_id=f"full-{number}",
                    project=PROJECT,
                    local_id="ada",
                    secret=b"x",
                    enrolled_at=datetime.now(UTC),
                )
            )
    full = await web.post(start, json={"idToken": token, "totpEnrollmentInfo": {}})
    assert message(full).startswith("SECOND_FACTOR_LIMIT_EXCEEDED")


async def test_enrollment_needs_a_live_session_and_the_right_code(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str], cloud: FastAPI
) -> None:
    await make_user(web, admin, "ada")
    token = str((await password_sign_in(web, api_key, "ada"))["idToken"])
    started = await web.post(
        f"/v2/accounts/mfaEnrollment:start?key={api_key}",
        json={"idToken": token, "totpEnrollmentInfo": {}},
    )
    info = started.json()["totpSessionInfo"]
    finish = f"/v2/accounts/mfaEnrollment:finalize?key={api_key}"
    secret = _secret_of(info["sharedSecretKey"])
    missing = await web.post(finish, json={"idToken": token})
    assert message(missing).startswith("MISSING_TOTP_VERIFICATION")
    unknown = await web.post(
        finish,
        json={
            "idToken": token,
            "totpVerificationInfo": {"sessionInfo": "nope", "verificationCode": "000000"},
        },
    )
    assert message(unknown).startswith("INVALID_SESSION_INFO")
    wrong = await web.post(
        finish,
        json={
            "idToken": token,
            "totpVerificationInfo": {
                "sessionInfo": info["sessionInfo"],
                "verificationCode": "000000",
            },
        },
    )
    assert message(wrong).startswith("INVALID_CODE")
    pending_id = await _pending_id(cloud, info["sessionInfo"])
    async with cloud.state.sessions.begin() as session:
        row = await session.get(CloudIdentityFactor, pending_id)
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    late = await web.post(
        finish,
        json={
            "idToken": token,
            "totpVerificationInfo": {
                "sessionInfo": info["sessionInfo"],
                "verificationCode": google_totp.code_at(secret, STEP),
            },
        },
    )
    assert message(late).startswith("SESSION_EXPIRED")


async def _pending_id(cloud: FastAPI, session_info: str) -> str:
    async with cloud.state.sessions.begin() as session:
        row = (
            await session.execute(
                select(CloudIdentityFactor).where(
                    CloudIdentityFactor.session_hash == google_tokens.hash_of(session_info)
                )
            )
        ).scalar_one()
        return str(row.enrollment_id)


async def test_a_sign_in_code_works_once_and_a_wrong_one_is_refused(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make_user(web, admin, "ada")
    secret = await enroll(web, api_key, "ada")
    pending = await password_sign_in(web, api_key, "ada")
    finish = f"/v2/accounts/mfaSignIn:finalize?key={api_key}"
    enrolled = str(pending["mfaInfo"][0]["mfaEnrollmentId"])
    wrong = await web.post(
        finish,
        json={
            "mfaPendingCredential": pending["mfaPendingCredential"],
            "mfaEnrollmentId": enrolled,
            "totpVerificationInfo": {"verificationCode": "000000"},
        },
    )
    assert message(wrong).startswith("INVALID_CODE")
    done = await web.post(
        finish,
        json={
            "mfaPendingCredential": pending["mfaPendingCredential"],
            "mfaEnrollmentId": enrolled,
            "totpVerificationInfo": {"verificationCode": google_totp.code_at(secret, STEP + 1)},
        },
    )
    assert done.status_code == 200 and done.json()["idToken"]
    again = await web.post(
        finish,
        json={
            "mfaPendingCredential": pending["mfaPendingCredential"],
            "mfaEnrollmentId": enrolled,
            "totpVerificationInfo": {"verificationCode": google_totp.code_at(secret, STEP + 1)},
        },
    )
    assert message(again).startswith("INVALID_CODE")


async def test_wrong_sign_in_codes_lock_the_account_for_a_while(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make_user(web, admin, "ada")
    await enroll(web, api_key, "ada")
    pending = await password_sign_in(web, api_key, "ada")
    finish = f"/v2/accounts/mfaSignIn:finalize?key={api_key}"
    body = {
        "mfaPendingCredential": pending["mfaPendingCredential"],
        "mfaEnrollmentId": str(pending["mfaInfo"][0]["mfaEnrollmentId"]),
        "totpVerificationInfo": {"verificationCode": "000000"},
    }
    for _ in range(4):
        assert message(await web.post(finish, json=body)).startswith("INVALID_CODE")
    locked = await web.post(finish, json=body)
    assert message(locked).startswith("TOO_MANY_ATTEMPTS_TRY_LATER")


async def test_a_pending_sign_in_needs_its_own_project_and_an_enrollment(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    cloud: FastAPI,
    cloud_settings: Settings,
) -> None:
    await make_user(web, admin, "ada")
    await enroll(web, api_key, "ada")
    pending = await password_sign_in(web, api_key, "ada")
    start = f"/v2/accounts/mfaSignIn:start?key={api_key}"
    enrolled = str(pending["mfaInfo"][0]["mfaEnrollmentId"])
    good = await web.post(
        start,
        json={"mfaPendingCredential": pending["mfaPendingCredential"], "mfaEnrollmentId": enrolled},
    )
    assert good.status_code == 200, good.text
    junk = await web.post(start, json={"mfaPendingCredential": "junk", "mfaEnrollmentId": enrolled})
    assert message(junk).startswith("INVALID_MFA_PENDING_CREDENTIAL")
    other_project = cloud_tokens.issue(
        server_secret(cloud_settings),
        google_totp.PENDING_CLOUD,
        {"sub": "ada", "project": "another"},
        datetime.now(UTC),
    )
    elsewhere = await web.post(
        start, json={"mfaPendingCredential": other_project, "mfaEnrollmentId": enrolled}
    )
    assert message(elsewhere).startswith("INVALID_MFA_PENDING_CREDENTIAL")
    missing = await web.post(
        start,
        json={"mfaPendingCredential": pending["mfaPendingCredential"], "mfaEnrollmentId": "x"},
    )
    assert message(missing).startswith("MFA_ENROLLMENT_NOT_FOUND")


async def test_a_sign_in_code_for_an_account_that_is_gone_is_refused(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make_user(web, admin, "ada")
    await enroll(web, api_key, "ada")
    pending = await password_sign_in(web, api_key, "ada")
    await web.post(
        f"{ACCOUNTS}:update", headers=admin, json={"localId": "ada", "disableUser": True}
    )
    refused = await web.post(
        f"/v2/accounts/mfaSignIn:finalize?key={api_key}",
        json={
            "mfaPendingCredential": pending["mfaPendingCredential"],
            "mfaEnrollmentId": str(pending["mfaInfo"][0]["mfaEnrollmentId"]),
            "totpVerificationInfo": {"verificationCode": "000000"},
        },
    )
    assert message(refused).startswith("USER_NOT_FOUND")


async def test_an_enrollment_is_withdrawn_by_its_own_account_only(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make_user(web, admin, "ada")
    await make_user(web, admin, "bob")
    ada_token = str((await password_sign_in(web, api_key, "ada"))["idToken"])
    bob_token = str((await password_sign_in(web, api_key, "bob"))["idToken"])
    await enroll(web, api_key, "ada")
    mine = await enrollment_id(web, api_key, "ada")
    withdraw = f"/v2/accounts/mfaEnrollment:withdraw?key={api_key}"
    by_bob = await web.post(withdraw, json={"idToken": bob_token, "mfaEnrollmentId": mine})
    assert message(by_bob).startswith("MFA_ENROLLMENT_NOT_FOUND")
    unknown = await web.post(withdraw, json={"idToken": ada_token, "mfaEnrollmentId": "nope"})
    assert message(unknown).startswith("MFA_ENROLLMENT_NOT_FOUND")
    done = await web.post(withdraw, json={"idToken": ada_token, "mfaEnrollmentId": mine})
    assert done.status_code == 200, done.text
    assert done.json()["idToken"]
    plain = await password_sign_in(web, api_key, "ada")
    assert "mfaPendingCredential" not in plain


async def test_a_half_made_enrollment_cannot_be_withdrawn(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make_user(web, admin, "ada")
    token = str((await password_sign_in(web, api_key, "ada"))["idToken"])
    await web.post(
        f"/v2/accounts/mfaEnrollment:start?key={api_key}",
        json={"idToken": token, "totpEnrollmentInfo": {}},
    )
    withdraw = await web.post(
        f"/v2/accounts/mfaEnrollment:withdraw?key={api_key}",
        json={"idToken": token, "mfaEnrollmentId": "half-made"},
    )
    assert message(withdraw).startswith("MFA_ENROLLMENT_NOT_FOUND")


def test_the_step_is_the_clock_in_thirty_second_steps() -> None:
    clock = cast(Call, SimpleNamespace(now=datetime(2026, 1, 1, 0, 0, 59, tzinfo=UTC)))
    assert REAL_STEP(clock) == int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() // 30) + 1
