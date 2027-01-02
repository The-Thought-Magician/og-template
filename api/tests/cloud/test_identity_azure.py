"""Tests of the Microsoft Graph applications and the Entra token address for them.

They run against the test database, as the other cloud tests do, and they need the two identity
settings in Settings.
"""

import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.cloud import auth, tokens
from app.cloud.auth import box
from app.cloud.call import Call, Refused, Request
from app.cloud.identity import azure, azure_apps, azure_odata, azure_token
from app.cloud.identity.tables_azure import EntraApp, EntraAppSecret
from app.config import Settings

NOW = datetime(2030, 1, 1, tzinfo=UTC)
TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
GRAPH = "/v1.0/applications"
FIELDS = frozenset({"displayName", "appId"})


def _settings(settings: Settings, enabled: bool = True) -> Settings:
    return settings.model_copy(
        update={
            "cloud_secret": SecretStr("a long test secret for the identity calls"),
            "cloud_public_url": "https://cloud.test",
            "identity_azure_enabled": enabled,
        }
    )


def _call(
    session: AsyncSession,
    settings: Settings,
    method: str,
    path: str,
    body: object = None,
    query: str = "",
    token: str | None = None,
    raw: bytes | None = None,
) -> Call:
    headers = {"content-type": "application/json", "host": "cloud.test"}
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    payload = raw if raw is not None else json.dumps(body or {}).encode()
    request = Request(method, path, query, headers, payload, "req-test")
    return Call(request=request, session=session, settings=settings, now=NOW)


@pytest.fixture
async def session(tables: None) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.connect() as connection:
        trans = await connection.begin()
        yield AsyncSession(bind=connection, expire_on_commit=False)
        await trans.rollback()
    await engine.dispose()


def test_the_graph_paths_are_claimed_and_others_are_not() -> None:
    assert azure.matches("/v1.0/applications", {})
    assert azure.matches("/v1.0/users", {})
    assert not azure.matches("/v2.0/applications", {})
    assert not azure.matches("/secrets", {})


def test_a_filter_is_read_and_a_bad_one_is_refused() -> None:
    clauses = azure_odata.parse_filter("displayName eq 'a ''b'''", FIELDS)
    assert clauses[0].value == "a 'b'"
    prefix = azure_odata.parse_filter("startswith(displayName,'sh')", FIELDS)
    assert prefix[0].op == "startswith"
    with pytest.raises(Refused) as bad:
        azure_odata.parse_filter("password eq 'x'", FIELDS)
    assert bad.value.status == 400
    with pytest.raises(Refused):
        azure_odata.parse_filter("displayName ne 'x'", FIELDS)
    with pytest.raises(Refused):
        azure_odata.parse_filter("displayName eq x", FIELDS)


def test_the_page_limits_are_enforced(settings: Settings) -> None:
    config = _settings(settings)
    call = _call(None, config, "GET", GRAPH, query="$top=1000")  # type: ignore[arg-type]
    with pytest.raises(Refused):
        azure_odata.read_page(call, FIELDS, FIELDS, FIELDS)


def test_the_error_body_has_the_code_and_the_message() -> None:
    response = azure.render(Refused("Request_BadRequest", "No.", 400), "req-1")
    body = json.loads(bytes(response.body))
    assert response.status_code == 400
    assert body["error"] == {
        "code": "Request_BadRequest",
        "message": "No.",
        "innerError": {"request-id": "req-1", "client-request-id": "req-1"},
    }


async def test_calls_are_refused_while_the_identity_calls_are_off(
    session: AsyncSession, settings: Settings
) -> None:
    call = _call(session, _settings(settings, enabled=False), "GET", GRAPH)
    with pytest.raises(Refused) as off:
        await azure.answer(call)
    assert off.value.status == 503


async def test_a_bearer_token_is_needed_for_a_graph_call(
    session: AsyncSession, settings: Settings
) -> None:
    call = _call(session, _settings(settings), "GET", GRAPH)
    with pytest.raises(Refused) as missing:
        await azure.answer(call)
    assert missing.value.status == 401


def test_only_the_built_graph_collections_are_claimed() -> None:
    """The router claims the built Graph collections and the directory ones; any other path is left
    to the rest of the cloud, which answers its own 404."""
    for path in (
        "/v1.0/users",
        "/v1.0/groups/x/memberOf",
        "/v1.0/directory/deletedItems/x/restore",
        "/v1.0/me",
    ):
        assert azure.matches(path, {})
    for path in ("/v1.0/photos", "/v1.0/x"):
        assert not azure.matches(path, {})


