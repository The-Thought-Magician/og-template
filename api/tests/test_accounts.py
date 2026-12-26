import asyncio
import hashlib
import logging
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import accounts
from app.models import EmailLink, LoginFailure, LoginSession, User
from app.platforms import PlatformError
from app.platforms.email import Email
from tests.conftest import FakeMail

CREDENTIALS = {"email": "ada@example.com", "password": "correct horse"}
NEW_PASSWORD = "a new horse"
LINK_USED = {"detail": "That link has been used or has expired."}


def token_in(mail: Email) -> str:
    match = re.search(r"#token=([A-Za-z0-9_-]+)", mail.text)
    assert match is not None
    return match.group(1)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def signup(client: AsyncClient) -> Response:
    return await client.post("/api/auth/signup", json=CREDENTIALS)


async def links(app: FastAPI, purpose: str) -> list[str]:
    async with app.state.sessions() as session:
        return list(
            await session.scalars(select(EmailLink.token_hash).where(EmailLink.purpose == purpose))
        )


async def user_row(app: FastAPI, email: str = "ada@example.com") -> User:
    async with app.state.sessions() as session:
        user = await session.scalar(select(User).where(User.email == email))
    assert user is not None
    return user


async def set_user(app: FastAPI, **values: object) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(update(User).values(**values))


async def make_link(app: FastAPI, purpose: str, token: str, expires_at: datetime) -> None:
    user = await user_row(app)
    async with app.state.sessions.begin() as session:
        session.add(
            EmailLink(
                token_hash=digest(token),
                user_id=user.id,
                purpose=purpose,
                expires_at=expires_at,
            )
        )


def mail_to(app: FastAPI) -> list[Email]:
    mail: FakeMail = app.state.email
    return mail.sent


async def test_signup_sends_a_confirmation_email(app: FastAPI, client: AsyncClient) -> None:
    response = await signup(client)

    assert response.status_code == 201
    assert response.json()["email_confirmed"] is False
    [message] = mail_to(app)
    assert message.to == "ada@example.com"
    assert message.subject == "OG Template: Confirm your email"
    assert "/confirm#token=" in message.text
    assert "valid for 24 hours and works once." in message.text
    assert message.text.endswith("If this was not you, ignore this email.\n")


async def test_signup_works_without_email(app: FastAPI, client: AsyncClient) -> None:
    app.state.email = None

    assert (await signup(client)).status_code == 201
    assert await links(app, "confirm") == []


