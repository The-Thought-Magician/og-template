"""Identity Platform's account calls of the client: the changes a signed-in user makes, the codes
that go by mail or by an admin's link, the password reset, and the account's own removal. A code is
read from the mail or the link the way a user reads it, and it works once."""

import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from sqlalchemy import update

from app.cloud.identity import google_accounts, google_mail, google_tokens
from app.cloud.identity.tables_google import CloudIdentityCode
from app.platforms.email import Email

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
NEW_PASSWORD = "a brand new passphrase"


class Outbox:
    """The app's sender in a test: it keeps each mail, so the code in it can be read."""

    def __init__(self) -> None:
        self.sent: list[Email] = []

    async def send(self, email: Email) -> None:
        self.sent.append(email)


def code_in(link: str) -> str:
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


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> Outbox:
    """Mail is on, and the app's sender is the outbox."""
    monkeypatch.setenv("IDENTITY_GOOGLE_EMAIL", "true")
    box = Outbox()
    monkeypatch.setattr(google_mail, "SENDER", box)
    return box


async def make(web: httpx.AsyncClient, admin: dict[str, str], body: dict[str, Any]) -> None:
    made = await web.post(ACCOUNTS, headers=admin, json=body)
    assert made.status_code == 200, made.text


async def sign_in(web: httpx.AsyncClient, key: str, email: str, password: str) -> dict[str, Any]:
    reply = await web.post(
        f"/v1/accounts:signInWithPassword?key={key}",
        json={"email": email, "password": password, "returnSecureToken": True},
    )
    assert reply.status_code == 200, reply.text
    return dict(reply.json())


async def admin_code(
    web: httpx.AsyncClient, admin: dict[str, str], kind: str, email: str, **extra: str
) -> str:
    link = await web.post(
        f"{ACCOUNTS}:sendOobCode",
        headers=admin,
        json={"requestType": kind, "email": email, **extra},
    )
    assert link.status_code == 200, link.text
    return code_in(str(link.json()["oobLink"]))


