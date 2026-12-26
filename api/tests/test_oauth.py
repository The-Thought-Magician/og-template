import asyncio
import base64
import hashlib
import logging
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import func, select, update

from app.models import LoginSession, ProviderIdentity, User
from app.platforms import Platform, PlatformError
from app.platforms.signin import Profile

PROVIDER = "fake"
ADA = {"email": "ada@example.com", "password": "correct horse"}
PROBLEM = "/login?problem="


class FakeProvider:
    PLATFORM = Platform(name="Fake", kind="backend", docs="https://example.test", tested="fake")
    id = PROVIDER

    def __init__(self) -> None:
        self.answer: Profile | PlatformError = Profile("sub-1", "new@example.com", True)
        self.started: list[tuple[str, str, str]] = []

    def authorize_url(self, state: str, challenge: str, redirect_uri: str) -> str:
        self.started.append((state, challenge, redirect_uri))
        return f"https://provider.test/authorize?state={state}"

    async def profile(
        self, http: httpx.AsyncClient, code: str, verifier: str, redirect_uri: str
    ) -> Profile:
        self.verifier = verifier
        self.code = code
        if isinstance(self.answer, PlatformError):
            raise self.answer
        return self.answer


@pytest.fixture
def fake(app: FastAPI) -> FakeProvider:
    provider = FakeProvider()
    app.state.sign_in = {PROVIDER: provider}
    return provider


async def start(client: AsyncClient) -> tuple[str, str]:
    """Starts a sign-in and returns the state and the cookie value it was given."""
    response = await client.get(f"/api/auth/oauth/{PROVIDER}", follow_redirects=False)
    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    value = cookie.split(";", 1)[0].split("=", 1)[1]
    state = value.split(".")[1]
    return state, value


async def callback(
    client: AsyncClient, cookie: str | None, state: str | None, **extra: str
) -> Response:
    client.cookies.clear()
    params: dict[str, str] = {**extra}
    if state is not None:
        params["state"] = state
    headers = {"Cookie": f"oauth_state={cookie}"} if cookie is not None else {}
    url = f"/api/auth/oauth/{PROVIDER}/callback"
    return await client.get(url, params=params, headers=headers, follow_redirects=False)


async def finish(client: AsyncClient, fake: FakeProvider, **extra: str) -> Response:
    state, cookie = await start(client)
    client.cookies.clear()
    return await callback(client, cookie, state, code="the-code", **extra)


async def count(app: FastAPI, model: type[User] | type[ProviderIdentity]) -> int:
    async with app.state.sessions() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def test_unknown_provider_is_not_set_up(client: AsyncClient) -> None:
    response = await client.get("/api/auth/oauth/nobody", follow_redirects=False)
    assert response.status_code == 404
    assert response.json() == {"detail": "That sign-in is not set up."}


