"""Firestore queries through the HTTP door, on Postgres: a collection ID is one name, a document
without the ordered field is left out, cursors compare in the order of the query (and an end cursor
is exclusive only when it says before), nearest queries sort by the measure and stop at the limit
and the threshold, aggregates cap and average what they read, a partition count is at least one,
collection IDs page, a query over the scan limit is refused, and a query can run in a
transaction."""

from typing import Any

import pytest

from .data_google_support import DB, DOCS, Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_firestore import num

USERS = f"{DOCS}/users"


def text(value: str) -> dict[str, Any]:
    return {"stringValue": value}


def vec(*values: float) -> dict[str, Any]:
    return {"arrayValue": {"values": [{"doubleValue": x} for x in values]}}


async def docs(google: Google, rows: dict[str, dict[str, Any]]) -> None:
    """Writes the documents in one commit: each name of `rows` is a document of the users."""
    writes = [{"update": {"name": f"{USERS}/{name}", "fields": f}} for name, f in rows.items()]
    await google.ok("POST", f"/v1/{DB}/documents:commit", {"writes": writes})


def query(structured: dict[str, Any]) -> dict[str, Any]:
    return {"structuredQuery": {"from": [{"collectionId": "users"}], **structured}}


def found(answers: list[dict[str, Any]]) -> list[str]:
    return [a["document"]["name"].rsplit("/", 1)[1] for a in answers if "document" in a]


def by_n(*bounds: int) -> dict[str, Any]:
    """A cursor over the field n, at these values."""
    return {"values": [num(n) for n in bounds]}


async def test_a_collection_id_is_one_name_without_a_slash(google: Google) -> None:
    body = {"structuredQuery": {"from": [{"collectionId": "a/b"}]}}
    assert await google.refused("POST", f"/v1/{DOCS}:runQuery", body) == "INVALID_ARGUMENT"


async def test_a_document_without_the_ordered_field_is_left_out(google: Google) -> None:
    await docs(google, {"o1": {"n": num(1)}, "o2": {"other": num(2)}})
    answers = await google.ok(
        "POST",
        f"/v1/{DOCS}:runQuery",
        query({"orderBy": [{"field": {"fieldPath": "n"}}]}),
    )
    assert found(answers) == ["o1"]


async def test_a_cursor_has_at_most_one_value_for_each_ordered_field(google: Google) -> None:
    await docs(google, {"c1": {"n": num(1)}})
    body = query(
        {
            "orderBy": [{"field": {"fieldPath": "n"}}],
            "startAt": {"values": [num(1), text("a"), num(2)]},
        }
    )
    assert await google.refused("POST", f"/v1/{DOCS}:runQuery", body) == "INVALID_ARGUMENT"


async def test_an_end_cursor_includes_its_value_unless_it_says_before(google: Google) -> None:
    await docs(google, {"e0": {"n": num(0)}, "e1": {"n": num(1)}, "e2": {"n": num(2)}})
    order = [{"field": {"fieldPath": "n"}}]
    inclusive = await google.ok(
        "POST", f"/v1/{DOCS}:runQuery", query({"orderBy": order, "endAt": by_n(1)})
    )
    exclusive = await google.ok(
        "POST",
        f"/v1/{DOCS}:runQuery",
        query({"orderBy": order, "endAt": {**by_n(1), "before": True}}),
    )
    assert found(inclusive) == ["e0", "e1"]
    assert found(exclusive) == ["e0"]


async def test_a_descending_order_compares_the_cursor_the_other_way(google: Google) -> None:
    await docs(google, {"d0": {"n": num(0)}, "d1": {"n": num(1)}, "d2": {"n": num(2)}})
    body = query(
        {
            "orderBy": [{"field": {"fieldPath": "n"}, "direction": "DESCENDING"}],
            "startAt": {**by_n(1), "before": True},
        }
    )
    answers = await google.ok("POST", f"/v1/{DOCS}:runQuery", body)
    assert found(answers) == ["d1", "d0"]


