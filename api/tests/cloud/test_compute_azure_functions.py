"""The Azure function app calls against the database: apps, functions and keys, one transaction
per call. The sign-in is skipped here (its token check is tested with the other Azure calls);
each handler is called with a caller that may use every name."""

import json
import os
from collections.abc import AsyncIterator, Awaitable
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused, Request
from app.cloud.compute import azure_functions as functions
from app.cloud.compute import azure_functions_items as items
from app.cloud.compute.settings_azure import AzureFunctionsSettings
from app.cloud.compute.tables_azure import CloudFunctionApp, CloudFunctionSecret
from app.config import Settings
from tests.reset import empty_tables

TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
SUB = "11111111-2222-3333-4444-555555555555"
GROUP = "rg-one"
APP = "app-one"
APPS = f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Web/sites"
NOW = datetime(2027, 1, 1, tzinfo=UTC)
CALLER = auth.Caller(key_id="k", queue_prefix=None, group_prefix=None, function_prefix="")


@pytest.fixture
async def sessions(
    tables: None, cloud_settings: Settings
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(TEST_DATABASE_URL)
    made = async_sessionmaker(engine, expire_on_commit=False)
    async with made.begin() as session:
        await empty_tables(session)
    yield made
    await engine.dispose()


async def act(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    method: str,
    path: str,
    body: object = None,
) -> Response:
    """One call, as the server would make it: one transaction, refused calls undone."""
    name, params = functions.route(path, method)
    handler = functions.HANDLERS[name][method]
    raw = b"" if body is None else json.dumps(body).encode()
    request = Request(
        method=method,
        raw_path=path,
        query="api-version=2025-05-01",
        headers={},
        body=raw,
        request_id="t",
    )
    async with sessions.begin() as session:
        call = Call(request, session, settings, NOW)
        return await handler(
            call, CALLER, str(params["sub"]), str(params["rg"]), str(params["app"]), params
        )


async def refused(work: Awaitable[object]) -> Refused:
    try:
        await work
    except Refused as error:
        return error
    raise AssertionError("the call was not refused")


def data(response: Response) -> Any:
    return json.loads(bytes(response.body))


async def make_app(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, name: str = APP
) -> None:
    site = {"location": "westus", "kind": "functionapp", "properties": {"httpsOnly": True}}
    await act(sessions, settings, "PUT", f"{APPS}/{name}", site)


async def test_app_round_trip(sessions: Any, cloud_settings: Settings) -> None:
    await make_app(sessions, cloud_settings)
    got = data(await act(sessions, cloud_settings, "GET", f"{APPS}/{APP}"))
    assert got["name"] == APP
    assert got["properties"]["httpsOnly"] is True
    await act(sessions, cloud_settings, "PATCH", f"{APPS}/{APP}", {"tags": {"env": "dev"}})
    assert data(await act(sessions, cloud_settings, "GET", f"{APPS}/{APP}"))["tags"] == {
        "env": "dev"
    }
    await act(sessions, cloud_settings, "POST", f"{APPS}/{APP}/stop")
    assert (
        data(await act(sessions, cloud_settings, "GET", f"{APPS}/{APP}"))["properties"]["state"]
        == "Stopped"
    )
    await act(sessions, cloud_settings, "DELETE", f"{APPS}/{APP}")
    missing = await refused(act(sessions, cloud_settings, "GET", f"{APPS}/{APP}"))
    assert missing.status == 404


async def test_functions_and_keys(sessions: Any, cloud_settings: Settings) -> None:
    await make_app(sessions, cloud_settings)
    fn = f"{APPS}/{APP}/functions/fn-one"
    created = await act(sessions, cloud_settings, "PUT", fn, {"properties": {"language": "python"}})
    assert created.status_code == 201
    assert (
        data(await act(sessions, cloud_settings, "GET", fn))["properties"]["language"] == "python"
    )
    keys = data(await act(sessions, cloud_settings, "POST", f"{fn}/listkeys"))
    assert "default" in keys["properties"]
    key = f"{fn}/keys/mykey1"
    await act(sessions, cloud_settings, "PUT", key, {"value": "secret-value-123"})
    assert data(await act(sessions, cloud_settings, "POST", f"{fn}/listkeys"))["properties"][
        "mykey1"
    ] == ("secret-value-123")
    await act(sessions, cloud_settings, "DELETE", key)
    assert (await refused(act(sessions, cloud_settings, "DELETE", key))).status == 404
    host = data(await act(sessions, cloud_settings, "POST", f"{APPS}/{APP}/host/default/listkeys"))
    assert host["masterKey"]
    assert "default" in host["functionKeys"]
    await act(sessions, cloud_settings, "DELETE", fn)
    assert (await refused(act(sessions, cloud_settings, "GET", fn))).status == 404


async def test_a_key_is_stored_encrypted(sessions: Any, cloud_settings: Settings) -> None:
    await make_app(sessions, cloud_settings)
    fn = f"{APPS}/{APP}/functions/fn-two"
    await act(sessions, cloud_settings, "PUT", fn, {})
    await act(sessions, cloud_settings, "PUT", f"{fn}/keys/plain1", {"value": "secret-value-456"})
    async with sessions() as session:
        rows = (await session.execute(select(CloudFunctionSecret.value_box))).scalars().all()
    assert rows and all("secret-value-456" not in row for row in rows)


async def test_a_key_outside_the_prefix_is_refused(sessions: Any, cloud_settings: Settings) -> None:
    await make_app(sessions, cloud_settings)
    other = auth.Caller(key_id="k", queue_prefix=None, group_prefix=None, function_prefix="team-")
    name, params = functions.route(f"{APPS}/{APP}", "GET")
    async with sessions.begin() as session:
        request = Request(
            method="GET",
            raw_path=f"{APPS}/{APP}",
            query="api-version=2025-05-01",
            headers={},
            body=b"",
            request_id="t",
        )
        call = Call(request, session, cloud_settings, NOW)
        error = await refused(functions.HANDLERS[name]["GET"](call, other, SUB, GROUP, APP, params))
    assert error.status == 403


async def test_the_quota_of_apps_is_enforced(
    sessions: Any, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = AzureFunctionsSettings(cloud_azure_functions=True, cloud_azure_functions_max_apps=1)
    monkeypatch.setattr(functions, "azure_functions_settings", lambda: small)
    monkeypatch.setattr(items, "azure_functions_settings", lambda: small)
    await make_app(sessions, cloud_settings, "app-first")
    error = await refused(make_app(sessions, cloud_settings, "app-second"))
    assert error.code == "QuotaExceeded"


async def test_sync_is_refused_and_a_delete_removes_the_keys(
    sessions: Any, cloud_settings: Settings
) -> None:
    await make_app(sessions, cloud_settings)
    error = await refused(act(sessions, cloud_settings, "POST", f"{APPS}/{APP}/host/default/sync"))
    assert error.code == "OperationNotSupported"
    await act(sessions, cloud_settings, "DELETE", f"{APPS}/{APP}")
    async with sessions() as session:
        apps = await session.scalar(select(func.count()).select_from(CloudFunctionApp))
        secrets = await session.scalar(select(func.count()).select_from(CloudFunctionSecret))
    assert apps == 0
    assert secrets == 0