async def test_a_failed_confirmation_email_does_not_fail_signup(
    app: FastAPI, client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    class Broken:
        async def send(self, email: Email) -> None:
            raise PlatformError("resend", 500, "boom")

    app.state.email = Broken()
    caplog.set_level(logging.WARNING)

    assert (await signup(client)).status_code == 201
    assert "platform=resend status=500 code=boom" in caplog.text
    assert "ada@example.com" not in caplog.text
    assert "token=" not in caplog.text


async def test_confirm_marks_the_email_and_the_link_works_once(
    app: FastAPI, client: AsyncClient
) -> None:
    await signup(client)
    token = token_in(mail_to(app)[0])

    response = await client.post("/api/auth/confirm", json={"token": token})

    assert response.status_code == 204
    assert (await client.get("/api/auth/me")).json()["email_confirmed"] is True
    again = await client.post("/api/auth/confirm", json={"token": token})
    assert again.status_code == 400
    assert again.json() == LINK_USED


async def test_parallel_uses_of_one_link_let_one_through(app: FastAPI, client: AsyncClient) -> None:
    await signup(client)
    token = token_in(mail_to(app)[0])

    responses = await asyncio.gather(
        *(client.post("/api/auth/confirm", json={"token": token}) for _ in range(4))
    )

    assert sorted(response.status_code for response in responses) == [204, 400, 400, 400]
    assert await links(app, "confirm") == []


async def test_expired_and_unknown_links_are_refused(app: FastAPI, client: AsyncClient) -> None:
    await signup(client)
    token = token_in(mail_to(app)[0])
    async with app.state.sessions.begin() as session:
        past = datetime.now(UTC) - timedelta(seconds=1)
        await session.execute(update(EmailLink).values(expires_at=past))

    expired = await client.post("/api/auth/confirm", json={"token": token})
    unknown = await client.post("/api/auth/confirm", json={"token": "made-up"})

    assert (expired.status_code, unknown.status_code) == (400, 400)
    assert expired.json() == unknown.json() == LINK_USED


async def test_a_confirmed_account_keeps_its_confirmation(
    app: FastAPI, client: AsyncClient
) -> None:
    await signup(client)
    await set_user(app, email_confirmed_at=datetime(2026, 1, 1, tzinfo=UTC))
    await make_link(app, "confirm", "known-token", datetime.now(UTC) + timedelta(hours=1))

    assert (
        await client.post("/api/auth/confirm", json={"token": "known-token"})
    ).status_code == 204
    user = await user_row(app)
    assert user.email_confirmed_at == datetime(2026, 1, 1, tzinfo=UTC)


async def test_a_confirm_link_is_refused_by_reset(app: FastAPI, client: AsyncClient) -> None:
    await signup(client)
    token = token_in(mail_to(app)[0])

    response = await client.post("/api/auth/reset", json={"token": token, "password": "x" * 8})

    assert response.status_code == 400
    assert response.json() == LINK_USED


async def test_forgot_mails_a_reset_link_for_a_known_email(
    app: FastAPI, client: AsyncClient
) -> None:
    await signup(client)
    client.cookies.clear()

    response = await client.post("/api/auth/forgot", json={"email": "ADA@example.com"})

    assert response.status_code == 202
    reset_mail = mail_to(app)[1]
    assert reset_mail.subject == "OG Template: Reset your password"
    assert "/reset#token=" in reset_mail.text
    assert "valid for 1 hour and works once." in reset_mail.text
    assert len(await links(app, "reset")) == 1


async def test_forgot_answers_the_same_for_unknown_emails(
    app: FastAPI, client: AsyncClient
) -> None:
    response = await client.post("/api/auth/forgot", json={"email": "nobody@example.com"})

    assert response.status_code == 202
    assert mail_to(app) == []


async def test_forgot_sends_at_most_one_email_a_minute(app: FastAPI, client: AsyncClient) -> None:
    await signup(client)
    await asyncio.gather(
        *(client.post("/api/auth/forgot", json={"email": CREDENTIALS["email"]}) for _ in range(5))
    )
    await client.post("/api/auth/forgot", json={"email": CREDENTIALS["email"]})

    assert len([m for m in mail_to(app) if "/reset#" in m.text]) == 1


async def test_forgot_needs_email_to_be_set_up(app: FastAPI, client: AsyncClient) -> None:
    app.state.email = None

    response = await client.post("/api/auth/forgot", json={"email": CREDENTIALS["email"]})

    assert response.status_code == 503
    assert response.json() == {"detail": "Email is not set up yet."}


async def test_forgot_checks_the_email(client: AsyncClient) -> None:
    response = await client.post("/api/auth/forgot", json={"email": "nobody"})
    assert response.status_code == 422


async def test_reset_sets_the_password_and_ends_every_session(
    app: FastAPI, client: AsyncClient
) -> None:
    old = (await signup(client)).cookies["session"]
    await client.post("/api/auth/forgot", json={"email": CREDENTIALS["email"]})
    token = token_in(mail_to(app)[1])
    await client.post("/api/auth/login", json={**CREDENTIALS, "password": "wrong horse"})
    client.cookies.clear()

    response = await client.post("/api/auth/reset", json={"token": token, "password": NEW_PASSWORD})

    assert response.status_code == 204
    user = await user_row(app)
    assert user.email_confirmed_at is not None
    assert user.password_hash is not None and user.password_hash.startswith("$argon2")
    assert await links(app, "reset") == []
    async with app.state.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(LoginSession)) == 0
        assert await session.scalar(select(func.count()).select_from(LoginFailure)) == 0
    client.cookies.set("session", old)
    assert (await client.get("/api/auth/me")).status_code == 401
    client.cookies.clear()
    assert (await client.post("/api/auth/login", json=CREDENTIALS)).status_code == 401
    new = {"email": CREDENTIALS["email"], "password": NEW_PASSWORD}
    assert (await client.post("/api/auth/login", json=new)).status_code == 200


async def test_reset_keeps_an_earlier_confirmation(app: FastAPI, client: AsyncClient) -> None:
    await signup(client)
    confirmed_at = datetime(2026, 1, 1, tzinfo=UTC)
    await set_user(app, email_confirmed_at=confirmed_at)
    await make_link(app, "reset", "reset-token", datetime.now(UTC) + timedelta(hours=1))

    await client.post("/api/auth/reset", json={"token": "reset-token", "password": NEW_PASSWORD})

    assert (await user_row(app)).email_confirmed_at == confirmed_at


