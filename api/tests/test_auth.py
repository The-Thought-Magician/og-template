import asyncio
import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select, update

from app import auth
from app.auth import CurrentUser
from app.config import Settings
from app.db import Session
from app.models import LoginSession, User
from app.usage import take

CREDENTIALS = {"email": "Ada@Example.com", "password": "correct horse"}
WRONG = {"detail": "Wrong email or password."}


async def signup(client: AsyncClient) -> Response:
    return await client.post("/api/auth/signup", json=CREDENTIALS)


async def session_hashes(app: FastAPI) -> list[str]:
    async with app.state.sessions() as session:
        return list(await session.scalars(select(LoginSession.token_hash)))


async def expire_sessions(app: FastAPI) -> None:
    async with app.state.sessions.begin() as session:
        past = datetime.now(UTC) - timedelta(seconds=1)
        await session.execute(update(LoginSession).values(expires_at=past))


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def test_signup_creates_the_account_and_signs_in(app: FastAPI, client: AsyncClient) -> None:
    response = await signup(client)

    assert response.status_code == 201
    body = response.json()
    assert body == {
        "id": body["id"],
        "email": "ada@example.com",
        "plan": "free",
        "used_today": 0,
        "daily_limit": 5,
    }
    cookie = response.headers["set-cookie"].lower()
    for part in ("httponly", "samesite=lax", "path=/", "max-age=2592000"):
        assert part in cookie
    assert "secure" not in cookie
    assert await session_hashes(app) == [digest(response.cookies["session"])]
    async with app.state.sessions() as session:
        stored = await session.scalar(select(User.password_hash))
    assert stored.startswith("$argon2")
    assert (await client.get("/api/auth/me")).json() == body


async def test_cookie_is_secure_on_https(client: AsyncClient, settings: Settings) -> None:
    settings.web_origin = "https://app.example.com"
    client.headers["Origin"] = settings.web_origin
    response = await signup(client)
    assert "; secure" in response.headers["set-cookie"].lower()


async def test_signup_refuses_a_used_email(client: AsyncClient) -> None:
    await signup(client)
    response = await client.post(
        "/api/auth/signup", json={**CREDENTIALS, "email": "ADA@example.com"}
    )
    assert response.status_code == 409
    assert response.json() == {"detail": "That email is already in use."}


async def test_concurrent_signups_make_one_account(app: FastAPI, client: AsyncClient) -> None:
    responses = await asyncio.gather(signup(client), signup(client))
    assert sorted(response.status_code for response in responses) == [201, 409]
    assert len(await session_hashes(app)) == 1


@pytest.mark.parametrize(
    "change",
    [{"email": "nobody"}, {"password": "1234567"}, {"password": "x" * 129}],
)
async def test_signup_checks_input(client: AsyncClient, change: dict[str, str]) -> None:
    response = await client.post("/api/auth/signup", json={**CREDENTIALS, **change})
    assert response.status_code == 422
    assert response.json()["detail"].startswith(next(iter(change)))


async def test_login_signs_in_and_drops_expired_sessions(app: FastAPI, client: AsyncClient) -> None:
    old = (await signup(client)).cookies["session"]
    await expire_sessions(app)
    client.cookies.clear()

    response = await client.post("/api/auth/login", json=CREDENTIALS)

    assert response.status_code == 200
    assert response.json()["email"] == "ada@example.com"
    token = response.cookies["session"]
    assert token != old
    assert await session_hashes(app) == [digest(token)]


@pytest.mark.parametrize(
    "change", [{"email": "who@example.com"}, {"password": "wrong horse"}, {"password": "x"}]
)
async def test_login_failures_look_the_same(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, change: dict[str, str]
) -> None:
    await signup(client)
    client.cookies.clear()
    checked: list[str] = []
    verify = auth.passwords.verify

    def watch(password: str, password_hash: str) -> bool:
        checked.append(password_hash)
        return verify(password, password_hash)

    monkeypatch.setattr(auth.passwords, "verify", watch)

    response = await client.post("/api/auth/login", json={**CREDENTIALS, **change})

    assert response.status_code == 401
    assert response.json() == WRONG
    assert "set-cookie" not in response.headers
    assert len(checked) == 1 and checked[0].startswith("$argon2")


async def test_me_needs_a_live_session(app: FastAPI, client: AsyncClient) -> None:
    signed_out = await client.get("/api/auth/me")
    assert signed_out.status_code == 401
    assert signed_out.json() == {"detail": "Sign in to continue."}

    await signup(client)
    await expire_sessions(app)
    assert (await client.get("/api/auth/me")).status_code == 401

    client.cookies.set("session", "made-up")
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_me_shows_usage_and_plan(
    app: FastAPI, client: AsyncClient, settings: Settings
) -> None:
    @app.get("/probe")
    async def probe(user: CurrentUser, session: Session) -> None:
        await take(session, user, settings)

    await signup(client)
    await client.get("/probe")
    async with app.state.sessions.begin() as session:
        await session.execute(update(User).values(plan="pro"))

    body = (await client.get("/api/auth/me")).json()
    assert (body["plan"], body["used_today"], body["daily_limit"]) == ("pro", 1, 100)


async def test_logout_ends_the_session(app: FastAPI, client: AsyncClient) -> None:
    token = (await signup(client)).cookies["session"]

    response = await client.post("/api/auth/logout")

    assert response.status_code == 204
    cookie = response.headers["set-cookie"].lower()
    for part in ('session=""', "max-age=0", "path=/", "httponly", "samesite=lax"):
        assert part in cookie
    assert await session_hashes(app) == []
    client.cookies.set("session", token)
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_logout_works_when_signed_out(client: AsyncClient) -> None:
    assert (await client.post("/api/auth/logout")).status_code == 204
