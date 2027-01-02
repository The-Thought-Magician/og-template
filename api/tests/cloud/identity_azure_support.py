"""Helpers of the Entra identity call tests: the settings with the Entra calls on, a Call built the
way a request builds it, the Graph calls through the server's door, and the sign-in pages read the
way a browser reads them. The database is the test database; no network is called."""

import base64
import hashlib
import json
import os
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from starlette.responses import Response

from app.cloud import auth, tokens
from app.cloud.call import Call, Request
from app.cloud.identity import azure, azure_apps, azure_users
from app.cloud.identity.google_totp import STEP_SECONDS, code_at
from app.config import Settings

NOW = datetime(2030, 1, 1, tzinfo=UTC)
TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
GRAPH = "https://graph.microsoft.com"
REDIRECT = "https://app.test/cb"
VERIFIER = "a long test verifier for the pkce check of the sign-in"
UPN = "ann@example.test"
PASSWORD = "a long test password"


def settings_on(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "cloud_secret": SecretStr("a long test secret for the identity calls"),
            "cloud_public_url": "https://cloud.test",
            "identity_azure_enabled": True,
        }
    )


def call(
    session: AsyncSession,
    settings: Settings,
    method: str,
    raw_path: str,
    *,
    query: str = "",
    body: object = None,
    raw: bytes = b"",
    headers: dict[str, str] | None = None,
    now: datetime = NOW,
    mailer: Any = None,
) -> Call:
    head = {"host": "cloud.test", "content-type": "application/json", **(headers or {})}
    payload = raw or (b"" if body is None else json.dumps(body).encode())
    request = Request(method, raw_path, query, head, payload, "req-test")
    return Call(request=request, session=session, settings=settings, now=now, mailer=mailer)


async def graph(
    session: AsyncSession,
    settings: Settings,
    method: str,
    path: str,
    *,
    body: object = None,
    raw: bytes = b"",
    query: str = "",
    token: str | None = None,
    headers: dict[str, str] | None = None,
    now: datetime = NOW,
) -> Response:
    """One Graph call through the dispatcher, as a request reaches it."""
    head = {} if token is None else {"authorization": f"Bearer {token}"}
    head |= headers or {}
    return await azure.answer(
        call(
            session, settings, method, path, query=query, body=body, raw=raw, headers=head, now=now
        )
    )


def data(response: Response) -> dict[str, Any]:
    return json.loads(bytes(response.body))


def text_of(response: Response) -> str:
    return bytes(response.body).decode()


def graph_token(settings: Settings, claims: dict[str, Any]) -> str:
    base = {"aud": GRAPH, "tid": auth.azure_tenant(settings)}
    return tokens.issue(auth.server_secret(settings), "azure", base | claims, NOW)


def app_token(settings: Settings, app_object_id: str, app_id: str) -> str:
    return graph_token(settings, {"oid": app_object_id, "appid": app_id})


def person_token(settings: Settings, user_id: str, app_id: str) -> str:
    claims = {"sub": user_id, "oid": user_id, "appid": app_id, "scp": "User.Read", "upn": UPN}
    return graph_token(settings, claims)


async def make_app(
    session: AsyncSession, settings: Settings, redirects: tuple[str, ...] = (REDIRECT,)
) -> dict[str, Any]:
    """An application of this tenant, made with its redirect addresses; returns its Graph form."""
    body = {"displayName": "Shop", "web": {"redirectUris": list(redirects)}}
    response = await azure_apps.run(
        call(session, settings, "POST", "/v1.0/applications", body=body), []
    )
    assert response.status_code == 201
    return data(response)


async def make_user(
    session: AsyncSession, settings: Settings, name: str = "Ann", upn: str = UPN
) -> str:
    """A person with a password and an enabled account; returns the user id."""
    body = {
        "accountEnabled": True,
        "displayName": name,
        "mailNickname": name.lower(),
        "userPrincipalName": upn,
        "passwordProfile": {"password": PASSWORD},
    }
    response = await azure_users.run(call(session, settings, "POST", "/v1.0/users", body=body), [])
    return data(response)["id"]


def challenge() -> str:
    digest = hashlib.sha256(VERIFIER.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def authorize_path(tenant: str) -> str:
    return f"/{tenant}/oauth2/v2.0/authorize"


def authorize_query(app_id: str, **extra: str) -> str:
    fields = {
        "client_id": app_id,
        "redirect_uri": REDIRECT,
        "response_type": "code",
        "scope": "openid",
        "code_challenge": challenge(),
        "code_challenge_method": "S256",
        "state": "xyz",
        "nonce": "n-1",
    }
    return urlencode(fields | extra)


async def authorize(
    session: AsyncSession, settings: Settings, app_id: str, now: datetime = NOW, **extra: str
) -> Response:
    """The browser's authorize address: the password page, or a refusal."""
    path = authorize_path(auth.azure_tenant(settings))
    query = authorize_query(app_id, **extra)
    return await azure.answer(call(session, settings, "GET", path, query=query, now=now))


async def post_form(
    session: AsyncSession,
    settings: Settings,
    path: str,
    fields: dict[str, str],
    now: datetime = NOW,
    mailer: Any = None,
) -> Response:
    """A page's form, posted to its address the way a browser posts it."""
    raw = urlencode(fields).encode()
    headers = {"content-type": "application/x-www-form-urlencoded"}
    request = call(
        session, settings, "POST", path, raw=raw, headers=headers, now=now, mailer=mailer
    )
    return await azure.answer(request)


def pending_of(response: Response) -> str:
    """The signed state that a page carries in its hidden `pending` field."""
    found = re.search(r'name="pending" value="([^"]+)"', text_of(response))
    assert found is not None, "the page has no pending state"
    return found.group(1)


def shown_secret(response: Response) -> str:
    """The authenticator key a second-step page shows once."""
    found = re.search(r"<code>([A-Z2-7]+)</code>", text_of(response))
    assert found is not None, "the page shows no key"
    return found.group(1)


def totp_now(secret_b32: str, now: datetime = NOW) -> str:
    padded = secret_b32 + "=" * (-len(secret_b32) % 8)
    return code_at(base64.b32decode(padded), int(now.timestamp()) // STEP_SECONDS)


def query_of(location: str) -> dict[str, str]:
    """The query of a redirect address, as a dict."""
    return dict(parse_qsl(urlsplit(location).query, keep_blank_values=True))


@pytest.fixture
async def session(tables: None) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.connect() as connection:
        trans = await connection.begin()
        yield AsyncSession(bind=connection, expire_on_commit=False)
        await trans.rollback()
    await engine.dispose()