async def test_start_redirects_with_a_pkce_challenge_in_a_short_cookie(
    client: AsyncClient, fake: FakeProvider
) -> None:
    response = await client.get(f"/api/auth/oauth/{PROVIDER}", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("https://provider.test/authorize?state=")
    cookie = response.headers["set-cookie"].lower()
    for part in ("oauth_state=", "max-age=600", "path=/api/auth/oauth", "httponly", "samesite=lax"):
        assert part in cookie
    [(state, challenge, redirect)] = fake.started
    value = response.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
    cookie_provider, cookie_state, verifier = value.split(".")
    assert (cookie_provider, cookie_state) == (PROVIDER, state)
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    assert challenge == expected.decode()
    assert redirect == "http://localhost:3000/api/auth/oauth/fake/callback"


async def test_a_new_email_makes_a_confirmed_account_without_a_password(
    app: FastAPI, client: AsyncClient, fake: FakeProvider
) -> None:
    response = await finish(client, fake)

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert "session=" in response.headers["set-cookie"]
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert (await client.get("/api/auth/me")).json()["email_confirmed"] is True
    async with app.state.sessions() as session:
        user = await session.scalar(select(User))
        assert user is not None and user.password_hash is None
        identity = await session.scalar(select(ProviderIdentity))
        assert identity is not None
        assert (identity.provider, identity.subject) == (PROVIDER, "sub-1")
    assert fake.verifier and fake.code == "the-code"


async def test_a_state_that_does_not_match_fails(client: AsyncClient, fake: FakeProvider) -> None:
    _, cookie = await start(client)

    response = await callback(client, cookie, "other-state", code="the-code")

    assert response.status_code == 303
    assert response.headers["location"] == f"{PROBLEM}failed"
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert "session=" not in response.headers.get("set-cookie", "")


async def test_a_missing_cookie_or_state_fails(client: AsyncClient, fake: FakeProvider) -> None:
    state, cookie = await start(client)

    no_cookie = await callback(client, None, state, code="the-code")
    no_state = await callback(client, cookie, None, code="the-code")
    no_verifier = await callback(client, state, state, code="the-code")

    locations = [no_cookie, no_state, no_verifier]
    assert [item.headers["location"] for item in locations] == [f"{PROBLEM}failed"] * 3


async def test_a_sign_in_started_with_another_provider_fails(
    client: AsyncClient, fake: FakeProvider
) -> None:
    state, cookie = await start(client)
    swapped = cookie.replace(f"{PROVIDER}.", "other.", 1)

    response = await callback(client, swapped, state, code="the-code")

    assert response.headers["location"] == f"{PROBLEM}failed"
    assert "session=" not in response.headers["set-cookie"]


async def test_a_state_with_text_outside_ascii_fails_without_an_error(
    client: AsyncClient, fake: FakeProvider
) -> None:
    _, cookie = await start(client)

    response = await callback(client, cookie, "état", code="the-code")

    assert response.headers["location"] == f"{PROBLEM}failed"


async def test_cancelling_at_the_provider_is_reported(
    client: AsyncClient, fake: FakeProvider
) -> None:
    state, cookie = await start(client)
    cancelled = await callback(client, cookie, state, error="access_denied")

    state, cookie = await start(client)
    other = await callback(client, cookie, state, error="server_error")

    assert cancelled.headers["location"] == f"{PROBLEM}cancelled"
    assert other.headers["location"] == f"{PROBLEM}failed"


async def test_a_callback_without_a_code_fails(client: AsyncClient, fake: FakeProvider) -> None:
    state, cookie = await start(client)

    response = await callback(client, cookie, state)

    assert response.headers["location"] == f"{PROBLEM}failed"


async def test_an_unknown_provider_on_the_callback_fails(
    client: AsyncClient, fake: FakeProvider
) -> None:
    state, cookie = await start(client)

    response = await client.get(
        "/api/auth/oauth/nobody/callback",
        params={"state": state, "code": "c"},
        headers={"Cookie": f"oauth_state={cookie}"},
        follow_redirects=False,
    )

    assert response.headers["location"] == f"{PROBLEM}failed"


async def test_a_provider_error_is_logged_without_its_answer(
    client: AsyncClient, fake: FakeProvider, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    fake.answer = PlatformError("fake", 400, "invalid_grant")

    response = await finish(client, fake)

    assert response.headers["location"] == f"{PROBLEM}failed"
    assert "platform=fake status=400 code=invalid_grant" in caplog.text
    assert "the-code" not in caplog.text and "the-code" not in response.headers["location"]


async def test_an_unverified_email_is_refused_and_makes_no_account(
    app: FastAPI, client: AsyncClient, fake: FakeProvider
) -> None:
    fake.answer = Profile("sub-1", "new@example.com", False)

    response = await finish(client, fake)

    assert response.headers["location"] == f"{PROBLEM}unverified"
    assert await count(app, User) == 0


async def test_a_provider_without_an_email_is_unverified(
    app: FastAPI, client: AsyncClient, fake: FakeProvider
) -> None:
    fake.answer = Profile("sub-1", "", False)

    response = await finish(client, fake)

    assert response.headers["location"] == f"{PROBLEM}unverified"
    assert await count(app, User) == 0


async def test_a_known_identity_signs_in_even_when_its_email_is_not_verified(
    app: FastAPI, client: AsyncClient, fake: FakeProvider
) -> None:
    await finish(client, fake)
    fake.answer = Profile("sub-1", "changed@example.com", False)

    response = await finish(client, fake)

    assert response.headers["location"] == "/"
    assert await count(app, User) == 1


async def test_a_confirmed_account_is_linked_and_keeps_its_password_and_sessions(
    app: FastAPI, client: AsyncClient, fake: FakeProvider
) -> None:
    signed = await client.post("/api/auth/signup", json=ADA)
    old = signed.cookies["session"]
    async with app.state.sessions.begin() as session:
        await session.execute(update(User).values(email_confirmed_at=datetime.now(UTC)))
    fake.answer = Profile("sub-9", "ada@example.com", True)
    client.cookies.clear()

    response = await finish(client, fake)

    assert response.headers["location"] == "/"
    async with app.state.sessions() as session:
        user = await session.scalar(select(User))
        assert user is not None and user.password_hash is not None
        assert await session.scalar(select(func.count()).select_from(LoginSession)) == 2
    client.cookies.set("session", old)
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_a_never_confirmed_account_loses_its_access_when_a_provider_takes_it(
    app: FastAPI, client: AsyncClient, fake: FakeProvider
) -> None:
    signed = await client.post("/api/auth/signup", json=ADA)
    old_session = signed.cookies["session"]
    await client.post("/api/auth/forgot", json={"email": ADA["email"]})
    old_reset = app.state.email.sent[-1].text.split("#token=")[1].split()[0]
    client.cookies.clear()
    old_confirm = app.state.email.sent[0].text.split("#token=")[1].split()[0]
    fake.answer = Profile("sub-7", "ada@example.com", True)

    response = await finish(client, fake)

    assert response.headers["location"] == "/"
    old_password = await client.post("/api/auth/login", json=ADA)
    assert old_password.status_code == 401
    client.cookies.set("session", old_session)
    assert (await client.get("/api/auth/me")).status_code == 401
    client.cookies.clear()
    assert (
        await client.post("/api/auth/reset", json={"token": old_reset, "password": "a new one"})
    ).status_code == 400
    assert (await client.post("/api/auth/confirm", json={"token": old_confirm})).status_code == 400
    async with app.state.sessions() as session:
        user = await session.scalar(select(User))
        assert user is not None
        assert user.password_hash is None and user.email_confirmed_at is not None
        # Only the session that the provider sign-in just started is left.
        assert await session.scalar(select(func.count()).select_from(LoginSession)) == 1


async def test_parallel_callbacks_for_a_new_email_make_one_account(
    app: FastAPI, client: AsyncClient, fake: FakeProvider
) -> None:
    pairs = [await start(client) for _ in range(2)]
    client.cookies.clear()

    responses = await asyncio.gather(
        *(callback(client, cookie, state, code="c") for state, cookie in pairs)
    )

    assert [response.headers["location"] for response in responses] == ["/", "/"]
    assert await count(app, User) == 1
    assert await count(app, ProviderIdentity) == 1
