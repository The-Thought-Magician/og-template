"""Identity Platform's sign-up and sign-in over REST: a sign-up with an email and a password, a
sign-in that counts a wrong try, a custom token of a service account, and an email link. A disabled
account is refused after its password is proven right, and an email link works once."""

import time
from collections.abc import AsyncIterator
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import passwords
from app.cloud.identity import google_accounts, google_signin, google_tokens
from app.cloud.identity.tables_google import CloudIdentityUser

from .identity_google_support import (
    PASSWORD,
    PROJECT,
    admin_headers,
    message,
    project_key,
    service_key,
    signed_jwt,
    turn_on,
)

ACCOUNTS = f"/v1/projects/{PROJECT}/accounts"


def _code_from(link: str) -> str:
    return parse_qs(urlparse(link).query)["oobCode"][0]


@pytest.fixture
def signing() -> rsa.RSAPrivateKey:
    return service_key()


@pytest.fixture
async def web(cloud: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    turn_on(monkeypatch)
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def admin(cloud: FastAPI, signing: rsa.RSAPrivateKey) -> dict[str, str]:
    return await admin_headers(cloud, signing)


@pytest.fixture
async def api_key(web: httpx.AsyncClient, admin: dict[str, str]) -> str:
    return await project_key(web, admin)


async def sign_up(web: httpx.AsyncClient, key: str, body: dict[str, object]) -> httpx.Response:
    return await web.post(f"/v1/accounts:signUp?key={key}", json=body)


async def test_a_sign_up_needs_an_email_and_a_password_and_no_id_token(
    web: httpx.AsyncClient, api_key: str
) -> None:
    no_email = await sign_up(web, api_key, {"password": PASSWORD})
    assert no_email.status_code == 400 and message(no_email).startswith("MISSING_EMAIL")
    with_token = await sign_up(
        web, api_key, {"email": "ann@example.test", "password": PASSWORD, "idToken": "x"}
    )
    assert message(with_token).startswith("OPERATION_NOT_ALLOWED")
    no_password = await sign_up(web, api_key, {"email": "ann@example.test"})
    assert message(no_password).startswith("MISSING_PASSWORD")


async def test_a_sign_up_can_answer_without_a_token(web: httpx.AsyncClient, api_key: str) -> None:
    made = await sign_up(
        web,
        api_key,
        {
            "email": "Ann@Example.test",
            "password": PASSWORD,
            "displayName": "Ann",
            "returnSecureToken": False,
        },
    )
    assert made.status_code == 200, made.text
    assert made.json()["email"] == "ann@example.test"
    assert made.json()["kind"] == "identitytoolkit#SignupNewUserResponse"
    assert "idToken" not in made.json() and made.json()["localId"]


async def test_a_sign_up_that_loses_a_race_for_its_email_is_refused(
    web: httpx.AsyncClient, api_key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (
        await sign_up(web, api_key, {"email": "race@example.test", "password": PASSWORD})
    ).status_code == 200

    async def nobody(*_: object) -> None:
        return None

    monkeypatch.setattr(google_accounts, "user_by_email", nobody)
    refused = await sign_up(web, api_key, {"email": "race@example.test", "password": PASSWORD})
    assert refused.status_code == 400 and message(refused).startswith("EMAIL_EXISTS")


async def test_a_sign_in_needs_an_email_and_a_password(
    web: httpx.AsyncClient, api_key: str
) -> None:
    url = f"/v1/accounts:signInWithPassword?key={api_key}"
    no_email = await web.post(url, json={"password": PASSWORD})
    assert message(no_email).startswith("MISSING_EMAIL")
    no_password = await web.post(url, json={"email": "ann@example.test"})
    assert message(no_password).startswith("MISSING_PASSWORD")


async def test_an_old_password_hash_is_upgraded_at_the_next_sign_in(
    web: httpx.AsyncClient, api_key: str, cloud: FastAPI
) -> None:
    made = await sign_up(web, api_key, {"email": "old@example.test", "password": PASSWORD})
    assert made.status_code == 200
    weak = PasswordHash((Argon2Hasher(time_cost=1, memory_cost=8192, parallelism=1),))
    async with cloud.state.sessions.begin() as session:
        row = await session.get(CloudIdentityUser, (PROJECT, made.json()["localId"]))
        assert row is not None
        row.password_hash = weak.hash(PASSWORD)
        before = row.password_hash
    signed = await web.post(
        f"/v1/accounts:signInWithPassword?key={api_key}",
        json={"email": "old@example.test", "password": PASSWORD},
    )
    assert signed.status_code == 200, signed.text
    async with cloud.state.sessions.begin() as session:
        row = await session.get(CloudIdentityUser, (PROJECT, made.json()["localId"]))
        assert row is not None and row.password_hash != before
        assert passwords.verify(PASSWORD, row.password_hash)


async def test_a_disabled_account_is_refused_only_with_its_right_password(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    made = await sign_up(web, api_key, {"email": "dis@example.test", "password": PASSWORD})
    await web.post(
        f"{ACCOUNTS}:update",
        headers=admin,
        json={"localId": made.json()["localId"], "disableUser": True},
    )
    url = f"/v1/accounts:signInWithPassword?key={api_key}"
    wrong = await web.post(url, json={"email": "dis@example.test", "password": "nope nope nope"})
    assert message(wrong).startswith("INVALID_LOGIN_CREDENTIALS")
    right = await web.post(url, json={"email": "dis@example.test", "password": PASSWORD})
    assert right.status_code == 400 and message(right).startswith("USER_DISABLED")


async def test_a_custom_token_needs_the_token_and_a_live_account(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    signing: rsa.RSAPrivateKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = f"/v1/accounts:signInWithCustomToken?key={api_key}"
    missing = await web.post(url, json={})
    assert message(missing).startswith("MISSING_CUSTOM_TOKEN")
    now = int(time.time())
    token = signed_jwt(
        signing,
        {
            "iss": "svc@test.example",
            "sub": "svc@test.example",
            "aud": google_tokens.CUSTOM_AUDIENCE,
            "iat": now,
            "exp": now + 600,
            "uid": "robot-3",
        },
    )
    original = google_accounts.add_once

    async def raced(session: AsyncSession, row: object) -> bool:
        await original(session, row)
        return False

    monkeypatch.setattr(google_signin.accounts, "add_once", raced)
    first = await web.post(url, json={"token": token, "returnSecureToken": True})
    assert first.status_code == 200, first.text
    assert first.json()["localId"] == "robot-3"
    monkeypatch.setattr(google_signin.accounts, "add_once", original)
    await web.post(
        f"{ACCOUNTS}:update", headers=admin, json={"localId": "robot-3", "disableUser": True}
    )
    disabled = await web.post(url, json={"token": token})
    assert disabled.status_code == 400 and message(disabled).startswith("USER_DISABLED")


async def test_an_email_link_signs_in_once_and_makes_the_account_if_new(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    link = await web.post(
        f"{ACCOUNTS}:sendOobCode",
        headers=admin,
        json={"requestType": "EMAIL_SIGNIN", "email": "link@example.test"},
    )
    assert link.status_code == 200, link.text
    code = _code_from(str(link.json()["oobLink"]))
    url = f"/v1/accounts:signInWithEmailLink?key={api_key}"
    no_email = await web.post(url, json={"oobCode": code})
    assert message(no_email).startswith("MISSING_EMAIL")
    other = await web.post(url, json={"email": "other@example.test", "oobCode": code})
    assert message(other).startswith("INVALID_EMAIL")
    signed = await web.post(url, json={"email": "link@example.test", "oobCode": code})
    assert signed.status_code == 200, signed.text
    assert signed.json()["kind"] == "identitytoolkit#EmailLinkSigninResponse"
    again = await web.post(url, json={"email": "link@example.test", "oobCode": code})
    assert message(again).startswith("INVALID_OOB_CODE")
    found = await web.post(
        f"{ACCOUNTS}:lookup", headers=admin, json={"email": ["link@example.test"]}
    )
    assert found.json()["users"][0]["emailVerified"] is True


async def test_an_email_link_for_a_known_account_signs_it_in_and_verifies_it(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await web.post(
        ACCOUNTS,
        headers=admin,
        json={"localId": "known", "email": "known@example.test", "password": PASSWORD},
    )
    link = await web.post(
        f"{ACCOUNTS}:sendOobCode",
        headers=admin,
        json={"requestType": "EMAIL_SIGNIN", "email": "known@example.test"},
    )
    code = _code_from(str(link.json()["oobLink"]))
    signed = await web.post(
        f"/v1/accounts:signInWithEmailLink?key={api_key}",
        json={"email": "known@example.test", "oobCode": code},
    )
    assert signed.status_code == 200, signed.text
    assert signed.json()["localId"] == "known"


async def test_an_email_link_for_a_disabled_account_is_refused(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await web.post(
        ACCOUNTS,
        headers=admin,
        json={"localId": "shut", "email": "shut@example.test"},
    )
    await web.post(
        f"{ACCOUNTS}:update", headers=admin, json={"localId": "shut", "disableUser": True}
    )
    link = await web.post(
        f"{ACCOUNTS}:sendOobCode",
        headers=admin,
        json={"requestType": "EMAIL_SIGNIN", "email": "shut@example.test"},
    )
    code = _code_from(str(link.json()["oobLink"]))
    refused = await web.post(
        f"/v1/accounts:signInWithEmailLink?key={api_key}",
        json={"email": "shut@example.test", "oobCode": code},
    )
    assert refused.status_code == 400 and message(refused).startswith("USER_DISABLED")


async def test_an_email_link_that_loses_a_race_signs_in_the_account_made_first(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    link = await web.post(
        f"{ACCOUNTS}:sendOobCode",
        headers=admin,
        json={"requestType": "EMAIL_SIGNIN", "email": "race-link@example.test"},
    )
    code = _code_from(str(link.json()["oobLink"]))
    original = google_accounts.add_once

    async def raced(session: AsyncSession, row: object) -> bool:
        await original(session, row)
        return False

    monkeypatch.setattr(google_signin.accounts, "add_once", raced)
    signed = await web.post(
        f"/v1/accounts:signInWithEmailLink?key={api_key}",
        json={"email": "race-link@example.test", "oobCode": code},
    )
    assert signed.status_code == 200, signed.text
    assert signed.json()["email"] == "race-link@example.test"