async def test_a_nearest_query_sorts_by_the_measure_and_stops_at_the_limit(google: Google) -> None:
    await docs(
        google,
        {
            "near_a": {"v": vec(0, 0)},
            "near_b": {"v": vec(1, 0)},
            "near_c": {"v": vec(5, 5)},
            "near_d": {"v": vec(1, 2, 3)},
            "near_e": {"n": num(1)},
        },
    )
    nearest = {"vectorField": {"fieldPath": "v"}, "queryVector": vec(0, 0)}
    answers = await google.ok(
        "POST", f"/v1/{DOCS}:runQuery", query({"findNearest": {**nearest, "limit": 2}})
    )
    assert found(answers) == ["near_a", "near_b"]
    within = await google.ok(
        "POST",
        f"/v1/{DOCS}:runQuery",
        query({"findNearest": {**nearest, "distanceThreshold": 1.5}}),
    )
    assert found(within) == ["near_a", "near_b"]


async def test_a_cosine_nearest_query_compares_directions(google: Google) -> None:
    await docs(
        google,
        {"dir_a": {"v": vec(1, 0)}, "dir_b": {"v": vec(0, 1)}, "dir_c": {"v": vec(-1, 0)}},
    )
    nearest = {
        "vectorField": {"fieldPath": "v"},
        "queryVector": vec(1, 0),
        "distanceMeasure": "COSINE",
    }
    answers = await google.ok("POST", f"/v1/{DOCS}:runQuery", query({"findNearest": nearest}))
    assert found(answers) == ["dir_a", "dir_b", "dir_c"]


async def test_a_dot_product_threshold_keeps_the_documents_at_or_above_it(google: Google) -> None:
    await docs(
        google,
        {"dot_a": {"v": vec(1, 0)}, "dot_b": {"v": vec(0, 1)}, "dot_c": {"v": vec(-1, 0)}},
    )
    near = {
        "vectorField": {"fieldPath": "v"},
        "queryVector": vec(1, 0),
        "distanceMeasure": "DOT_PRODUCT",
    }
    above = await google.ok(
        "POST",
        f"/v1/{DOCS}:runQuery",
        query({"findNearest": {**near, "distanceThreshold": 0.5}}),
    )
    assert found(above) == ["dot_a"]
    from_minus_one = await google.ok(
        "POST",
        f"/v1/{DOCS}:runQuery",
        query({"findNearest": {**near, "distanceThreshold": -0.5}}),
    )
    assert found(from_minus_one) == ["dot_a", "dot_b"]


async def test_a_nearest_query_needs_a_known_measure_and_numeric_vector(google: Google) -> None:
    await docs(google, {"bad_v": {"v": vec(1, 0)}})
    unknown = {
        "vectorField": {"fieldPath": "v"},
        "queryVector": vec(1, 0),
        "distanceMeasure": "MANHATTAN",
    }
    not_numbers = {
        "vectorField": {"fieldPath": "v"},
        "queryVector": {"arrayValue": {"values": [text("x")]}},
    }
    for near in (unknown, not_numbers):
        body = query({"findNearest": near})
        assert await google.refused("POST", f"/v1/{DOCS}:runQuery", body) == "INVALID_ARGUMENT"


async def test_a_transaction_begun_by_a_query_comes_back_on_its_first_answer(
    google: Google,
) -> None:
    await docs(google, {"t1": {"n": num(1)}})
    body = query({})
    body["newTransaction"] = {"readOnly": {}}
    answers = await google.ok("POST", f"/v1/{DOCS}:runQuery", body)
    assert answers[0]["transaction"]
    assert "readTime" in answers[0]


async def test_a_query_in_an_open_transaction_keeps_its_token(google: Google) -> None:
    begun = await google.ok("POST", f"/v1/{DB}/documents:beginTransaction", {})
    answers = await google.ok(
        "POST",
        f"/v1/{DOCS}:runQuery",
        {**query({}), "transaction": begun["transaction"]},
    )
    assert answers[0]["transaction"] == begun["transaction"]


