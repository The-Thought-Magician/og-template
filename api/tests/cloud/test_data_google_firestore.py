"""Firestore's document calls through the HTTP door, on Postgres: read, write, batches, transactions
with two writers, queries, aggregates, partitions, collection IDs, transforms and the refusals."""

import asyncio
from urllib.parse import quote

import pytest

from .data_google_support import DB, DOCS, Google, google, google_on, limited_google  # noqa: F401

USERS = f"{DOCS}/users"


def num(value: int) -> dict:
    return {"integerValue": str(value)}


def text(value: str) -> dict:
    return {"stringValue": value}


async def create(google: Google, doc_id: str, fields: dict) -> dict:
    return await google.ok("POST", f"/v1/{USERS}", {"fields": fields}, f"documentId={doc_id}")


async def test_create_get_patch_and_delete(google: Google) -> None:
    made = await create(google, "u1", {"n": num(1), "name": text("ann")})
    assert made["name"] == f"{USERS}/u1"
    assert made["fields"]["n"] == {"integerValue": "1"}
    got = await google.ok("GET", f"/v1/{USERS}/u1")
    assert got["fields"]["name"] == {"stringValue": "ann"}
    # A mask on the update changes only the masked path; the others stay.
    patched = await google.ok(
        "PATCH", f"/v1/{USERS}/u1", {"fields": {"n": num(2)}}, "updateMask.fieldPaths=n"
    )
    assert patched["fields"] == {"n": {"integerValue": "2"}, "name": {"stringValue": "ann"}}
    await google.ok("DELETE", f"/v1/{USERS}/u1")
    assert await google.refused("GET", f"/v1/{USERS}/u1") == "NOT_FOUND"


async def test_create_twice_and_update_preconditions(google: Google) -> None:
    await create(google, "u2", {"n": num(1)})
    assert await google.refused("POST", f"/v1/{USERS}", {"fields": {}}, "documentId=u2") == (
        "ALREADY_EXISTS"
    )
    ghost = f"{USERS}/ghost"
    query = "currentDocument.exists=true"
    assert await google.refused("PATCH", f"/v1/{ghost}", {"fields": {}}, query) == "NOT_FOUND"
    missing = "currentDocument.exists=false"
    assert await google.refused("PATCH", f"/v1/{USERS}/u2", {"fields": {}}, missing) == (
        "ALREADY_EXISTS"
    )
    assert await google.refused("DELETE", f"/v1/{ghost}", None, query) == "NOT_FOUND"


async def test_list_pages_and_refuses_order(google: Google) -> None:
    for name in ("a", "b", "c"):
        await create(google, name, {"x": text(name)})
    first = await google.ok("GET", f"/v1/{USERS}", None, "pageSize=2")
    assert [d["name"].rsplit("/", 1)[1] for d in first["documents"]] == ["a", "b"]
    second = await google.ok(
        "GET", f"/v1/{USERS}", None, f"pageSize=2&pageToken={quote(first['nextPageToken'])}"
    )
    assert [d["name"].rsplit("/", 1)[1] for d in second["documents"]] == ["c"]
    assert await google.refused("GET", f"/v1/{USERS}", None, "orderBy=x") == "UNIMPLEMENTED"


async def test_past_reads_are_refused(google: Google) -> None:
    await create(google, "u3", {"n": num(1)})
    query = "readTime=2026-01-01T00:00:00Z"
    assert await google.refused("GET", f"/v1/{USERS}/u3", None, query) == "FAILED_PRECONDITION"


async def test_bad_paths_are_refused(google: Google) -> None:
    long_name = "x" * 2100
    assert await google.refused("GET", f"/v1/{DOCS}/users/{long_name}") == "INVALID_ARGUMENT"
    assert await google.refused("GET", "/v1/projects/p/databases/(default)/nope") == "NOT_FOUND"


async def test_batch_get_and_batch_write(google: Google) -> None:
    await create(google, "b1", {"n": num(1)})
    answers = await google.ok(
        "POST",
        f"/v1/{DB}/documents:batchGet",
        {"documents": [f"{USERS}/b1", f"{USERS}/nobody"]},
    )
    assert answers[0]["found"]["name"] == f"{USERS}/b1"
    assert answers[1]["missing"] == f"{USERS}/nobody"
    batch = await google.ok(
        "POST",
        f"/v1/{DB}/documents:batchWrite",
        {
            "writes": [
                {"update": {"name": f"{USERS}/b2", "fields": {"n": num(2)}}},
                {
                    "update": {"name": f"{USERS}/b1", "fields": {}},
                    "currentDocument": {"exists": False},
                },
            ]
        },
    )
    # The first write lands; the second fails alone with ALREADY_EXISTS (gRPC code 6).
    assert batch["status"][0] == {"code": 0}
    assert batch["status"][1]["code"] == 6
    assert (await google.ok("GET", f"/v1/{USERS}/b2"))["fields"]["n"] == num(2)


