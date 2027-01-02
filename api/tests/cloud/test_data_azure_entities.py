"""Table Storage entities and tables at their edges: keys that do not match their address, writes to
entities that are not there, a prefix that keeps a key to its own tables, a query that runs out of
time, and the addresses that no table call takes. No network is used.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.data import azure_tables
from app.cloud.data.tables_azure import AzureEntity
from app.config import Settings

from .data_azure_support import ACCOUNT, Table, door, table_key

PEOPLE = f"/{ACCOUNT}/people"
STAMP = datetime(2027, 1, 1, tzinfo=UTC)


@pytest.fixture
async def store(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Table]:
    monkeypatch.setenv("AZURE_TABLES_ENABLED", "true")
    key = await table_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        client = Table(http, key)
        made = await client.shared("POST", f"/{ACCOUNT}/Tables", {"TableName": "people"})
        assert made.status_code == 201, made.text
        yield client


def code(response: httpx.Response) -> str:
    return response.headers.get("x-ms-error-code", "")


def entity_path(pk: str, rk: str) -> str:
    return f"{PEOPLE}(PartitionKey='{pk}',RowKey='{rk}')"


async def test_a_body_whose_keys_differ_from_the_address_is_refused(store: Table) -> None:
    body = {"PartitionKey": "p", "RowKey": "2"}
    got = await store.shared("PUT", entity_path("p", "1"), body)
    assert got.status_code == 400
    assert code(got) == "InvalidInput"


async def test_a_merge_to_a_missing_entity_is_not_found(store: Table) -> None:
    got = await store.shared("MERGE", entity_path("p", "1"), {"age": 3}, extra={"if-match": "*"})
    assert got.status_code == 404
    assert code(got) == "ResourceNotFound"


async def test_a_delete_of_a_missing_entity_is_not_found(store: Table) -> None:
    got = await store.shared("DELETE", entity_path("p", "1"), extra={"if-match": "*"})
    assert got.status_code == 404


async def test_a_query_that_runs_out_of_time_gives_the_rows_it_read(
    store: Table, cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_DATA_QUERY_SECONDS", "0.000001")
    async with cloud.state.sessions.begin() as session:
        for number in range(600):
            session.add(
                AzureEntity(
                    account=ACCOUNT,
                    table_name="people",
                    partition_key="p",
                    row_key=f"{number:05d}",
                    stamp=STAMP,
                    props={"n": ["Edm.Int32", number]},
                )
            )
    got = await store.shared("GET", f"{PEOPLE}()")
    assert got.status_code == 200, got.text
    assert 0 < len(got.json()["value"]) < 600
    assert "x-ms-continuation-NextRowKey" in got.headers


async def test_a_key_with_a_prefix_makes_only_tables_with_it(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_TABLES_ENABLED", "true")
    key = await table_key(cloud, cloud_settings, "prefixed", "pre")
    async with door(cloud) as http:
        client = Table(http, key, "prefixed")
        refused = await client.shared("POST", "/prefixed/Tables", {"TableName": "other"})
        assert refused.status_code == 403
        assert code(refused) == "AuthorizationFailure"
        made = await client.shared("POST", "/prefixed/Tables", {"TableName": "preOne"})
        assert made.status_code == 201, made.text


async def test_an_insert_body_must_be_a_json_object(store: Table) -> None:
    got = await store.shared("POST", PEOPLE, [1])
    assert got.status_code == 400
    assert code(got) == "InvalidInput"


def test_a_table_address_has_a_table_or_an_account_and_a_table_only() -> None:
    headers = {"dataserviceversion": "3.0"}
    assert azure_tables.matches("/acct/people", "", headers)
    assert not azure_tables.matches("/acct/people/extra", "", headers)
    assert not azure_tables.matches("/acct", "", {})


async def test_an_entity_body_that_is_not_an_object_is_refused(store: Table) -> None:
    got = await store.shared("PUT", entity_path("p", "1"), [1])
    assert got.status_code == 400
    assert code(got) == "InvalidInput"
