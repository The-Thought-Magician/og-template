"""Cosmos documents through the HTTP door to the database: writes and reads, the read feed and the
change feed, the paging caps, transactional batches and patches. Documents are made through the
door; a document whose time to live has run out is made so by a direct write to the database, and
a container with many rows is filled directly too, because a call reads at most 500 rows at once.
No network is used.
"""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.data.tables_azure import AzureItem
from app.config import Settings

from .data_azure_support import ACCOUNT, Master, cosmos_key, door

DOCS = "/dbs/d1/colls/c1/docs"
LINK = "dbs/d1/colls/c1"
QUERY = {"content-type": "application/query+json", "x-ms-documentdb-isquery": "True"}
BULK_PK = '["bulk"]'
# The stored account of a master key is its key name, cosmos-<account>.
STORED = f"cosmos-{ACCOUNT}"


@pytest.fixture
async def docs(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Master]:
    monkeypatch.setenv("AZURE_COSMOS_ENABLED", "true")
    key = await cosmos_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        client = Master(http, key, ACCOUNT)
        made = await client.send("POST", "/dbs", "dbs", "", {"id": "d1"})
        assert made.status_code == 201, made.text
        body = {"id": "c1", "partitionKey": {"paths": ["/pk"], "kind": "Hash", "version": 2}}
        made = await client.send("POST", "/dbs/d1/colls", "colls", "dbs/d1", body)
        assert made.status_code == 201, made.text
        yield client


def pk(value: str) -> dict[str, str]:
    return {"x-ms-documentdb-partitionkey": json.dumps([value])}


def message(response: httpx.Response) -> str:
    return response.json()["message"]


async def add(client: Master, doc: dict[str, Any], value: str = "p1") -> httpx.Response:
    return await client.send("POST", DOCS, "docs", LINK, doc, pk(value))


async def read_one(client: Master, doc_id: str, value: str = "p1", **extra: str) -> httpx.Response:
    link = f"{LINK}/docs/{doc_id}"
    return await client.send("GET", f"{DOCS}/{doc_id}", "docs", link, None, pk(value) | extra)


async def feed(client: Master, extra: dict[str, str] | None = None) -> httpx.Response:
    return await client.send("GET", DOCS, "docs", LINK, None, extra)


async def expire(cloud: FastAPI, doc_id: str, value: str = "p1") -> None:
    """Runs a document's time to live out: a TTL of one second, and a write time long past."""
    async with cloud.state.sessions.begin() as session:
        row = await session.get(AzureItem, (STORED, "d1", "c1", f'["{value}"]', doc_id))
        assert row is not None
        row.doc = row.doc | {"ttl": 1, "_ts": 0}


async def bulk(cloud: FastAPI, count: int, expired: bool) -> None:
    """Writes rows straight to the database: many documents in one partition, live or expired."""
    when = 0 if expired else int(datetime.now(UTC).timestamp())
    async with cloud.state.sessions.begin() as session:
        for number in range(count):
            doc_id = f"b{number:04d}"
            doc = {"id": doc_id, "_ts": when, "ttl": 1 if expired else -1, "_rid": doc_id}
            doc |= {"_etag": f'"{doc_id}"', "_lsn": 0, "_self": "", "_attachments": ""}
            session.add(
                AzureItem(
                    account=STORED,
                    database="d1",
                    container="c1",
                    id=doc_id,
                    pk=BULK_PK,
                    doc=doc,
                    lsn=0,
                )
            )