async def test_reset_link_works_once_and_only_for_reset(app: FastAPI, client: AsyncClient) -> None:
    await signup(client)
    await client.post("/api/auth/forgot", json={"email": CREDENTIALS["email"]})
    token = token_in(mail_to(app)[1])
    confirm_token = token_in(mail_to(app)[0])

    refused = await client.post(
        "/api/auth/reset", json={"token": confirm_token, "password": NEW_PASSWORD}
    )
    used = await client.post("/api/auth/reset", json={"token": token, "password": NEW_PASSWORD})
    again = await client.post("/api/auth/reset", json={"token": token, "password": NEW_PASSWORD})

    assert refused.status_code == 400
    assert (used.status_code, again.status_code) == (204, 400)
    assert again.json() == LINK_USED


async def test_parallel_resets_with_one_link(app: FastAPI, client: AsyncClient) -> None:
    await signup(client)
    await client.post("/api/auth/forgot", json={"email": CREDENTIALS["email"]})
    token = token_in(mail_to(app)[1])

    responses = await asyncio.gather(
        *(
            client.post("/api/auth/reset", json={"token": token, "password": NEW_PASSWORD})
            for _ in range(3)
        )
    )

    assert sorted(response.status_code for response in responses) == [204, 400, 400]


async def test_reset_checks_the_password_length(client: AsyncClient) -> None:
    response = await client.post("/api/auth/reset", json={"token": "x", "password": "short"})
    assert response.status_code == 422
    assert response.json()["detail"].startswith("password")


async def test_a_provider_only_account_can_set_a_password(
    app: FastAPI, client: AsyncClient
) -> None:
    async with app.state.sessions.begin() as session:
        session.add(User(email="ada@example.com", email_confirmed_at=datetime.now(UTC)))
    await client.post("/api/auth/forgot", json={"email": "ada@example.com"})
    token = token_in(mail_to(app)[0])

    await client.post("/api/auth/reset", json={"token": token, "password": NEW_PASSWORD})

    response = await client.post(
        "/api/auth/login", json={"email": "ada@example.com", "password": NEW_PASSWORD}
    )
    assert response.status_code == 200


async def test_resend_sends_a_confirmation_after_a_minute(
    app: FastAPI, client: AsyncClient
) -> None:
    await signup(client)
    async with app.state.sessions.begin() as session:
        earlier = func.now() - timedelta(minutes=2)
        await session.execute(update(EmailLink).values(created_at=earlier))
    mail_to(app).clear()

    response = await client.post("/api/auth/confirm/resend")

    assert response.status_code == 202
    [message] = mail_to(app)
    assert "/confirm#token=" in message.text


async def test_resend_answers_429_within_a_minute(app: FastAPI, client: AsyncClient) -> None:
    await signup(client)

    response = await client.post("/api/auth/confirm/resend")

    assert response.status_code == 429
    assert response.json() == {"detail": "We sent an email a minute ago. Try again in a minute."}
    assert len(mail_to(app)) == 1


async def test_resend_refuses_a_confirmed_account(app: FastAPI, client: AsyncClient) -> None:
    await signup(client)
    await set_user(app, email_confirmed_at=datetime.now(UTC))

    response = await client.post("/api/auth/confirm/resend")

    assert response.status_code == 409
    assert response.json() == {"detail": "Your email is already confirmed."}


async def test_resend_needs_a_session_and_email(app: FastAPI, client: AsyncClient) -> None:
    assert (await client.post("/api/auth/confirm/resend")).status_code == 401

    await signup(client)
    app.state.email = None
    response = await client.post("/api/auth/confirm/resend")

    assert response.status_code == 503
    assert response.json() == {"detail": "Email is not set up yet."}


async def test_a_link_used_by_someone_else_in_between_is_refused(
    app: FastAPI, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await signup(client)
    token = token_in(mail_to(app)[0])
    lock_user = accounts.lock_user

    async def used_elsewhere(session: AsyncSession, condition: ColumnElement[bool]) -> User | None:
        async with app.state.sessions.begin() as other:
            await other.execute(delete(EmailLink))
        return await lock_user(session, condition)

    monkeypatch.setattr(accounts, "lock_user", used_elsewhere)

    response = await client.post("/api/auth/confirm", json={"token": token})

    assert response.status_code == 400
    assert response.json() == LINK_USED