async def test_commit_is_all_or_nothing(google: Google) -> None:
    await create(google, "c1", {"n": num(1)})
    body = {
        "writes": [
            {"update": {"name": f"{USERS}/c2", "fields": {"n": num(5)}}},
            {"delete": f"{USERS}/c1", "currentDocument": {"exists": False}},
        ]
    }
    assert await google.refused("POST", f"/v1/{DB}/documents:commit", body) == "ALREADY_EXISTS"
    assert await google.refused("GET", f"/v1/{USERS}/c2") == "NOT_FOUND"
    ok = await google.ok(
        "POST",
        f"/v1/{DB}/documents:commit",
        {"writes": [{"update": {"name": f"{USERS}/c2", "fields": {"n": num(5)}}}]},
    )
    assert "commitTime" in ok


async def test_transaction_conflict_with_a_second_writer(google: Google) -> None:
    await create(google, "t1", {"n": num(1)})
    begun = await google.ok("POST", f"/v1/{DB}/documents:beginTransaction", {})
    token = begun["transaction"]
    await google.ok("GET", f"/v1/{USERS}/t1", None, f"transaction={quote(token)}")
    # A second writer changes the document while the transaction is open.
    await google.ok(
        "POST",
        f"/v1/{DB}/documents:commit",
        {"writes": [{"update": {"name": f"{USERS}/t1", "fields": {"n": num(9)}}}]},
    )
    refusal = await google.refused(
        "POST",
        f"/v1/{DB}/documents:commit",
        {
            "transaction": token,
            "writes": [{"update": {"name": f"{USERS}/t1", "fields": {"n": num(2)}}}],
        },
    )
    assert refusal == "ABORTED"
    assert (await google.ok("GET", f"/v1/{USERS}/t1"))["fields"]["n"] == num(9)


async def test_rollback_ends_a_transaction(google: Google) -> None:
    begun = await google.ok("POST", f"/v1/{DB}/documents:beginTransaction", {})
    await google.ok("POST", f"/v1/{DB}/documents:rollback", {"transaction": begun["transaction"]})
    again = await google.refused(
        "POST", f"/v1/{DB}/documents:rollback", {"transaction": begun["transaction"]}
    )
    assert again == "INVALID_ARGUMENT"


async def test_read_only_transaction_cannot_write(google: Google) -> None:
    begun = await google.ok(
        "POST", f"/v1/{DB}/documents:beginTransaction", {"options": {"readOnly": {}}}
    )
    body = {
        "transaction": begun["transaction"],
        "writes": [{"update": {"name": f"{USERS}/ro", "fields": {}}}],
    }
    assert await google.refused("POST", f"/v1/{DB}/documents:commit", body) == "INVALID_ARGUMENT"


async def test_parallel_writers_on_one_document_take_turns(google: Google) -> None:
    await create(google, "p1", {"n": num(0)})
    increment = {
        "transform": {
            "document": f"{USERS}/p1",
            "fieldTransforms": [{"fieldPath": "n", "increment": num(1)}],
        }
    }

    async def one() -> dict:
        return await google.ok("POST", f"/v1/{DB}/documents:commit", {"writes": [increment]})

    await asyncio.gather(*(one() for _ in range(5)))
    assert (await google.ok("GET", f"/v1/{USERS}/p1"))["fields"]["n"] == num(5)


async def test_transforms_array_and_server_time(google: Google) -> None:
    await create(google, "tr", {"tags": {"arrayValue": {"values": [text("a")]}}})
    body = {
        "transform": {
            "document": f"{USERS}/tr",
            "fieldTransforms": [
                {"fieldPath": "tags", "appendMissingElements": {"values": [text("a"), text("b")]}},
                {"fieldPath": "when", "setToServerValue": "REQUEST_TIME"},
            ],
        }
    }
    await google.ok("POST", f"/v1/{DB}/documents:commit", {"writes": [body]})
    got = await google.ok("GET", f"/v1/{USERS}/tr")
    values = got["fields"]["tags"]["arrayValue"]["values"]
    assert values == [text("a"), text("b")]
    assert "timestampValue" in got["fields"]["when"]


def where(field: str, op: str, value: dict) -> dict:
    return {"fieldFilter": {"field": {"fieldPath": field}, "op": op, "value": value}}


async def test_run_query_filters_orders_and_pages(google: Google) -> None:
    for index, name in enumerate(("q1", "q2", "q3", "q4")):
        await create(google, name, {"n": num(index), "kind": text("k")})
    query = {
        "structuredQuery": {
            "from": [{"collectionId": "users"}],
            "where": where("n", "GREATER_THAN", num(0)),
            "orderBy": [{"field": {"fieldPath": "n"}, "direction": "DESCENDING"}],
            "offset": 1,
            "limit": 2,
            "select": {"fields": [{"fieldPath": "n"}]},
        }
    }
    rows = await google.ok("POST", f"/v1/{DOCS}:runQuery", query)
    found = [row["document"]["fields"] for row in rows if "document" in row]
    assert found == [{"n": num(2)}, {"n": num(1)}]


