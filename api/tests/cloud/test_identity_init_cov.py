"""The door of the identity calls (app/cloud/identity/__init__.py): a path that is not an identity
call is refused as a programming error, a value that Postgres cannot store is answered as a client
error, and a crash is answered as a server error without its detail. Each test calls `serve` with
a request the way the server builds it, against the test database."""

import json
import logging
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, AsyncSessionTransaction
from starlette.requests import Request as HttpRequest

from app.cloud import auth, tokens
from app.cloud.identity import Sessions, azure, serve
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    GRAPH,
    make_app,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture

USERS = "/v1.0/users"


class _Begin:
    """A savepoint in the test's session: kept when the call answers, rolled back when it fails."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.point: AsyncSessionTransaction | None = None

    async def __aenter__(self) -> AsyncSession:
        self.point = await self.session.begin_nested()
        return self.session

    async def __aexit__(self, exc_type: object, *_exc: object) -> None:
        if self.point is None:
            return
        if exc_type is None:
            await self.point.commit()
        else:
            await self.point.rollback()


class _Sessions:
    """The test's own session, so the calls see the rows the test made."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def begin(self) -> _Begin:
        return _Begin(self.session)


def _http(method: str, raw_path: str, body: bytes, headers: dict[str, str]) -> HttpRequest:
    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "method": method,
        "raw_path": raw_path.encode(),
        "path": raw_path,
        "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
    }
    return HttpRequest(scope, receive)


def _on(settings: Settings) -> Settings:
    return settings_on(settings).model_copy(update={"identity_enabled": True})


def _live_token(settings: Settings, app: dict[str, Any]) -> str:
    """An application's Graph token issued now, as the request reads the clock now."""
    claims = {
        "aud": GRAPH,
        "tid": auth.azure_tenant(settings),
        "oid": app["id"],
        "appid": app["appId"],
    }
    return tokens.issue(auth.server_secret(settings), "azure", claims, datetime.now(UTC))


async def test_a_path_that_is_not_an_identity_call_is_a_programming_error(
    session: AsyncSession, settings: Settings
) -> None:
    http = _http("GET", "/v1.0/not-a-graph-collection", b"", {})
    with pytest.raises(ValueError, match="serve is only for identity calls"):
        await serve(http, "req-1", cast(Sessions, _Sessions(session)), _on(settings))


async def test_a_value_postgres_cannot_store_is_answered_as_a_client_error(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _on(settings)
    app = await make_app(session, settings)
    token = _live_token(settings, app)
    body = json.dumps(
        {
            "accountEnabled": True,
            "displayName": "Ann\u0000",
            "mailNickname": "ann",
            "userPrincipalName": "ann@example.test",
            "passwordProfile": {"password": "a long test password"},
        }
    ).encode()
    http = _http("POST", USERS, body, {"authorization": f"Bearer {token}"})
    response = await serve(http, "req-2", cast(Sessions, _Sessions(session)), settings)
    assert response.status_code == 400
    assert json.loads(bytes(response.body))["error"]["code"] == "BadRequest"


async def test_a_crash_is_answered_as_a_server_error_without_its_detail(
    session: AsyncSession,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _on(settings)
    app = await make_app(session, settings)
    token = _live_token(settings, app)

    async def crash(_call: object) -> None:
        raise RuntimeError("the secret detail that must not leave")

    monkeypatch.setattr(azure, "answer", crash)
    http = _http("GET", USERS, b"", {"authorization": f"Bearer {token}"})
    with caplog.at_level(logging.ERROR, logger="app.cloud"):
        response = await serve(http, "req-3", cast(Sessions, _Sessions(session)), settings)
    assert response.status_code == 500
    text = bytes(response.body).decode()
    assert "The server failed. Try again." in text
    assert "secret detail" not in text
    assert "identity call failed: RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text


async def test_a_refused_call_is_answered_in_the_cloud_shape(
    session: AsyncSession, settings: Settings
) -> None:
    http = _http("GET", USERS, b"", {})
    response = await serve(http, "req-4", cast(Sessions, _Sessions(session)), _on(settings))
    assert response.status_code == 401
    assert json.loads(bytes(response.body))["error"]["code"] == "InvalidAuthenticationToken"


async def test_the_identity_calls_answer_503_while_the_switch_is_off(
    session: AsyncSession, settings: Settings
) -> None:
    switched_off = settings_on(settings)
    assert switched_off.identity_enabled is False
    http = _http("GET", USERS, b"", {})
    response = await serve(http, "req-5", cast(Sessions, _Sessions(session)), switched_off)
    assert response.status_code == 503
    assert "IDENTITY_ENABLED=true" in bytes(response.body).decode()
