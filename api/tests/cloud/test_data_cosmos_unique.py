"""Unique key constraints of a Cosmos container, through the HTTP door to the database.

A document may not repeat a value of a constraint within its partition. A missing path counts as
null, values are case-sensitive, a composite constraint covers all its paths, and two writers at
once get one 201 and one 409 for the same value.
"""

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import format_datetime
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.data import azure_cosmos_auth, azure_cosmos_unique, azure_keys
from app.cloud.data.azure_errors import Failure
from app.cloud.data.tables_azure import AzureItem
from app.config import Settings

ACCOUNT = "uniq-acct"
POLICY = {"uniqueKeys": [{"paths": ["/email"]}, {"paths": ["/first", "/last"]}]}
DOCS = "/dbs/d1/colls/people/docs"


class Master:
    """A client signed with the master key, as the Cosmos SDK signs its calls."""

    def __init__(self, http: httpx.AsyncClient, key: bytes) -> None:
        self.http = http
        self.key = key

    async def send(
        self,
        method: str,
        path: str,
        rtype: str,
        link: str,
        body: dict | None = None,
        partition: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> httpx.Response:
        x_date = format_datetime(datetime.now(UTC), usegmt=True)
        sig = azure_cosmos_auth.master_signature(self.key, method, rtype, link, x_date, "")
        headers = {
            "host": f"{ACCOUNT}.documents.azure.com",
            "x-ms-date": x_date,
            "x-ms-version": "2018-12-31",
            "authorization": quote(f"type=master&ver=1.0&sig={sig}", safe=""),
        }
        content = b""
        if body is not None:
            content = json.dumps(body).encode()
            headers["content-type"] = "application/json"
        if partition is not None:
            headers["x-ms-documentdb-partitionkey"] = json.dumps([partition])
        headers |= extra or {}
        return await self.http.request(method, path, content=content, headers=headers)


@pytest.fixture
async def cosmos(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Master]:
    monkeypatch.setenv("AZURE_COSMOS_ENABLED", "true")
    async with cloud.state.sessions.begin() as session:
        text = await azure_keys.make_cosmos(session, cloud_settings, ACCOUNT, "")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        client = Master(http, base64.b64decode(text))
        assert (await client.send("POST", "/dbs", "dbs", "", {"id": "d1"})).status_code == 201
        body = {
            "id": "people",
            "partitionKey": {"paths": ["/tenant"], "kind": "Hash", "version": 2},
            "uniqueKeyPolicy": POLICY,
        }
        made = await client.send("POST", "/dbs/d1/colls", "colls", "dbs/d1", body)
        assert made.status_code == 201, made.text
        yield client


def person(doc_id: str, tenant: str = "t1", **fields: str) -> dict[str, str]:
    # A document has both name paths unless a test says otherwise, so each one is its own name.
    return {"id": doc_id, "tenant": tenant, "first": doc_id, "last": doc_id} | fields


async def create(client: Master, doc: dict) -> httpx.Response:
    return await client.send("POST", DOCS, "docs", "dbs/d1/colls/people", doc, doc["tenant"])


async def test_policy_is_kept_and_shown(cosmos: Master) -> None:
    got = await cosmos.send("GET", "/dbs/d1/colls/people", "colls", "dbs/d1/colls/people")
    assert got.status_code == 200
    assert got.json()["uniqueKeyPolicy"] == POLICY


async def test_repeat_in_one_partition_conflicts(cosmos: Master) -> None:
    first = person("a", email="x@y", first="A", last="B")
    assert (await create(cosmos, first)).status_code == 201
    again = person("b", email="x@y", first="C", last="D")
    refused = await create(cosmos, again)
    assert refused.status_code == 409
    assert refused.json()["code"] == "Conflict"
    other_partition = person("c", tenant="t2", email="x@y", first="C", last="D")
    assert (await create(cosmos, other_partition)).status_code == 201


async def test_composite_constraint_covers_all_its_paths(cosmos: Master) -> None:
    assert (
        await create(cosmos, person("a", email="1@y", first="Ann", last="Lee"))
    ).status_code == 201
    assert (
        await create(cosmos, person("b", email="2@y", first="Ann", last="Kim"))
    ).status_code == 201
    repeat = await create(cosmos, person("c", email="3@y", first="Ann", last="Lee"))
    assert repeat.status_code == 409


async def test_missing_path_counts_as_null(cosmos: Master) -> None:
    assert (await create(cosmos, {"id": "n1", "tenant": "t3"})).status_code == 201
    assert (await create(cosmos, {"id": "n2", "tenant": "t3"})).status_code == 409


async def test_values_are_case_sensitive(cosmos: Master) -> None:
    assert (await create(cosmos, person("u1", tenant="t4", email="X@Y"))).status_code == 201
    assert (await create(cosmos, person("u2", tenant="t4", email="x@y"))).status_code == 201


async def test_replace_keeps_own_value_and_delete_frees_it(cosmos: Master) -> None:
    doc = person("a", email="keep@y")
    assert (await create(cosmos, doc)).status_code == 201
    same = await cosmos.send(
        "PUT",
        f"{DOCS}/a",
        "docs",
        "dbs/d1/colls/people/docs/a",
        person("a", email="keep@y", note="x"),
        "t1",
    )
    assert same.status_code == 200, same.text
    taken = await create(cosmos, person("b", email="keep@y"))
    assert taken.status_code == 409
    gone = await cosmos.send(
        "DELETE", f"{DOCS}/a", "docs", "dbs/d1/colls/people/docs/a", None, "t1"
    )
    assert gone.status_code == 204
    freed = await create(cosmos, person("b", email="keep@y"))
    assert freed.status_code == 201


async def test_replace_onto_another_document_conflicts(cosmos: Master) -> None:
    assert (await create(cosmos, person("a", email="one@y"))).status_code == 201
    assert (await create(cosmos, person("b", email="two@y"))).status_code == 201
    moved = await cosmos.send(
        "PUT", f"{DOCS}/b", "docs", "dbs/d1/colls/people/docs/b", person("b", email="one@y"), "t1"
    )
    assert moved.status_code == 409


async def test_upsert_onto_another_document_conflicts(cosmos: Master) -> None:
    assert (await create(cosmos, person("a", email="up@y"))).status_code == 201
    upsert = {"x-ms-documentdb-is-upsert": "true"}
    clash = await cosmos.send(
        "POST", DOCS, "docs", "dbs/d1/colls/people", person("z", email="up@y"), "t1", upsert
    )
    assert clash.status_code == 409
    own = await cosmos.send(
        "POST", DOCS, "docs", "dbs/d1/colls/people", person("a", email="up@y"), "t1", upsert
    )
    assert own.status_code == 200


async def test_two_writers_one_value_one_wins(cosmos: Master) -> None:
    first, second = await asyncio.gather(
        create(cosmos, person("p1", email="race@y")),
        create(cosmos, person("p2", email="race@y")),
    )
    assert sorted([first.status_code, second.status_code]) == [201, 409]


async def test_patch_onto_a_taken_value_conflicts(cosmos: Master) -> None:
    assert (await create(cosmos, person("a", email="pa@y"))).status_code == 201
    assert (await create(cosmos, person("b", email="pb@y"))).status_code == 201
    patch = {"operations": [{"op": "set", "path": "/email", "value": "pa@y"}]}
    refused = await cosmos.send(
        "PATCH", f"{DOCS}/b", "docs", "dbs/d1/colls/people/docs/b", patch, "t1"
    )
    assert refused.status_code == 409


async def test_container_policy_cannot_change(cosmos: Master) -> None:
    changed = {
        "id": "people",
        "partitionKey": {"paths": ["/tenant"], "kind": "Hash", "version": 2},
        "uniqueKeyPolicy": {"uniqueKeys": [{"paths": ["/other"]}]},
    }
    refused = await cosmos.send(
        "PUT", "/dbs/d1/colls/people", "colls", "dbs/d1/colls/people", changed
    )
    assert refused.status_code == 400


def test_policy_limits_and_shape_are_refused() -> None:
    assert azure_cosmos_unique.parse_policy({}) == []
    assert azure_cosmos_unique.parse_policy({"uniqueKeyPolicy": {}}) == []
    bad_inputs = [
        {"uniqueKeyPolicy": []},
        {"uniqueKeyPolicy": {"uniqueKeys": "x"}},
        {"uniqueKeyPolicy": {"uniqueKeys": [{"paths": []}]}},
        {"uniqueKeyPolicy": {"uniqueKeys": [{"paths": ["email"]}]}},
        {"uniqueKeyPolicy": {"uniqueKeys": [{"paths": ["/*"]}]}},
        {"uniqueKeyPolicy": {"uniqueKeys": [{"paths": ["/"]}]}},
        {"uniqueKeyPolicy": {"uniqueKeys": [{"paths": ["/a"]}] * 11}},
        {"uniqueKeyPolicy": {"uniqueKeys": [{"paths": [f"/p{i}" for i in range(17)]}]}},
    ]
    for body in bad_inputs:
        with pytest.raises(Failure):
            azure_cosmos_unique.parse_policy(body)


def test_body_of_is_empty_without_constraints() -> None:
    assert azure_cosmos_unique.body_of([]) == {}
    assert azure_cosmos_unique.body_of([["/a", "/b"]]) == {"uniqueKeys": [{"paths": ["/a", "/b"]}]}


async def test_a_value_of_an_expired_document_is_free_for_another(
    cosmos: Master, cloud: FastAPI
) -> None:
    first = person("a", email="gone@y") | {"ttl": 1}
    assert (await create(cosmos, first)).status_code == 201
    async with cloud.state.sessions.begin() as session:
        row = await session.get(AzureItem, (f"cosmos-{ACCOUNT}", "d1", "people", '["t1"]', "a"))
        assert row is not None
        row.doc = row.doc | {"_ts": 0}
    again = await create(cosmos, person("b", email="gone@y"))
    assert again.status_code == 201, again.text