async def test_run_query_cursor_and_in_operator(google: Google) -> None:
    for index, name in enumerate(("r1", "r2", "r3")):
        await create(google, name, {"n": num(index)})
    query = {
        "structuredQuery": {
            "from": [{"collectionId": "users"}],
            "where": where("n", "IN", {"arrayValue": {"values": [num(0), num(2)]}}),
            "orderBy": [{"field": {"fieldPath": "__name__"}}],
            "startAt": {"values": [{"referenceValue": f"{USERS}/r1"}], "before": True},
        }
    }
    rows = await google.ok("POST", f"/v1/{DOCS}:runQuery", query)
    names = [row["document"]["name"].rsplit("/", 1)[1] for row in rows if "document" in row]
    assert names == ["r1", "r3"]


async def test_run_query_refuses_several_collections(google: Google) -> None:
    query = {"structuredQuery": {"from": [{"collectionId": "a"}, {"collectionId": "b"}]}}
    assert await google.refused("POST", f"/v1/{DOCS}:runQuery", query) == "UNIMPLEMENTED"


async def test_aggregates_count_sum_avg(google: Google) -> None:
    for index in range(3):
        await create(google, f"g{index}", {"n": num(index + 1)})
    body = {
        "structuredAggregationQuery": {
            "aggregations": [
                {"alias": "c", "count": {}},
                {"alias": "s", "sum": {"field": {"fieldPath": "n"}}},
                {"alias": "a", "avg": {"field": {"fieldPath": "n"}}},
            ],
            "structuredQuery": {"from": [{"collectionId": "users"}]},
        }
    }
    rows = await google.ok("POST", f"/v1/{DOCS}:runAggregationQuery", body)
    fields = rows[0]["result"]["aggregateFields"]
    assert fields["c"] == num(3)
    assert fields["s"] == num(6)
    assert fields["a"] == {"doubleValue": 2.0}


async def test_partitions_and_collection_ids(google: Google) -> None:
    await create(google, "pp", {"n": num(1)})
    await google.ok("POST", f"/v1/{DOCS}/users/pp/orders?documentId=o1", {"fields": {}})
    ids = await google.ok("POST", f"/v1/{DOCS}:listCollectionIds", {})
    assert "users" in ids["collectionIds"]
    parts = await google.ok(
        "POST",
        f"/v1/{DOCS}:partitionQuery",
        {
            "structuredQuery": {
                "from": [{"collectionId": "orders", "allDescendants": True}],
                "orderBy": [{"field": {"fieldPath": "__name__"}}],
            },
            "partitionCount": "2",
        },
    )
    assert isinstance(parts["partitions"], list)
    bad = await google.refused(
        "POST",
        f"/v1/{DOCS}:partitionQuery",
        {
            "structuredQuery": {"from": [{"collectionId": "users"}]},
        },
    )
    assert bad == "INVALID_ARGUMENT"


async def test_other_database_names_are_refused_for_a_limited_key(
    limited_google: Google,
) -> None:
    other = "projects/p/databases/other/documents/users/u1"
    assert await limited_google.refused("GET", f"/v1/{other}") == "PERMISSION_DENIED"


async def test_limited_key_uses_its_own_prefix(limited_google: Google) -> None:
    db = "projects/p/databases/app-main"
    created = await limited_google.ok(
        "POST", f"/v1/{db}/documents/users", {"fields": {}}, "documentId=x"
    )
    assert created["name"] == f"{db}/documents/users/x"


async def test_write_and_listen_are_refused_over_rest(google: Google) -> None:
    assert await google.refused("POST", f"/v1/{DB}/documents:write", {}) == "UNIMPLEMENTED"
    assert await google.refused("POST", f"/v1/{DB}/documents:listen", {}) == "UNIMPLEMENTED"


async def test_unknown_firestore_call_is_refused(google: Google) -> None:
    assert await google.refused("POST", f"/v1/{DB}/documents:nosuch", {}) == "NOT_FOUND"


async def test_calls_are_off_by_default(google: Google, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_DATA_ENABLED", "false")
    assert await google.refused("GET", f"/v1/{USERS}/any") == "UNAVAILABLE"


async def test_a_call_with_no_sign_in_is_refused(google: Google) -> None:
    response = await google.http.get(f"/v1/{USERS}/any")
    assert response.status_code == 401
    assert response.json()["error"]["status"] == "UNAUTHENTICATED"


async def test_pipelines_run_over_rest(google: Google) -> None:
    await create(google, "pl1", {"n": num(7)})
    body = {
        "structuredPipeline": {
            "pipeline": {
                "stages": [
                    {"name": "collection", "args": [{"referenceValue": "/users"}]},
                    {
                        "name": "where",
                        "args": [
                            {
                                "functionValue": {
                                    "name": "greater_than",
                                    "args": [
                                        {"fieldReferenceValue": "n"},
                                        num(5),
                                    ],
                                }
                            }
                        ],
                    },
                ]
            }
        }
    }
    answer = await google.ok("POST", f"/v1/{DB}/documents:executePipeline", body)
    names = [row["name"] for row in answer[0]["results"]]
    assert names == [f"{USERS}/pl1"]