async def test_a_disabled_account_and_a_session_from_before_a_change_are_refused(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    token = str((await sign_in(web, api_key, "ada@example.test", PASSWORD))["idToken"])
    lookup = f"/v1/accounts:lookup?key={api_key}"
    assert (await web.post(lookup, json={"idToken": token})).status_code == 200
    later = str(int(time.time()) + 3600)
    await web.post(
        f"{ACCOUNTS}:update", headers=admin, json={"localId": "ada", "validSince": later}
    )
    ended = await web.post(lookup, json={"idToken": token})
    assert ended.status_code == 400 and message(ended).startswith("TOKEN_EXPIRED")
    await web.post(f"{ACCOUNTS}:update", headers=admin, json={"localId": "ada", "validSince": "0"})
    await web.post(
        f"{ACCOUNTS}:update", headers=admin, json={"localId": "ada", "disableUser": True}
    )
    blocked = await web.post(lookup, json={"idToken": token})
    assert blocked.status_code == 400 and message(blocked).startswith("USER_NOT_FOUND")


async def test_a_signed_in_user_changes_its_email_password_and_name(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    await make(web, admin, {"localId": "bob", "email": "bob@example.test"})
    signed = await sign_in(web, api_key, "ada@example.test", PASSWORD)
    update_url = f"/v1/accounts:update?key={api_key}"
    taken = await web.post(
        update_url, json={"idToken": signed["idToken"], "email": "bob@example.test"}
    )
    assert message(taken).startswith("EMAIL_EXISTS")
    moved = await web.post(
        update_url,
        json={
            "idToken": signed["idToken"],
            "email": "Ada2@example.test",
            "password": NEW_PASSWORD,
            "displayName": "Ada",
            "photoUrl": "https://example.test/ada.png",
            "returnSecureToken": False,
        },
    )
    assert moved.status_code == 200, moved.text
    body = moved.json()
    assert "idToken" not in body and body["email"] == "ada2@example.test"
    assert body["emailVerified"] is False and body["displayName"] == "Ada"
    await sign_in(web, api_key, "ada2@example.test", NEW_PASSWORD)
    old = await web.post(
        f"/v1/accounts:signInWithPassword?key={api_key}",
        json={"email": "ada2@example.test", "password": PASSWORD},
    )
    assert old.status_code == 400
    fresh = await sign_in(web, api_key, "ada2@example.test", NEW_PASSWORD)
    cleared = await web.post(
        update_url,
        json={"idToken": fresh["idToken"], "deleteAttribute": ["DISPLAY_NAME", "PHOTO_URL"]},
    )
    assert cleared.status_code == 200 and cleared.json()["displayName"] == ""
    bad_attribute = await web.post(
        update_url, json={"idToken": fresh["idToken"], "deleteAttribute": ["PHONE_NUMBER"]}
    )
    assert message(bad_attribute).startswith("INVALID_ARGUMENT")
    provider = await web.post(
        update_url, json={"idToken": fresh["idToken"], "deleteProvider": ["password"]}
    )
    assert message(provider).startswith("OPERATION_NOT_ALLOWED")
    verified = await web.post(update_url, json={"idToken": fresh["idToken"], "emailVerified": True})
    assert message(verified).startswith("OPERATION_NOT_ALLOWED")


async def test_a_verify_code_marks_the_email_and_a_change_code_moves_it_once(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    await make(web, admin, {"localId": "bob", "email": "bob@example.test"})
    update_url = f"/v1/accounts:update?key={api_key}"
    verify = await admin_code(web, admin, "VERIFY_EMAIL", "ada@example.test")
    verified = await web.post(update_url, json={"oobCode": verify})
    assert verified.status_code == 200 and verified.json()["emailVerified"] is True
    reused = await web.post(update_url, json={"oobCode": verify})
    assert message(reused).startswith("INVALID_OOB_CODE")
    clash = await admin_code(
        web, admin, "VERIFY_AND_CHANGE_EMAIL", "ada@example.test", newEmail="bob@example.test"
    )
    refused = await web.post(update_url, json={"oobCode": clash})
    assert message(refused).startswith("EMAIL_EXISTS")
    move = await admin_code(
        web, admin, "VERIFY_AND_CHANGE_EMAIL", "ada@example.test", newEmail="ada3@example.test"
    )
    moved = await web.post(update_url, json={"oobCode": move})
    assert moved.status_code == 200 and moved.json()["email"] == "ada3@example.test"


async def test_a_code_that_is_missing_wrong_old_or_past_its_time_is_refused(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    cloud: FastAPI,
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    reset = f"/v1/accounts:resetPassword?key={api_key}"
    missing = await web.post(reset, json={"newPassword": NEW_PASSWORD})
    assert message(missing).startswith("INVALID_OOB_CODE")
    too_long = await web.post(reset, json={"oobCode": "x" * 257, "newPassword": NEW_PASSWORD})
    assert message(too_long).startswith("INVALID_OOB_CODE")
    unknown = await web.post(reset, json={"oobCode": "nope", "newPassword": NEW_PASSWORD})
    assert message(unknown).startswith("INVALID_OOB_CODE")
    verify = await admin_code(web, admin, "VERIFY_EMAIL", "ada@example.test")
    wrong_kind = await web.post(reset, json={"oobCode": verify, "newPassword": NEW_PASSWORD})
    assert message(wrong_kind).startswith("INVALID_OOB_CODE")
    old = await admin_code(web, admin, "PASSWORD_RESET", "ada@example.test")
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(CloudIdentityCode)
            .where(CloudIdentityCode.code_hash == google_accounts.code_hash(old))
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    late = await web.post(reset, json={"oobCode": old, "newPassword": NEW_PASSWORD})
    assert message(late).startswith("EXPIRED_OOB_CODE")


async def test_a_code_is_used_once_and_only_for_the_account_it_was_made_for(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    reset = f"/v1/accounts:resetPassword?key={api_key}"
    code = await admin_code(web, admin, "PASSWORD_RESET", "ada@example.test")
    checked = await web.post(reset, json={"oobCode": code})
    assert checked.status_code == 200
    assert checked.json() == {
        "kind": "identitytoolkit#ResetPasswordResponse",
        "email": "ada@example.test",
        "requestType": "PASSWORD_RESET",
    }
    changed = await web.post(reset, json={"oobCode": code, "newPassword": NEW_PASSWORD})
    assert changed.status_code == 200 and changed.json()["email"] == "ada@example.test"
    await sign_in(web, api_key, "ada@example.test", NEW_PASSWORD)
    spent = await web.post(reset, json={"oobCode": code, "newPassword": "another one here"})
    assert message(spent).startswith("INVALID_OOB_CODE")
    moved_on = await admin_code(web, admin, "PASSWORD_RESET", "ada@example.test")
    await web.post(
        f"{ACCOUNTS}:update",
        headers=admin,
        json={"localId": "ada", "email": "ada-new@example.test"},
    )
    stale = await web.post(reset, json={"oobCode": moved_on, "newPassword": "another one here"})
    assert message(stale).startswith("INVALID_OOB_CODE")
    gone = await admin_code(web, admin, "PASSWORD_RESET", "ada-new@example.test")
    await web.post(f"{ACCOUNTS}:delete", headers=admin, json={"localId": "ada"})
    deleted = await web.post(reset, json={"oobCode": gone, "newPassword": "another one here"})
    assert message(deleted).startswith("INVALID_OOB_CODE")


async def test_a_mail_code_goes_to_the_account_and_the_reset_uses_it(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    outbox: Outbox,
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    send = f"/v1/accounts:sendOobCode?key={api_key}"
    sent = await web.post(send, json={"requestType": "PASSWORD_RESET", "email": "ada@example.test"})
    assert sent.status_code == 200, sent.text
    assert sent.json()["email"] == "ada@example.test"
    mail = outbox.sent[-1]
    assert mail.to == "ada@example.test" and mail.subject == "Reset your password"
    code = code_in(next(word for word in mail.text.split() if word.startswith("http")))
    done = await web.post(
        f"/v1/accounts:resetPassword?key={api_key}",
        json={"oobCode": code, "newPassword": NEW_PASSWORD},
    )
    assert done.status_code == 200, done.text
    await sign_in(web, api_key, "ada@example.test", NEW_PASSWORD)


async def test_a_mail_code_for_a_user_or_a_new_address_is_sent_where_it_belongs(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    outbox: Outbox,
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    await make(web, admin, {"localId": "bob", "email": "bob@example.test"})
    signed = await sign_in(web, api_key, "ada@example.test", PASSWORD)
    send = f"/v1/accounts:sendOobCode?key={api_key}"
    verify = await web.post(
        send, json={"requestType": "VERIFY_EMAIL", "idToken": signed["idToken"]}
    )
    assert verify.status_code == 200 and outbox.sent[-1].to == "ada@example.test"
    change = await web.post(
        send,
        json={
            "requestType": "VERIFY_AND_CHANGE_EMAIL",
            "idToken": signed["idToken"],
            "newEmail": "ada4@example.test",
        },
    )
    assert change.status_code == 200 and outbox.sent[-1].to == "ada4@example.test"
    no_new = await web.post(
        send, json={"requestType": "VERIFY_AND_CHANGE_EMAIL", "idToken": signed["idToken"]}
    )
    assert message(no_new).startswith("MISSING_NEW_EMAIL")
    taken = await web.post(
        send,
        json={
            "requestType": "VERIFY_AND_CHANGE_EMAIL",
            "idToken": signed["idToken"],
            "newEmail": "bob@example.test",
        },
    )
    assert message(taken).startswith("EMAIL_EXISTS")
    sign_up = await web.post(
        send, json={"requestType": "EMAIL_SIGNIN", "email": "newcomer@example.test"}
    )
    assert sign_up.status_code == 200 and outbox.sent[-1].to == "newcomer@example.test"


async def test_a_code_request_that_cannot_be_sent_is_refused(
    web: httpx.AsyncClient,
    api_key: str,
    admin: dict[str, str],
    outbox: Outbox,
) -> None:
    del admin
    send = f"/v1/accounts:sendOobCode?key={api_key}"
    kind = await web.post(send, json={"requestType": "CHANGE_PHONE", "email": "ada@example.test"})
    assert message(kind).startswith("INVALID_REQ_TYPE")
    no_email = await web.post(send, json={"requestType": "EMAIL_SIGNIN"})
    assert message(no_email).startswith("MISSING_EMAIL")
    unknown = await web.post(
        send, json={"requestType": "PASSWORD_RESET", "email": "x@example.test"}
    )
    assert message(unknown).startswith("EMAIL_NOT_FOUND")
    assert outbox.sent == []


async def test_a_user_with_no_email_has_no_email_code(
    web: httpx.AsyncClient,
    api_key: str,
    signing: rsa.RSAPrivateKey,
    outbox: Outbox,
) -> None:
    now = int(time.time())
    token = signed_jwt(
        signing,
        {
            "iss": "svc@test.example",
            "sub": "svc@test.example",
            "aud": google_tokens.CUSTOM_AUDIENCE,
            "iat": now,
            "exp": now + 600,
            "uid": "robot-2",
        },
    )
    made = await web.post(
        f"/v1/accounts:signInWithCustomToken?key={api_key}",
        json={"token": token, "returnSecureToken": True},
    )
    assert made.status_code == 200, made.text
    refused = await web.post(
        f"/v1/accounts:sendOobCode?key={api_key}",
        json={"requestType": "VERIFY_EMAIL", "idToken": made.json()["idToken"]},
    )
    assert message(refused).startswith("MISSING_EMAIL")
    assert outbox.sent == []
    removed = await web.post(
        f"/v1/accounts:delete?key={api_key}", json={"idToken": made.json()["idToken"]}
    )
    assert removed.status_code == 200, removed.text


async def test_codes_are_limited_per_address_and_kind_each_hour(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test"})
    for _ in range(google_accounts.MAX_CODES_PER_HOUR):
        await admin_code(web, admin, "PASSWORD_RESET", "ada@example.test")
    refused = await web.post(
        f"/v1/accounts:sendOobCode?key={api_key}",
        json={"requestType": "PASSWORD_RESET", "email": "ada@example.test"},
    )
    assert refused.status_code == 400 and message(refused).startswith("TOO_MANY_ATTEMPTS")


async def test_a_reset_that_only_checks_the_code_does_not_use_it(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    code = await admin_code(web, admin, "PASSWORD_RESET", "ada@example.test")
    first = await web.post(f"/v1/accounts:resetPassword?key={api_key}", json={"oobCode": code})
    assert first.status_code == 200
    second = await web.post(
        f"/v1/accounts:resetPassword?key={api_key}",
        json={"oobCode": code, "newPassword": NEW_PASSWORD},
    )
    assert second.status_code == 200


async def test_an_address_is_looked_up_for_its_sign_in_methods(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    found = await web.post(
        f"/v1/accounts:createAuthUri?key={api_key}",
        json={"identifier": "ada@example.test", "continueUri": "http://localhost"},
    )
    assert found.status_code == 200, found.text
    assert found.json()["registered"] is False and found.json()["allProviders"] == []
    assert found.json()["sessionId"]
    missing = await web.post(f"/v1/accounts:createAuthUri?key={api_key}", json={})
    assert message(missing).startswith("MISSING_IDENTIFIER")


async def test_an_account_removes_itself_with_its_sessions(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    signed = await sign_in(web, api_key, "ada@example.test", PASSWORD)
    removed = await web.post(
        f"/v1/accounts:delete?key={api_key}", json={"idToken": signed["idToken"]}
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["kind"] == "identitytoolkit#DeleteAccountResponse"
    gone = await web.post(f"/v1/accounts:lookup?key={api_key}", json={"idToken": signed["idToken"]})
    assert message(gone).startswith("USER_NOT_FOUND")
    again = await web.post(
        f"/v1/accounts:signInWithPassword?key={api_key}",
        json={"email": "ada@example.test", "password": PASSWORD},
    )
    assert again.status_code == 400


async def test_a_reset_with_a_change_code_also_moves_the_address(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    code = await admin_code(
        web, admin, "VERIFY_AND_CHANGE_EMAIL", "ada@example.test", newEmail="ada5@example.test"
    )
    done = await web.post(
        f"/v1/accounts:resetPassword?key={api_key}",
        json={"oobCode": code, "newPassword": NEW_PASSWORD},
    )
    assert done.status_code == 200, done.text
    assert done.json()["email"] == "ada5@example.test"
    signed = await sign_in(web, api_key, "ada5@example.test", NEW_PASSWORD)
    assert signed["localId"] == "ada"


async def test_email_sign_in_can_be_switched_off_in_the_project(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str]
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test", "password": PASSWORD})
    switched = await web.patch(
        f"/v2/projects/{PROJECT}/config",
        headers=admin,
        params={"updateMask": "signIn"},
        json={"signIn": {"email": {"enabled": False}}},
    )
    assert switched.status_code == 200, switched.text
    refused = await web.post(
        f"/v1/accounts:signInWithPassword?key={api_key}",
        json={"email": "ada@example.test", "password": PASSWORD},
    )
    assert refused.status_code == 400 and message(refused).startswith("PASSWORD_LOGIN_DISABLED")


async def test_a_code_is_not_made_when_no_mail_sender_is_set(
    web: httpx.AsyncClient, api_key: str, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    await make(web, admin, {"localId": "ada", "email": "ada@example.test"})
    monkeypatch.setenv("IDENTITY_GOOGLE_EMAIL", "true")
    monkeypatch.setattr(google_mail, "SENDER", None)
    refused = await web.post(
        f"/v1/accounts:sendOobCode?key={api_key}",
        json={"requestType": "PASSWORD_RESET", "email": "ada@example.test"},
    )
    assert refused.status_code == 400 and message(refused).startswith("OPERATION_NOT_ALLOWED")
    assert "No mail sender" in message(refused)


def test_the_app_sender_is_kept_until_it_is_replaced() -> None:
    before = google_mail.SENDER
    box = Outbox()
    google_mail.set_sender(box)
    try:
        assert google_mail.SENDER is box
    finally:
        google_mail.set_sender(before)