async def test_an_application_round_trips_with_its_secret(
    session: AsyncSession, settings: Settings
) -> None:
    config = _settings(settings)
    made = await azure_apps.create_app(
        _call(session, config, "POST", GRAPH, {"displayName": "Shop sync"})
    )
    app_json = json.loads(bytes(made.body))
    assert made.status_code == 201
    app_id = app_json["id"]
    token = tokens.issue(
        auth.server_secret(config),
        "azure",
        {
            "oid": app_id,
            "appid": app_json["appId"],
            "aud": azure_token.GRAPH_AUDIENCE,
            "tid": auth.azure_tenant(config),
        },
        NOW,
    )
    secret = await azure_apps.add_password(
        _call(
            session,
            config,
            "POST",
            f"{GRAPH}/{app_id}/addPassword",
            {"passwordCredential": {}},
            token=token,
        ),
        app_id,
    )
    text = json.loads(bytes(secret.body))["secretText"]
    assert len(text) > 20
    listed = await azure_apps.list_apps(
        _call(
            session, config, "GET", GRAPH, query="$filter=displayName eq 'Shop sync'", token=token
        )
    )
    items = json.loads(bytes(listed.body))["value"]
    assert len(items) == 1
    assert "secretText" not in json.dumps(items)
    assert (await session.get(EntraApp, app_id)) is not None
    await session.flush()
    rows = await session.execute(EntraAppSecret.__table__.select())
    assert len(rows.all()) == 1


async def test_a_client_secret_gets_a_graph_token_only_when_it_is_right(
    session: AsyncSession, settings: Settings
) -> None:
    config = _settings(settings)
    made = await azure_apps.create_app(
        _call(session, config, "POST", GRAPH, {"displayName": "Client"})
    )
    app_id = json.loads(bytes(made.body))["id"]
    client = json.loads(bytes(made.body))["appId"]
    token = tokens.issue(
        auth.server_secret(config),
        "azure",
        {
            "oid": app_id,
            "appid": client,
            "aud": azure_token.GRAPH_AUDIENCE,
            "tid": auth.azure_tenant(config),
        },
        NOW,
    )
    added = await azure_apps.add_password(
        _call(
            session,
            config,
            "POST",
            f"{GRAPH}/{app_id}/addPassword",
            {"passwordCredential": {}},
            token=token,
        ),
        app_id,
    )
    text = json.loads(bytes(added.body))["secretText"]
    form = {
        "grant_type": "client_credentials",
        "scope": azure_token.GRAPH_SCOPE,
        "client_id": client,
        "client_secret": text,
    }
    tenant = auth.azure_tenant(config)
    body = urlencode(form).encode()
    ok = _call(session, config, "POST", f"/{tenant}/oauth2/v2.0/token", raw=body)
    response = await azure_token.token(ok, tenant)
    assert response.status_code == 200
    wrong = dict(form, client_secret="not the secret")
    bad = _call(
        session, config, "POST", f"/{tenant}/oauth2/v2.0/token", raw=urlencode(wrong).encode()
    )
    refused = await azure_token.token(bad, tenant)
    assert refused.status_code == 401
    vault = dict(form, scope="https://vault.azure.net/.default")
    other = _call(
        session, config, "POST", f"/{tenant}/oauth2/v2.0/token", raw=urlencode(vault).encode()
    )
    assert (await azure_token.token(other, tenant)).status_code == 400


async def test_an_expired_secret_is_no_use(session: AsyncSession, settings: Settings) -> None:
    config = _settings(settings)
    made = await azure_apps.create_app(
        _call(session, config, "POST", GRAPH, {"displayName": "Old"})
    )
    app_id = json.loads(bytes(made.body))["id"]
    secret = box(auth.server_secret(config)).encrypt(b"old")  # ended before the call's clock
    session.add(
        EntraAppSecret(
            key_id="k1",
            app_object_id=app_id,
            hint="old",
            start_at=NOW - timedelta(days=2),
            end_at=NOW - timedelta(days=1),
            secret=secret,
        )
    )
    await session.flush()
    assert (
        await azure_token._secret_matches(_call(session, config, "GET", GRAPH), app_id, b"old")
        is False
    )
    with pytest.raises(Refused):
        await azure_apps.get_app(_call(session, config, "GET", GRAPH), "missing-app")
