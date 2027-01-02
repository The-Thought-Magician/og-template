"""How a Table Storage call signs in, through the HTTP door: a Shared Key with its date, the account
key of a table key, a bearer token for its account, and a signed link. Each refusal says why. No
network is used.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import format_datetime

import httpx
import pytest
from fastapi import FastAPI

from app.cloud import auth, tokens
from app.cloud.auth import box, server_secret
from app.cloud.data import azure_auth, azure_cosmos_auth
from app.config import Settings
from app.models import CloudKey

from .data_azure_support import ACCOUNT, Table, door, table_key

STORAGE = "https://storage.azure.com"
PATH = f"/{ACCOUNT}/Tables"


@pytest.fixture
async def store(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Table]:
    monkeypatch.setenv("AZURE_TABLES_ENABLED", "true")
    key = await table_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        yield Table(http, key)


def reason(response: httpx.Response) -> str:
    return response.text


async def add_key(cloud: FastAPI, key: CloudKey) -> None:
    async with cloud.state.sessions.begin() as session:
        session.add(key)


def bearer(settings: Settings, claims: dict[str, str]) -> str:
    return tokens.issue(
        server_secret(settings),
        "azure",
        claims | {"tid": auth.azure_tenant(settings)},
        datetime.now(UTC),
    )


async def test_a_shared_key_call_needs_a_date(store: Table) -> None:
    got = await store.shared("GET", PATH, extra={"x-ms-date": ""})
    assert got.status_code == 403
    assert "no x-ms-date" in reason(got)


async def test_a_shared_key_date_is_a_date_close_to_the_servers_clock(store: Table) -> None:
    not_a_date = await store.shared("GET", PATH, extra={"x-ms-date": "not a date"})
    assert not_a_date.status_code == 403
    assert "not a date" in reason(not_a_date)
    long_ago = format_datetime(datetime(2000, 1, 1, tzinfo=UTC), usegmt=True)
    far = await store.shared("GET", PATH, extra={"x-ms-date": long_ago})
    assert far.status_code == 403
    assert "too far away" in reason(far)


async def test_a_shared_key_with_the_wrong_key_is_refused(store: Table) -> None:
    wrong = Table(store.http, b"x" * 64)
    got = await wrong.shared("GET", PATH)
    assert got.status_code == 403
    assert "Make sure the value is right" in reason(got)


async def test_a_shared_key_of_an_account_that_is_not_tables_is_refused(
    cloud: FastAPI, cloud_settings: Settings, store: Table
) -> None:
    raw = b"q" * 64
    await add_key(
        cloud,
        CloudKey(
            id="plain",
            cloud=azure_auth.KIND,
            secret=box(server_secret(cloud_settings)).encrypt(raw),
            settings={},
        ),
    )
    plain = Table(store.http, raw, "plain")
    got = await plain.shared("GET", "/plain/Tables")
    assert got.status_code == 403
    assert "not switched on" in reason(got)


async def test_a_shared_key_of_a_cosmos_key_or_of_no_secret_is_refused(
    cloud: FastAPI, cloud_settings: Settings, store: Table
) -> None:
    await add_key(
        cloud,
        CloudKey(id="cosmosish", cloud=azure_cosmos_auth.KIND, settings={"databases": ""}),
    )
    await add_key(
        cloud,
        CloudKey(id="nosecret", cloud=azure_auth.KIND, secret=None, settings={"tables": ""}),
    )
    cosmos_like = Table(store.http, b"c" * 64, "cosmosish")
    got = await cosmos_like.shared("GET", "/cosmosish/Tables")
    assert got.status_code == 403
    assert "not known" in reason(got)
    no_secret = Table(store.http, b"s" * 64, "nosecret")
    missing = await no_secret.shared("GET", "/nosecret/Tables")
    assert missing.status_code == 403
    assert "account key is missing" in reason(missing)


async def test_a_call_that_is_not_a_shared_key_is_refused(store: Table) -> None:
    got = await store.http.get(
        PATH,
        headers={
            "authorization": "Basic abc",
            "x-ms-date": format_datetime(datetime.now(UTC), usegmt=True),
            "x-ms-version": "2019-02-02",
            "dataserviceversion": "3.0",
        },
    )
    assert got.status_code == 403
    assert "not a Shared Key" in reason(got)


async def test_a_shared_key_must_sign_the_account_in_the_path(store: Table) -> None:
    got = await store.shared("GET", "/other/Tables")
    assert got.status_code == 403
    assert "not the one signed" in reason(got)


async def test_a_call_with_no_authentication_is_refused(store: Table) -> None:
    got = await store.http.get(
        PATH,
        headers={"x-ms-version": "2019-02-02", "dataserviceversion": "3.0"},
    )
    assert got.status_code == 403
    assert "No authentication was sent" in reason(got)


async def test_a_bearer_token_that_is_not_valid_is_refused(store: Table) -> None:
    got = await store.http.get(
        PATH, headers={"authorization": "Bearer nonsense", "dataserviceversion": "3.0"}
    )
    assert got.status_code == 401


async def test_a_bearer_token_for_another_resource_is_refused(
    cloud: FastAPI, cloud_settings: Settings, store: Table
) -> None:
    token = bearer(cloud_settings, {"key": ACCOUNT, "aud": "https://other.example"})
    got = await store.http.get(
        PATH, headers={"authorization": f"Bearer {token}", "dataserviceversion": "3.0"}
    )
    assert got.status_code == 401
    assert "another resource" in reason(got)


async def test_a_bearer_token_for_a_key_that_is_gone_or_not_tables_is_refused(
    cloud: FastAPI, cloud_settings: Settings, store: Table
) -> None:
    gone = bearer(cloud_settings, {"key": "ghost", "aud": STORAGE})
    got = await store.http.get(
        PATH, headers={"authorization": f"Bearer {gone}", "dataserviceversion": "3.0"}
    )
    assert got.status_code == 401
    assert "is gone" in reason(got)
    await add_key(
        cloud,
        CloudKey(id="notables", cloud=azure_cosmos_auth.KIND, settings={"databases": ""}),
    )
    other_kind = bearer(cloud_settings, {"key": "notables", "aud": STORAGE})
    refused = await store.http.get(
        PATH, headers={"authorization": f"Bearer {other_kind}", "dataserviceversion": "3.0"}
    )
    assert refused.status_code == 401


async def test_a_bearer_token_reads_only_the_account_it_was_given_for(
    cloud: FastAPI, cloud_settings: Settings, store: Table
) -> None:
    token = bearer(cloud_settings, {"key": ACCOUNT, "aud": STORAGE})
    headers = {"authorization": f"Bearer {token}", "dataserviceversion": "3.0"}
    other = await store.http.get("/other/Tables", headers=headers)
    assert other.status_code == 403
    assert "another account" in reason(other)


async def test_a_signed_link_is_refused_outside_the_tables_of_its_key(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_TABLES_ENABLED", "true")
    key = await table_key(cloud, cloud_settings, "prefixed", "pre")
    async with door(cloud) as http:
        client = Table(http, key, "prefixed")
        fields = client.sign("other", sp="r", se="2099-01-01T00:00:00Z")
        got = await client.link("GET", "/prefixed/other", fields)
    assert got.status_code == 403
    assert "may not use that table" in reason(got)
