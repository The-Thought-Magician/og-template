"""The Google client: the grant, its access token, the calls and how they fail. Google is a fake
that answers as its documented examples do, and no request leaves the test."""

import logging
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from cryptography.fernet import InvalidToken
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from world import add_user

from app.assistant import google_api
from app.assistant.gate import Failed
from app.assistant.google_api import GONE, NO_TOKEN, NOT_CONNECTED, SCOPES, Google, Service
from app.config import Settings
from app.models import AssistantGrant

Handler = Callable[[httpx.Request], httpx.Response]
TOKEN_OK = httpx.Response(200, json={"access_token": "test-access", "expires_in": 3600})


@pytest.fixture
def google_settings(settings: Settings) -> Settings:
    settings.assistant_google_client_id = "test-client"
    settings.assistant_google_client_secret = SecretStr("test-secret")
    settings.assistant_key = SecretStr("a test key for the assistant")
    return settings


def fake(app: FastAPI, settings: Settings, handler: Handler) -> Google:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Google(http, app.state.sessions, settings)


def scripted(
    *replies: httpx.Response | Exception, token: httpx.Response = TOKEN_OK
) -> tuple[Handler, list[httpx.Request]]:
    """The token endpoint answers `token`. The API answers the replies in order, and each is
    recorded, so a test can count the tries."""
    seen: list[httpx.Request] = []
    queue = list(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(google_api.TOKEN):
            return token
        seen.append(request)
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return handler, seen


async def store(
    app: FastAPI,
    owner: UUID,
    google: Google,
    service: Service,
    refresh: str = "test-refresh",
    gone: bool = False,
) -> None:
    async with app.state.sessions.begin() as session:
        sealed = google.seal_token(refresh, service)
        session.add(AssistantGrant(user_id=owner, service=service, sealed=sealed, gone=gone))


async def grant_of(app: FastAPI, owner: UUID, service: Service) -> AssistantGrant | None:
    async with app.state.sessions() as session:
        return await session.scalar(
            select(AssistantGrant).where(
                AssistantGrant.user_id == owner, AssistantGrant.service == service
            )
        )


def test_the_consent_asks_for_one_scope_with_pkce_and_offline_access(
    app: FastAPI, google_settings: Settings
) -> None:
    google = fake(app, google_settings, scripted()[0])
    url = google.authorize_url("calendar", "the state", "the challenge", "https://x.example/cb")
    assert url.startswith(google_api.AUTHORIZE + "?")
    query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
    assert query["scope"] == SCOPES["calendar"]
    assert query["client_id"] == "test-client"
    assert query["state"] == "the state"
    assert query["code_challenge"] == "the challenge"
    assert query["code_challenge_method"] == "S256"
    assert query["access_type"] == "offline"
    assert query["prompt"] == "consent"
    assert "include_granted_scopes" not in query


def test_a_token_opens_only_for_the_service_it_was_sealed_for(
    app: FastAPI, google_settings: Settings
) -> None:
    google = fake(app, google_settings, scripted()[0])
    sealed = google.seal_token("the refresh token", "mail")
    assert "the refresh token" not in sealed
    assert google.open_token(sealed, "mail") == "the refresh token"
    with pytest.raises(InvalidToken):
        google.open_token(sealed, "calendar")


async def test_a_code_gives_a_refresh_token_with_its_scopes_or_none(
    app: FastAPI, google_settings: Settings
) -> None:
    given = httpx.Response(200, json={"refresh_token": "test-refresh", "scope": SCOPES["mail"]})
    google = fake(app, google_settings, scripted(token=given)[0])
    granted = await google.exchange("code", "verifier", "https://x.example/cb")
    assert granted == ("test-refresh", SCOPES["mail"])
    no_token = httpx.Response(200, json={"access_token": "test-access"})
    google = fake(app, google_settings, scripted(token=no_token)[0])
    assert await google.exchange("code", "verifier", "https://x.example/cb") is None
    refused = httpx.Response(400, json={"error": "invalid_grant"})
    google = fake(app, google_settings, scripted(token=refused)[0])
    assert await google.exchange("code", "verifier", "https://x.example/cb") is None


async def test_a_revoke_that_fails_does_not_raise(app: FastAPI, google_settings: Settings) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no answer")

    await fake(app, google_settings, down).revoke("test-refresh")
    answered = fake(app, google_settings, lambda request: httpx.Response(200))
    await answered.revoke("test-refresh")


async def test_a_missing_grant_says_to_connect(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    google = fake(app, google_settings, scripted()[0])
    async with app.state.sessions() as session:
        with pytest.raises(Failed) as caught:
            await google.access(session, owner, "mail")
    assert str(caught.value) == NOT_CONNECTED


async def test_a_grant_google_no_longer_accepts_says_connect_again(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    google = fake(app, google_settings, scripted()[0])
    await store(app, owner, google, "mail", gone=True)
    async with app.state.sessions() as session:
        with pytest.raises(Failed) as caught:
            await google.access(session, owner, "mail")
    assert str(caught.value) == GONE


async def test_a_grant_sealed_with_another_key_says_connect_again(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    other_key = google_settings.model_copy(update={"assistant_key": SecretStr("another key")})
    await store(app, owner, fake(app, other_key, scripted()[0]), "mail")
    google = fake(app, google_settings, scripted()[0])
    async with app.state.sessions() as session:
        with pytest.raises(Failed) as caught:
            await google.access(session, owner, "mail")
    assert str(caught.value) == GONE


async def test_google_refusing_the_grant_marks_it_gone(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    refused = httpx.Response(400, json={"error": "invalid_grant"})
    google = fake(app, google_settings, scripted(token=refused)[0])
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        with pytest.raises(Failed) as caught:
            await google.access(session, owner, "mail")
    assert str(caught.value) == GONE
    row = await grant_of(app, owner, "mail")
    assert row is not None and row.gone is True


async def test_another_token_error_is_not_taken_for_a_refusal(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    down = httpx.Response(500, json={})
    google = fake(app, google_settings, scripted(token=down)[0])
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        with pytest.raises(Failed) as caught:
            await google.access(session, owner, "mail")
    assert str(caught.value) == NO_TOKEN
    row = await grant_of(app, owner, "mail")
    assert row is not None and row.gone is False


async def test_a_read_is_tried_again_once(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    handler, seen = scripted(httpx.Response(500), httpx.Response(200, json={"ok": True}))
    google = fake(app, google_settings, handler)
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        answer = await google.call(session, owner, "mail", "GET", "users/me/profile")
    assert answer == {"ok": True}
    assert len(seen) == 2


async def test_a_read_that_fails_twice_raises(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    handler, seen = scripted(httpx.Response(500), httpx.Response(503))
    google = fake(app, google_settings, handler)
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        with pytest.raises(httpx.HTTPStatusError):
            await google.call(session, owner, "mail", "GET", "users/me/profile")
    assert len(seen) == 2


async def test_a_read_that_cannot_connect_is_tried_again_and_then_raises(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    timeout = httpx.ConnectTimeout("slow")
    handler, seen = scripted(httpx.ConnectError("down"), timeout)
    google = fake(app, google_settings, handler)
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        with pytest.raises(httpx.ConnectTimeout):
            await google.call(session, owner, "mail", "GET", "users/me/profile")
    assert len(seen) == 2


async def test_a_read_that_cannot_connect_once_is_answered_the_second_time(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    handler, _ = scripted(httpx.ConnectError("down"), httpx.Response(200, json={"n": 1}))
    google = fake(app, google_settings, handler)
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        assert await google.call(session, owner, "mail", "GET", "x") == {"n": 1}


async def test_a_write_is_never_repeated(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    handler, seen = scripted(httpx.Response(500))
    google = fake(app, google_settings, handler)
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        with pytest.raises(httpx.HTTPStatusError):
            await google.call(session, owner, "mail", "POST", "drafts", json={})
    assert len(seen) == 1
    handler, seen = scripted(httpx.ConnectError("down"))
    google = fake(app, google_settings, handler)
    async with app.state.sessions() as session:
        with pytest.raises(httpx.ConnectError):
            await google.call(session, owner, "mail", "POST", "drafts", json={})
    assert len(seen) == 1


async def test_a_refusal_is_a_failure_and_is_not_repeated(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    handler, seen = scripted(httpx.Response(403))
    google = fake(app, google_settings, handler)
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        with pytest.raises(Failed) as caught:
            await google.call(session, owner, "mail", "GET", "x")
    assert str(caught.value) == "Google refused it, status 403."
    assert len(seen) == 1


async def test_an_answer_with_no_body_is_none(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    handler, _ = scripted(httpx.Response(204))
    google = fake(app, google_settings, handler)
    await store(app, owner, google, "calendar")
    async with app.state.sessions() as session:
        assert await google.call(session, owner, "calendar", "DELETE", "x") is None


def test_the_consent_address_holds_the_client_id_and_never_the_secret(
    app: FastAPI, google_settings: Settings
) -> None:
    google = fake(app, google_settings, scripted()[0])
    url = google.authorize_url("mail", "the state", "the challenge", "https://x.example/cb")
    query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
    assert query["client_id"] == "test-client"
    assert "client_secret" not in query
    assert "test-secret" not in url


async def test_the_secret_is_in_no_log_or_error(
    app: FastAPI, owner: UUID, google_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    refused = httpx.Response(500, json={"error": "server_error"})
    google = fake(app, google_settings, scripted(token=refused)[0])
    assert await google.exchange("code", "verifier", "https://x.example/cb") is None
    handler, _ = scripted(httpx.Response(403))
    google = fake(app, google_settings, handler)
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        with pytest.raises(Failed) as caught:
            await google.call(session, owner, "mail", "GET", "threads")
    assert "test-secret" not in caplog.text
    assert "test-secret" not in str(caught.value)


async def test_a_token_that_cannot_be_got_is_a_failure_with_nothing_done(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no answer")

    tokens = (down, lambda r: httpx.Response(500), lambda r: httpx.Response(200, text="x"))
    for index, token in enumerate(tokens):
        person = await add_user(app, f"person{index}@example.com")
        google = fake(app, google_settings, token)
        await store(app, person, google, "mail")
        async with app.state.sessions() as session:
            with pytest.raises(Failed) as caught:
                await google.call(session, person, "mail", "GET", "threads")
        assert str(caught.value) == NO_TOKEN


async def test_a_token_without_an_access_token_is_a_failure(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    google = fake(app, google_settings, scripted(token=httpx.Response(200, json=[1]))[0])
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        with pytest.raises(Failed) as caught:
            await google.access(session, owner, "mail")
    assert str(caught.value) == NO_TOKEN


async def test_a_token_is_kept_until_a_minute_before_it_ends(
    app: FastAPI,
    owner: UUID,
    google_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(google_api, "monotonic", lambda: clock[0])
    token_calls: list[str] = []

    def counting(request: httpx.Request) -> httpx.Response:
        token_calls.append(str(request.url))
        return httpx.Response(200, json={"access_token": "test-access", "expires_in": 3600})

    google = fake(app, google_settings, counting)
    await store(app, owner, google, "mail")
    async with app.state.sessions() as session:
        assert await google.access(session, owner, "mail") == "test-access"
        clock[0] += 3500
        assert await google.access(session, owner, "mail") == "test-access"
        assert len(token_calls) == 1
        clock[0] += 100
        assert await google.access(session, owner, "mail") == "test-access"
    assert len(token_calls) == 2


async def test_a_token_is_per_person_and_service_and_dropped_on_forget(
    app: FastAPI, owner: UUID, google_settings: Settings
) -> None:
    token_calls: list[str] = []

    def counting(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(google_api.TOKEN):
            token_calls.append(str(request.url))
            return httpx.Response(200, json={"access_token": "test-access", "expires_in": 3600})
        raise AssertionError("no service call in this test")

    google = fake(app, google_settings, counting)
    other = await add_user(app, "other@example.com")
    await store(app, owner, google, "mail")
    await store(app, owner, google, "calendar")
    await store(app, other, google, "mail")
    async with app.state.sessions() as session:
        pairs: list[tuple[UUID, Service]] = [(owner, "mail"), (owner, "calendar"), (other, "mail")]
        for person, service in pairs:
            await google.access(session, person, service)
        assert len(token_calls) == 3
        await google.access(session, owner, "mail")
        assert len(token_calls) == 3
        google.forget(owner, "mail")
        await google.access(session, owner, "mail")
        assert len(token_calls) == 4