async def test_a_document_is_made_read_replaced_patched_and_deleted(docs: Master) -> None:
    made = await add(docs, {"id": "d1", "pk": "p1", "n": 1})
    assert made.status_code == 201, made.text
    etag = made.json()["_etag"]
    got = await read_one(docs, "d1")
    assert got.status_code == 200
    assert got.json()["n"] == 1
    assert got.headers["etag"] == etag
    same = await read_one(docs, "d1", **{"if-none-match": etag})
    assert same.status_code == 304
    mismatched = {"id": "other", "pk": "p1"}
    wrong_id = await docs.send("PUT", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", mismatched, pk("p1"))
    assert wrong_id.status_code == 400
    replaced = {"id": "d1", "pk": "p1", "n": 2}
    put = await docs.send("PUT", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", replaced, pk("p1"))
    assert put.status_code == 200, put.text
    stale = {"if-match": '"old"'}
    late = await docs.send(
        "PUT", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", replaced, pk("p1") | stale
    )
    assert late.status_code == 412
    patch = {"operations": [{"op": "set", "path": "/n", "value": 3}]}
    patched = await docs.send("PATCH", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", patch, pk("p1"))
    assert patched.status_code == 200, patched.text
    assert patched.json()["n"] == 3
    deleted = await docs.send("DELETE", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", None, pk("p1"))
    assert deleted.status_code == 204
    gone = await read_one(docs, "d1")
    assert gone.status_code == 404


async def test_a_document_method_that_is_not_taken_is_refused(docs: Master) -> None:
    assert (await add(docs, {"id": "d1", "pk": "p1"})).status_code == 201
    got = await docs.send("POST", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", {}, pk("p1"))
    assert got.status_code == 405
    assert message(got) == "A document takes GET, PUT, PATCH or DELETE."
    feed_put = await docs.send("PUT", DOCS, "docs", LINK, {}, None)
    assert feed_put.status_code == 405
    deeper = await docs.send("GET", f"{DOCS}/d1/x", "x", f"{LINK}/docs/d1", None, pk("p1"))
    assert deeper.status_code == 400


async def test_a_document_needs_an_object_with_an_id(docs: Master) -> None:
    as_list = await docs.send("POST", DOCS, "docs", LINK, [1], pk("p1"))
    assert as_list.status_code == 400
    assert message(as_list) == "The document is not a JSON object."
    no_id = await add(docs, {"pk": "p1"})
    assert no_id.status_code == 400
    not_text = await add(docs, {"id": 7, "pk": "p1"})
    assert not_text.status_code == 400
    too_long = await add(docs, {"id": "x" * 256, "pk": "p1"})
    assert too_long.status_code == 400
    assert "255" in message(too_long)


async def test_a_document_larger_than_the_item_limit_is_refused(
    docs: Master, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_COSMOS_ITEM_BYTES", "1024")
    big = await add(docs, {"id": "big", "pk": "p1", "text": "x" * 2000})
    assert big.status_code == 413
    assert (await add(docs, {"id": "small", "pk": "p1"})).status_code == 201
    grown = await docs.send(
        "PUT",
        f"{DOCS}/small",
        "docs",
        f"{LINK}/docs/small",
        {"id": "small", "pk": "p1", "t": "x" * 2000},
        pk("p1"),
    )
    assert grown.status_code == 413


async def test_a_partition_key_header_is_read_and_checked(docs: Master) -> None:
    assert (await add(docs, {"id": "d1", "pk": "p1"})).status_code == 201
    not_json = await read_one(docs, "d1", **{"x-ms-documentdb-partitionkey": "nope"})
    assert not_json.status_code == 400
    assert "not JSON" in message(not_json)
    two = await read_one(docs, "d1", **{"x-ms-documentdb-partitionkey": '["a","b"]'})
    assert two.status_code == 400
    assert "one for each path" in message(two)


async def test_a_document_without_its_partition_key_is_keyed_by_what_is_there(
    docs: Master,
) -> None:
    body = {"id": "c2", "partitionKey": {"paths": ["/info/kind"], "kind": "Hash", "version": 2}}
    made = await docs.send("POST", "/dbs/d1/colls", "colls", "dbs/d1", body)
    assert made.status_code == 201, made.text
    other_link = "dbs/d1/colls/c2"
    plain = await docs.send(
        "POST", "/dbs/d1/colls/c2/docs", "docs", other_link, {"id": "x", "info": "text"}
    )
    assert plain.status_code == 201, plain.text
    missing = await docs.send("GET", "/dbs/d1/colls/c2/docs/x", "docs", f"{other_link}/docs/x")
    assert missing.status_code == 200
    nested = {"id": "y", "info": {"kind": "a"}}
    assert (
        await docs.send("POST", "/dbs/d1/colls/c2/docs", "docs", other_link, nested)
    ).status_code == 201


async def test_a_document_whose_time_to_live_has_run_out_is_not_found(
    docs: Master, cloud: FastAPI
) -> None:
    assert (await add(docs, {"id": "d1", "pk": "p1", "ttl": 30})).status_code == 201
    await expire(cloud, "d1")
    assert (await read_one(docs, "d1")).status_code == 404
    put = await docs.send(
        "PUT", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", {"id": "d1", "pk": "p1"}, pk("p1")
    )
    assert put.status_code == 404
    patch = {"operations": [{"op": "set", "path": "/n", "value": 1}]}
    assert (
        await docs.send("PATCH", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", patch, pk("p1"))
    ).status_code == 404
    delete = await docs.send("DELETE", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", None, pk("p1"))
    assert delete.status_code == 404
    again = await add(docs, {"id": "d1", "pk": "p1"})
    assert again.status_code == 201


async def test_a_document_that_never_runs_out_keeps_its_ttl_of_minus_one(docs: Master) -> None:
    assert (await add(docs, {"id": "d1", "pk": "p1", "ttl": -1})).status_code == 201
    assert (await read_one(docs, "d1")).status_code == 200
    odd = await add(docs, {"id": "d2", "pk": "p1", "ttl": "soon"})
    assert odd.status_code == 201
    assert (await read_one(docs, "d2")).status_code == 200


async def test_a_second_create_of_a_live_document_is_a_conflict(docs: Master) -> None:
    assert (await add(docs, {"id": "d1", "pk": "p1"})).status_code == 201
    again = await add(docs, {"id": "d1", "pk": "p1"})
    assert again.status_code == 409
    upserted = await docs.send(
        "POST",
        DOCS,
        "docs",
        LINK,
        {"id": "d1", "pk": "p1", "n": 9},
        pk("p1") | {"x-ms-documentdb-is-upsert": "true"},
    )
    assert upserted.status_code == 200, upserted.text
    assert upserted.json()["n"] == 9


async def test_the_read_feed_pages_by_the_item_count_and_the_token(docs: Master) -> None:
    for doc_id in ("a", "b", "c"):
        assert (await add(docs, {"id": doc_id, "pk": "p1"})).status_code == 201
    first = await feed(docs, {"x-ms-max-item-count": "2"})
    assert first.status_code == 200
    assert [row["id"] for row in first.json()["Documents"]] == ["a", "b"]
    token = first.headers["x-ms-continuation"]
    second = await feed(docs, {"x-ms-continuation": token})
    assert [row["id"] for row in second.json()["Documents"]] == ["c"]
    assert "x-ms-continuation" not in second.headers
    negative = await feed(docs, {"x-ms-max-item-count": "-1"})
    assert len(negative.json()["Documents"]) == 3
    not_number = await feed(docs, {"x-ms-max-item-count": "many"})
    assert not_number.status_code == 400
    garbled = await feed(docs, {"x-ms-continuation": "!!!"})
    assert garbled.status_code == 400
    as_list = await feed(docs, {"x-ms-continuation": "WzFd"})
    assert as_list.status_code == 400


async def test_the_read_feed_of_many_live_documents_is_cut_at_a_page(
    docs: Master, cloud: FastAPI
) -> None:
    await bulk(cloud, 600, expired=False)
    got = await feed(docs)
    assert got.status_code == 200
    assert len(got.json()["Documents"]) == 100
    assert "x-ms-continuation" in got.headers


async def test_the_read_feed_stops_at_the_scan_cap_and_goes_on_from_there(
    docs: Master, cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_DATA_SCAN_ROWS", "100")
    await bulk(cloud, 600, expired=True)
    first = await feed(docs)
    assert first.status_code == 200
    assert first.json()["Documents"] == []
    token = first.headers["x-ms-continuation"]
    rest = await feed(docs, {"x-ms-continuation": token})
    assert rest.status_code == 200
    assert "x-ms-continuation" not in rest.headers


async def test_the_change_feed_lists_the_writes_after_a_change_number(docs: Master) -> None:
    incremental = {"a-im": "incremental feed"}
    assert (await add(docs, {"id": "a", "pk": "p1"})).status_code == 201
    assert (await add(docs, {"id": "b", "pk": "p1"})).status_code == 201
    got = await feed(docs, incremental)
    assert got.status_code == 200
    assert [row["id"] for row in got.json()["Documents"]] == ["a", "b"]
    # The change feed's continuation is the ETag header, as the SDK reads it.
    token = got.headers["etag"]
    nothing_new = await feed(docs, incremental | {"x-ms-continuation": token})
    assert nothing_new.status_code == 304
    paged = await feed(docs, incremental | {"x-ms-max-item-count": "1"})
    assert [row["id"] for row in paged.json()["Documents"]] == ["a"]
    not_number = await feed(docs, incremental | {"x-ms-continuation": "x1"})
    assert not_number.status_code == 400
    by_none_match = await feed(docs, incremental | {"if-none-match": "0"})
    assert len(by_none_match.json()["Documents"]) == 2


async def test_the_change_feed_moves_past_expired_documents(docs: Master, cloud: FastAPI) -> None:
    incremental = {"a-im": "incremental feed"}
    assert (await add(docs, {"id": "old", "pk": "p1", "ttl": 5})).status_code == 201
    await expire(cloud, "old")
    got = await feed(docs, incremental)
    assert got.status_code == 304
    assert got.headers["etag"]
    assert (await add(docs, {"id": "new", "pk": "p1"})).status_code == 201
    after = await feed(docs, incremental | {"x-ms-continuation": got.headers["etag"]})
    assert [row["id"] for row in after.json()["Documents"]] == ["new"]


async def test_the_change_feed_of_no_writes_is_not_modified(docs: Master) -> None:
    got = await feed(docs, {"a-im": "incremental feed", "x-ms-continuation": "0"})
    assert got.status_code == 304


async def test_a_query_reads_the_container_and_refuses_what_it_cannot_sort(
    docs: Master, cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_DATA_SCAN_ROWS", "100")
    await bulk(cloud, 600, expired=False)
    sorted_text = {"query": "SELECT c.id FROM c ORDER BY c.id"}
    refused = await docs.send("POST", DOCS, "docs", LINK, sorted_text, QUERY)
    assert refused.status_code == 400
    assert "more items than one call reads" in message(refused)
    plain = await docs.send("POST", DOCS, "docs", LINK, {"query": "SELECT c.id FROM c"}, QUERY)
    assert plain.status_code == 200
    assert len(plain.json()["Documents"]) == 100
    token = plain.headers["x-ms-continuation"]
    moved = await docs.send(
        "POST",
        DOCS,
        "docs",
        LINK,
        {"query": "SELECT c.id FROM c"},
        QUERY | {"x-ms-continuation": token},
    )
    assert moved.status_code == 200
    assert moved.json()["Documents"][0]["id"] != plain.json()["Documents"][0]["id"]


async def test_a_query_past_the_scan_cap_gives_a_token_for_the_rest(
    docs: Master, cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_DATA_SCAN_ROWS", "100")
    await bulk(cloud, 600, expired=True)
    got = await docs.send("POST", DOCS, "docs", LINK, {"query": "SELECT c.id FROM c"}, QUERY)
    assert got.status_code == 200
    assert got.json()["Documents"] == []
    assert "x-ms-continuation" in got.headers


async def test_a_query_with_a_token_pages_through_its_window(docs: Master, cloud: FastAPI) -> None:
    await bulk(cloud, 120, expired=False)
    first = await docs.send(
        "POST",
        DOCS,
        "docs",
        LINK,
        {"query": "SELECT c.id FROM c"},
        QUERY | {"x-ms-max-item-count": "50"},
    )
    assert len(first.json()["Documents"]) == 50
    token = first.headers["x-ms-continuation"]
    second = await docs.send(
        "POST",
        DOCS,
        "docs",
        LINK,
        {"query": "SELECT c.id FROM c"},
        QUERY | {"x-ms-max-item-count": "50", "x-ms-continuation": token},
    )
    assert len(second.json()["Documents"]) == 50
    assert second.json()["Documents"][0]["id"] == "b0050"


async def test_a_batch_runs_its_operations_in_one_call(docs: Master) -> None:
    batch = {"x-ms-cosmos-is-batch-request": "true"}
    ops = [
        {"operationType": "Create", "resourceBody": {"id": "a", "pk": "p1", "n": 1}},
        {"operationType": "Upsert", "resourceBody": {"id": "b", "pk": "p1", "n": 2}},
        {"operationType": "Read", "id": "a", "partitionKey": ["p1"]},
        {"operationType": "Replace", "id": "b", "resourceBody": {"id": "b", "pk": "p1", "n": 3}},
        {
            "operationType": "Patch",
            "id": "a",
            "partitionKey": ["p1"],
            "resourceBody": {"operations": [{"op": "incr", "path": "/n", "value": 5}]},
        },
        {"operationType": "Delete", "id": "b", "partitionKey": ["p1"]},
    ]
    got = await docs.send("POST", DOCS, "docs", LINK, ops, pk("p1") | batch)
    assert got.status_code == 200, got.text
    codes = [reply["statusCode"] for reply in got.json()]
    assert codes == [201, 201, 200, 200, 200, 204]
    assert got.json()[4]["resourceBody"]["n"] == 6
    assert (await read_one(docs, "b")).status_code == 404


async def test_an_atomic_batch_with_a_failure_changes_nothing(docs: Master) -> None:
    batch = {"x-ms-cosmos-is-batch-request": "true"}
    assert (await add(docs, {"id": "taken", "pk": "p1"})).status_code == 201
    ops = [
        {"operationType": "Create", "resourceBody": {"id": "fresh", "pk": "p1"}},
        {"operationType": "Create", "resourceBody": {"id": "taken", "pk": "p1"}},
        {"operationType": "Read", "id": "fresh"},
    ]
    got = await docs.send("POST", DOCS, "docs", LINK, ops, pk("p1") | batch)
    assert got.status_code == 200, got.text
    assert [reply["statusCode"] for reply in got.json()] == [424, 409, 424]
    assert got.json()[1]["resourceBody"]["code"] == "Conflict"
    assert (await read_one(docs, "fresh")).status_code == 404


async def test_a_batch_that_is_not_atomic_keeps_what_succeeded(docs: Master) -> None:
    headers = {"x-ms-cosmos-is-batch-request": "true", "x-ms-cosmos-batch-atomic": "false"}
    ops = [
        {"operationType": "Create", "resourceBody": {"id": "fresh", "pk": "p1"}},
        {"operationType": "Read", "id": "missing"},
        {"operationType": "Create", "resourceBody": [1]},
        {"operationType": "Teleport", "resourceBody": {"id": "x", "pk": "p1"}},
        {"operationType": "Replace", "id": "fresh", "resourceBody": {"id": "other", "pk": "p1"}},
        "not an object",
        {"operationType": "Delete", "id": "fresh", "ifMatch": '"old"'},
        {"operationType": "Delete", "id": "fresh", "partitionKey": ["p1"]},
    ]
    got = await docs.send("POST", DOCS, "docs", LINK, ops, pk("p1") | headers)
    assert got.status_code == 200, got.text
    codes = [reply["statusCode"] for reply in got.json()]
    assert codes == [201, 404, 400, 400, 404, 400, 404, 204]
    assert got.json()[3]["resourceBody"]["message"].startswith("A batch operation type")
    assert got.json()[5]["resourceBody"]["message"] == "A batch operation is an object."


async def test_a_batch_holds_from_one_to_a_hundred_operations(docs: Master) -> None:
    headers = {"x-ms-cosmos-is-batch-request": "true"}
    empty = await docs.send("POST", DOCS, "docs", LINK, [], pk("p1") | headers)
    assert empty.status_code == 400
    many = [{"operationType": "Read", "id": str(n)} for n in range(101)]
    too_many = await docs.send("POST", DOCS, "docs", LINK, many, pk("p1") | headers)
    assert too_many.status_code == 400
    assert "1 to 100" in message(too_many)


async def test_a_batch_read_and_a_replace_check_their_etags(docs: Master) -> None:
    headers = {"x-ms-cosmos-is-batch-request": "true"}
    assert (await add(docs, {"id": "a", "pk": "p1"})).status_code == 201
    etag = (await read_one(docs, "a")).headers["etag"]
    ops = [
        {"operationType": "Read", "id": "a", "partitionKey": ["p1"]},
        {
            "operationType": "Replace",
            "id": "a",
            "partitionKey": ["p1"],
            "resourceBody": {"id": "a", "pk": "p1"},
            "ifMatch": '"old"',
        },
        {
            "operationType": "Patch",
            "id": "a",
            "partitionKey": ["p1"],
            "resourceBody": {"operations": [{"op": "set", "path": "/n", "value": 1}]},
        },
    ]
    got = await docs.send(
        "POST", DOCS, "docs", LINK, ops, pk("p1") | headers | {"x-ms-cosmos-batch-atomic": "false"}
    )
    assert [reply["statusCode"] for reply in got.json()] == [200, 412, 200]
    assert etag


async def test_a_patch_changes_fields_and_refuses_what_it_may_not(docs: Master) -> None:
    assert (
        await add(docs, {"id": "d1", "pk": "p1", "n": 1, "tags": ["x"], "a": {"b": 1}})
    ).status_code == 201

    async def patch(body: object) -> httpx.Response:
        return await docs.send("PATCH", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", body, pk("p1"))

    ops = [
        {"op": "add", "path": "/added", "value": True},
        {"op": "set", "path": "/deep/new", "value": 2},
        {"op": "replace", "path": "/n", "value": 4},
        {"op": "incr", "path": "/n", "value": 1},
        {"op": "remove", "path": "/tags"},
        {"op": "set", "path": "/a/z", "value": 5},
    ]
    got = await patch({"operations": ops})
    assert got.status_code == 200, got.text
    doc = got.json()
    assert doc["n"] == 5
    assert doc["added"] is True
    assert doc["deep"] == {"new": 2}
    assert "tags" not in doc
    assert doc["a"] == {"b": 1, "z": 5}
    bad_cases = [
        {"operations": []},
        {"operations": "set"},
        {"operations": ["not an object"]},
        {"operations": [{"op": "jump", "path": "/n"}]},
        {"operations": [{"op": "set", "path": "n"}]},
        {"operations": [{"op": "set", "path": "/a//b", "value": 1}]},
        {"operations": [{"op": "replace", "path": "/missing", "value": 1}]},
        {"operations": [{"op": "remove", "path": "/missing"}]},
        {"operations": [{"op": "incr", "path": "/a", "value": 1}]},
        {"operations": [{"op": "set", "path": "/id", "value": "x"}]},
        {"operations": [{"op": "set", "path": "/_etag", "value": "x"}]},
        {"operations": [{"op": "set", "path": "/pk", "value": "x"}]},
        {"operations": [{"op": "replace", "path": "/nope/x", "value": 1}]},
    ]
    for body in bad_cases:
        refused = await patch(body)
        assert refused.status_code == 400, body
    assert (await read_one(docs, "d1")).json()["n"] == 5


async def test_a_patch_condition_decides_whether_it_is_applied(docs: Master) -> None:
    assert (await add(docs, {"id": "d1", "pk": "p1", "n": 1})).status_code == 201
    op = [{"op": "set", "path": "/n", "value": 2}]

    async def patch(condition: str) -> httpx.Response:
        body = {"operations": op, "condition": condition}
        return await docs.send("PATCH", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", body, pk("p1"))

    assert (await patch("c.n = 9")).status_code == 412
    assert (await patch("from c where c.n = 1")).status_code == 200
    assert (await patch("from c")).status_code == 400
    assert (await patch("c.n = 2")).status_code == 200
    assert (await patch("c.n = 2 junk")).status_code == 400
    assert (await read_one(docs, "d1")).json()["n"] == 2


async def test_a_patch_document_must_stay_under_the_item_limit(
    docs: Master, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await add(docs, {"id": "d1", "pk": "p1"})).status_code == 201
    monkeypatch.setenv("AZURE_COSMOS_ITEM_BYTES", "1024")
    body: dict[str, Any] = {"operations": [{"op": "set", "path": "/t", "value": "x" * 2000}]}
    got = await docs.send("PATCH", f"{DOCS}/d1", "docs", f"{LINK}/docs/d1", body, pk("p1"))
    assert got.status_code == 413


async def test_a_read_feed_and_a_query_of_an_empty_container_are_empty(docs: Master) -> None:
    got = await feed(docs)
    assert got.status_code == 200
    assert got.json()["Documents"] == []
    query_text = {"query": "SELECT VALUE c.id FROM c"}
    queried = await docs.send("POST", DOCS, "docs", LINK, query_text, QUERY)
    assert queried.status_code == 200
    assert queried.json()["Documents"] == []


async def test_a_read_feed_over_expired_rows_reads_on_to_the_end(
    docs: Master, cloud: FastAPI
) -> None:
    await bulk(cloud, 600, expired=True)
    got = await feed(docs)
    assert got.status_code == 200
    assert got.json()["Documents"] == []
    assert "x-ms-continuation" not in got.headers


async def test_a_query_plan_request_gets_a_plan_with_one_range(docs: Master) -> None:
    headers = {"x-ms-cosmos-is-query-plan-request": "true"}
    body = {"query": "SELECT * FROM c"}
    got = await docs.send("POST", DOCS, "docs", LINK, body, headers)
    assert got.status_code == 200
    assert got.json()["partitionedQueryExecutionInfoVersion"] == 2


async def test_a_body_that_is_not_json_is_refused(docs: Master) -> None:
    got = await docs.send("POST", "/dbs", "dbs", "", b"{not json")
    assert got.status_code == 400
    assert "not JSON" in message(got)


async def test_a_query_sent_as_sql_text_runs(docs: Master) -> None:
    assert (await add(docs, {"id": "d1", "pk": "p1"})).status_code == 201
    sql_text = b"SELECT VALUE c.id FROM c"
    got = await docs.send(
        "POST",
        DOCS,
        "docs",
        LINK,
        sql_text,
        {"content-type": "application/sql", "x-ms-documentdb-isquery": "True"},
    )
    assert got.status_code == 200, got.text
    assert got.json()["Documents"] == ["d1"]


async def test_a_query_body_needs_a_query_text(docs: Master) -> None:
    got = await docs.send("POST", DOCS, "docs", LINK, {"query": 5}, QUERY)
    assert got.status_code == 400
    assert "needs a query text" in message(got)


async def test_a_list_pages_by_the_continuation_of_the_last_name(docs: Master) -> None:
    for name in ("d2", "d3"):
        assert (await docs.call("POST", "/dbs", {"id": name})).status_code == 201
    first = await docs.call("GET", "/dbs", None, {"x-ms-max-item-count": "1"})
    assert [row["id"] for row in first.json()["Databases"]] == ["d1"]
    token = first.headers["x-ms-continuation"]
    second = await docs.call(
        "GET", "/dbs", None, {"x-ms-continuation": token, "x-ms-max-item-count": "1"}
    )
    assert [row["id"] for row in second.json()["Databases"]] == ["d2"]


async def test_a_query_reads_on_past_a_full_chunk_and_counts_what_it_reads(
    docs: Master, cloud: FastAPI
) -> None:
    await bulk(cloud, 600, expired=False)
    got = await docs.send(
        "POST", DOCS, "docs", LINK, {"query": "SELECT VALUE COUNT(1) FROM c"}, QUERY
    )
    assert got.status_code == 200, got.text
    assert got.json()["Documents"] == [600]
    listed = await docs.send(
        "POST", DOCS, "docs", LINK, {"query": "SELECT VALUE c.id FROM c"}, QUERY
    )
    assert len(listed.json()["Documents"]) == 100
    assert "x-ms-continuation" in listed.headers
