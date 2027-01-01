"""Connecting and disconnecting the assistant's Google grants. Google is a fake."""

from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from world import OWNER, add_user, sign_in

from app.assistant import google_api
from app.assistant.google_api import SCOPES, Google, Service
from app.assistant.google_routes import COOKIE, NEEDS_KEY, NOT_SET_UP
from app.config import Settings
from app.models import AssistantGrant

BASE = "/api/assistant/google"
FAKE_REFRESH = "test-refresh"
SCOPE_ALL = " ".join(SCOPES.values())


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.assistant_google_client_id = "test-client"
    settings.assistant_google_client_secret = SecretStr("test-secret")
    settings.assistant_key = SecretStr("a test key for the assistant")
    return settings


@pytest.fixture
def revokes() -> list[str]:
    return []


@pytest.fixture
def token_reply() -> list[httpx.Response | Exception]:
    return [httpx.Response(200, json={"refresh_token": FAKE_REFRESH, "scope": SCOPE_ALL})]


@pytest.fixture
def fake_google(
    app: FastAPI, revokes: list[str], token_reply: list[httpx.Response | Exception]
) -> None:
    """Google's token and revoke endpoints. The token reply is the one in `token_reply`."""

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(google_api.REVOKE):
            revokes.append(request.content.decode().split("=", 1)[1])
            return httpx.Response(200, json={})
        reply = token_reply[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def grants(app: FastAPI, owner: UUID) -> list[AssistantGrant]:
    async with app.state.sessions() as session:
        rows = await session.scalars(select(AssistantGrant).where(AssistantGrant.user_id == owner))
        return list(rows)


async def keep(app: FastAPI, owner: UUID, service: Service, gone: bool = False) -> None:
    google = Google(app.state.http, app.state.sessions, app.state.settings)
    async with app.state.sessions.begin() as session:
        sealed = google.seal_token(FAKE_REFRESH, service)
        session.add(AssistantGrant(user_id=owner, service=service, sealed=sealed, gone=gone))


async def signed_in(app: FastAPI, client: AsyncClient) -> UUID:
    owner = await add_user(app, OWNER)
    sign_in(client, OWNER)
    return owner


async def test_only_the_owner_may_connect(app: FastAPI, client: AsyncClient) -> None:
    await add_user(app, "ada@example.com")
    sign_in(client, "ada@example.com")
    assert (await client.get(f"{BASE}/start", params={"service": "mail"})).status_code == 404
    assert (await client.get(BASE)).status_code == 404
    assert (await client.get(f"{BASE}/callback")).status_code == 404
    assert (await client.delete(f"{BASE}/mail")).status_code == 404


async def test_start_is_refused_without_a_google_client(
    app: FastAPI, client: AsyncClient, settings: Settings
) -> None:
    await signed_in(app, client)
    settings.assistant_google_client_id = None
    response = await client.get(f"{BASE}/start", params={"service": "mail"})
    assert response.status_code == 404
    assert response.json()["detail"] == NOT_SET_UP


async def test_start_is_refused_without_the_key(
    app: FastAPI, client: AsyncClient, settings: Settings
) -> None:
    await signed_in(app, client)
    settings.assistant_key = SecretStr("")
    response = await client.get(f"{BASE}/start", params={"service": "mail"})
    assert response.status_code == 409
    assert response.json()["detail"] == NEEDS_KEY


async def test_start_sends_the_person_to_google_with_the_state_in_a_cookie(
    app: FastAPI, client: AsyncClient
) -> None:
    await signed_in(app, client)
    response = await client.get(f"{BASE}/start", params={"service": "calendar"})
    assert response.status_code == 303
    location = httpx.URL(response.headers["location"])
    assert str(location).startswith(google_api.AUTHORIZE)
    assert location.params["scope"] == google_api.SCOPES["calendar"]
    assert location.params["redirect_uri"].endswith("/api/assistant/google/callback")
    cookie = response.cookies.get(COOKIE)
    assert cookie is not None
    service, state, verifier = cookie.split(".")
    assert (service, state) == ("calendar", location.params["state"])
    assert location.params["code_challenge"] != verifier


async def test_a_callback_without_the_cookie_fails(app: FastAPI, client: AsyncClient) -> None:
    await signed_in(app, client)
    response = await client.get(f"{BASE}/callback", params={"code": "c", "state": "s"})
    assert response.headers["location"] == "/assistant?google=failed"


async def test_a_callback_with_another_state_fails(app: FastAPI, client: AsyncClient) -> None:
    await signed_in(app, client)
    client.cookies.set(COOKIE, "mail.expected.verifier")
    response = await client.get(
        f"{BASE}/callback", params={"code": "c", "state": "other"}, follow_redirects=False
    )
    assert response.headers["location"] == "/assistant?google=failed"


async def test_a_callback_without_a_state_fails(app: FastAPI, client: AsyncClient) -> None:
    await signed_in(app, client)
    client.cookies.set(COOKIE, "mail.expected.verifier")
    response = await client.get(f"{BASE}/callback", params={"code": "c"})
    assert response.headers["location"] == "/assistant?google=failed"


async def test_a_cancelled_connection_says_so(app: FastAPI, client: AsyncClient) -> None:
    await signed_in(app, client)
    client.cookies.set(COOKIE, "mail.same.verifier")
    response = await client.get(
        f"{BASE}/callback", params={"state": "same", "error": "access_denied"}
    )
    assert response.headers["location"] == "/assistant?google=cancelled"


async def test_a_callback_with_another_error_or_no_code_fails(
    app: FastAPI, client: AsyncClient
) -> None:
    await signed_in(app, client)
    client.cookies.set(COOKIE, "mail.same.verifier")
    other = await client.get(f"{BASE}/callback", params={"state": "same", "error": "x"})
    assert other.headers["location"] == "/assistant?google=failed"
    no_code = await client.get(f"{BASE}/callback", params={"state": "same"})
    assert no_code.headers["location"] == "/assistant?google=failed"


@pytest.mark.parametrize(
    "reply",
    [httpx.Response(200, json={"access_token": "only"}), httpx.ConnectError("down")],
)
async def test_a_callback_google_does_not_complete_fails(
    app: FastAPI, client: AsyncClient, reply: httpx.Response | Exception
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(reply, Exception):
            raise reply
        return reply

    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    owner = await signed_in(app, client)
    client.cookies.set(COOKIE, "mail.same.verifier")
    response = await client.get(f"{BASE}/callback", params={"state": "same", "code": "c"})
    assert response.headers["location"] == "/assistant?google=failed"
    assert await grants(app, owner) == []


async def test_a_connected_grant_is_sealed_and_shown_as_connected(
    app: FastAPI, client: AsyncClient, fake_google: None
) -> None:
    owner = await signed_in(app, client)
    start = await client.get(f"{BASE}/start", params={"service": "mail"})
    state = start.cookies[COOKIE].split(".")[1]
    client.cookies.set(COOKIE, start.cookies[COOKIE])
    response = await client.get(f"{BASE}/callback", params={"state": state, "code": "c"})
    assert response.headers["location"] == "/assistant?google=mail-connected"
    (row,) = await grants(app, owner)
    assert row.service == "mail" and row.gone is False
    assert FAKE_REFRESH not in row.sealed
    status = await client.get(BASE)
    assert status.json()["ready"] is True
    assert {item["service"]: item["connected"] for item in status.json()["grants"]} == {
        "mail": True,
        "calendar": False,
    }


async def test_connecting_again_clears_a_gone_grant(
    app: FastAPI, client: AsyncClient, fake_google: None
) -> None:
    owner = await signed_in(app, client)
    await keep(app, owner, "mail", gone=True)
    client.cookies.set(COOKIE, "mail.same.verifier")
    response = await client.get(f"{BASE}/callback", params={"state": "same", "code": "c"})
    assert response.headers["location"] == "/assistant?google=mail-connected"
    (row,) = await grants(app, owner)
    assert row.gone is False


async def test_disconnect_revokes_at_google_and_deletes(
    app: FastAPI, client: AsyncClient, fake_google: None, revokes: list[str]
) -> None:
    owner = await signed_in(app, client)
    await keep(app, owner, "mail")
    response = await client.delete(f"{BASE}/mail")
    assert response.json() == {"service": "mail", "connected": False, "gone": False}
    assert len(revokes) == 1
    assert await grants(app, owner) == []


async def test_disconnect_deletes_even_when_google_does_not_answer(
    app: FastAPI, client: AsyncClient
) -> None:
    owner = await signed_in(app, client)
    await keep(app, owner, "mail")

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(down))
    response = await client.delete(f"{BASE}/mail")
    assert response.status_code == 200
    assert await grants(app, owner) == []


async def test_disconnect_of_a_gone_grant_does_not_ask_google(
    app: FastAPI, client: AsyncClient, fake_google: None, revokes: list[str]
) -> None:
    owner = await signed_in(app, client)
    await keep(app, owner, "calendar", gone=True)
    await client.delete(f"{BASE}/calendar")
    assert revokes == []
    assert await grants(app, owner) == []


async def test_disconnect_of_a_grant_that_cannot_be_opened_only_deletes(
    app: FastAPI, client: AsyncClient, fake_google: None, revokes: list[str]
) -> None:
    owner = await signed_in(app, client)
    async with app.state.sessions.begin() as session:
        session.add(AssistantGrant(user_id=owner, service="mail", sealed="not sealed"))
    response = await client.delete(f"{BASE}/mail")
    assert response.status_code == 200
    assert revokes == []
    assert await grants(app, owner) == []


async def test_disconnect_with_nothing_connected_is_quiet(
    app: FastAPI, client: AsyncClient, fake_google: None
) -> None:
    await signed_in(app, client)
    response = await client.delete(f"{BASE}/calendar")
    assert response.json() == {"service": "calendar", "connected": False, "gone": False}


async def test_the_service_must_be_mail_or_calendar(app: FastAPI, client: AsyncClient) -> None:
    await signed_in(app, client)
    assert (await client.delete(f"{BASE}/drive")).status_code == 422
    assert (await client.get(f"{BASE}/start", params={"service": "drive"})).status_code == 422


async def test_status_says_when_google_is_not_ready(
    app: FastAPI, client: AsyncClient, settings: Settings
) -> None:
    await signed_in(app, client)
    settings.assistant_key = SecretStr("")
    body = (await client.get(BASE)).json()
    assert body == {
        "ready": False,
        "grants": [
            {"service": "mail", "connected": False, "gone": False},
            {"service": "calendar", "connected": False, "gone": False},
        ],
    }


async def test_a_callback_for_a_service_that_does_not_exist_fails(
    app: FastAPI, client: AsyncClient
) -> None:
    await signed_in(app, client)
    client.cookies.set(COOKIE, "drive.same.verifier")
    response = await client.get(f"{BASE}/callback", params={"state": "same", "code": "c"})
    assert response.headers["location"] == "/assistant?google=failed"


async def test_disconnect_drops_the_token_kept_for_the_person(
    app: FastAPI, client: AsyncClient, fake_google: None, revokes: list[str]
) -> None:
    owner = await signed_in(app, client)
    await keep(app, owner, "mail")
    google_api._tokens[(owner, "mail")] = ("sealed", "test-access", float("inf"))
    await client.delete(f"{BASE}/mail")
    assert (owner, "mail") not in google_api._tokens


async def test_a_grant_without_the_scope_asked_for_is_not_saved(
    app: FastAPI, client: AsyncClient
) -> None:
    owner = await signed_in(app, client)
    start = await client.get(f"{BASE}/start", params={"service": "mail"})
    state = start.cookies[COOKIE].split(".")[1]
    client.cookies.set(COOKIE, start.cookies[COOKIE])
    given = httpx.Response(200, json={"refresh_token": FAKE_REFRESH, "scope": SCOPES["calendar"]})
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: given))
    response = await client.get(f"{BASE}/callback", params={"state": state, "code": "c"})
    assert response.headers["location"] == "/assistant?google=mail-not-ticked"
    assert await grants(app, owner) == []