async def test_aggregates_cap_the_count_sum_floats_and_average_nothing_to_null(
    google: Google,
) -> None:
    await docs(
        google, {"g1": {"n": num(1)}, "g2": {"n": {"doubleValue": 2.5}}, "g3": {"n": num(3)}}
    )
    body = {
        "structuredAggregationQuery": {
            "aggregations": [
                {"alias": "capped", "count": {"upTo": "2"}},
                {"alias": "total", "sum": {"field": {"fieldPath": "n"}}},
                {"alias": "mean_of_nothing", "avg": {"field": {"fieldPath": "missing"}}},
            ],
            "structuredQuery": {"from": [{"collectionId": "users"}]},
        }
    }
    rows = await google.ok("POST", f"/v1/{DOCS}:runAggregationQuery", body)
    fields = rows[0]["result"]["aggregateFields"]
    assert fields["capped"] == num(2)
    assert fields["total"] == {"doubleValue": 6.5}
    assert fields["mean_of_nothing"] == {"nullValue": None}


async def test_a_partition_count_below_one_is_refused(google: Google) -> None:
    body = {
        "structuredQuery": {"from": [{"collectionId": "users", "allDescendants": True}]},
        "partitionCount": "0",
    }
    assert await google.refused("POST", f"/v1/{DOCS}:partitionQuery", body) == "INVALID_ARGUMENT"


async def test_collection_ids_page_by_a_token_in_name_order(google: Google) -> None:
    await docs(google, {"p1": {"n": num(1)}})
    await google.ok("POST", f"/v1/{DOCS}/pets?documentId=rex", {"fields": {}})
    first = await google.ok("POST", f"/v1/{DOCS}:listCollectionIds", {"pageSize": 1})
    assert first["collectionIds"] == ["pets"]
    assert first["nextPageToken"]
    second = await google.ok(
        "POST",
        f"/v1/{DOCS}:listCollectionIds",
        {"pageSize": 1, "pageToken": first["nextPageToken"]},
    )
    assert second == {"collectionIds": ["users"], "nextPageToken": ""}


async def test_collection_ids_under_a_document_are_its_subcollections(google: Google) -> None:
    await docs(google, {"sub1": {"n": num(1)}})
    await google.ok("POST", f"/v1/{USERS}/sub1/orders?documentId=o1", {"fields": {}})
    ids = await google.ok("POST", f"/v1/{USERS}/sub1:listCollectionIds", {})
    assert ids["collectionIds"] == ["orders"]


async def test_a_query_over_the_scan_limit_is_refused(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    await docs(google, {f"w{i:04d}": {"n": num(i)} for i in range(1001)})
    monkeypatch.setenv("GOOGLE_DATA_SCAN_LIMIT", "1000")
    body = query({})
    assert await google.refused("POST", f"/v1/{DOCS}:runQuery", body) == "RESOURCE_EXHAUSTED"


async def test_a_query_that_begins_a_read_write_transaction_returns_its_token(
    google: Google,
) -> None:
    await docs(google, {"rw1": {"n": num(1)}})
    body = query({})
    body["newTransaction"] = {"readWrite": {}}
    answers = await google.ok("POST", f"/v1/{DOCS}:runQuery", body)
    assert answers[0]["transaction"]


async def test_collection_ids_over_the_scan_limit_are_refused(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes = [
        {"update": {"name": f"{DOCS}/c{i:04d}/d", "fields": {"n": num(i)}}} for i in range(1001)
    ]
    await google.ok("POST", f"/v1/{DB}/documents:commit", {"writes": writes})
    monkeypatch.setenv("GOOGLE_DATA_SCAN_LIMIT", "1000")
    assert await google.refused("POST", f"/v1/{DOCS}:listCollectionIds", {}) == (
        "RESOURCE_EXHAUSTED"
    )
