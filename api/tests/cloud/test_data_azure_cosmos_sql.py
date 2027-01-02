"""The Cosmos SQL that the server runs, through the HTTP door to the database: functions, operators,
literals, paths, parameters, subqueries, joins, paging and aggregates, and the parts it refuses. The
results follow the rules of the query's own docs as the server states them. No network is used.
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.data import azure_cosmos_eval as evaluate
from app.config import Settings

from .data_azure_support import ACCOUNT, Master, cosmos_key, door

DOCS = "/dbs/d1/colls/c1/docs"
QUERY = {"content-type": "application/query+json", "x-ms-documentdb-isquery": "True"}
DATA = [
    {
        "id": "a",
        "pk": "p1",
        "name": "Ann",
        "age": 30,
        "tags": ["x", "y"],
        "addr": {"city": "Oslo"},
        "score": 1.5,
        "on": True,
        "note": None,
        "items": [{"k": 1}, {"k": 2}],
    },
    {
        "id": "b",
        "pk": "p1",
        "name": "Bob",
        "age": 40,
        "tags": ["y"],
        "addr": {"city": "Rome"},
        "score": 2.5,
        "on": False,
        "items": [],
    },
    {
        "id": "c",
        "pk": "p2",
        "name": "Cy",
        "age": 25,
        "tags": [],
        "addr": {"city": "Oslo"},
        "on": True,
        "items": [{"k": 3}],
    },
    {
        "id": "d",
        "pk": "p2",
        "name": "dee",
        "age": 50,
        "tags": ["z"],
        "items": [{"k": 4}, {"k": 5}],
    },
]


@pytest.fixture
async def sql(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Master]:
    monkeypatch.setenv("AZURE_COSMOS_ENABLED", "true")
    key = await cosmos_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        client = Master(http, key, ACCOUNT)
        made = await client.call("POST", "/dbs", {"id": "d1"})
        assert made.status_code == 201, made.text
        body = {"id": "c1", "partitionKey": {"paths": ["/pk"], "kind": "Hash", "version": 2}}
        assert (await client.call("POST", "/dbs/d1/colls", body)).status_code == 201
        for doc in DATA:
            made = await client.send(
                "POST",
                DOCS,
                "docs",
                "dbs/d1/colls/c1",
                doc,
                {"x-ms-documentdb-partitionkey": json.dumps([doc["pk"]])},
            )
            assert made.status_code == 201, made.text
        yield client


async def query(
    client: Master, text: str, params: list[dict[str, Any]] | None = None
) -> httpx.Response:
    body: dict[str, Any] = {"query": text}
    if params is not None:
        body["parameters"] = params
    return await client.call("POST", DOCS, body, QUERY)


async def values(client: Master, text: str) -> list[Any]:
    got = await query(client, text)
    assert got.status_code == 200, got.text
    return got.json()["Documents"]


def message(response: httpx.Response) -> str:
    return response.json()["message"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SELECT VALUE c.name FROM c WHERE STARTSWITH(c.name, 'A')", ["Ann"]),
        ("SELECT VALUE ENDSWITH(c.name, 'b') FROM c WHERE c.id = 'b'", [True]),
        ("SELECT VALUE CONTAINS(c.name, 'ee') FROM c WHERE c.id = 'd'", [True]),
        ("SELECT VALUE LOWER(c.name) FROM c WHERE c.id = 'a'", ["ann"]),
        ("SELECT VALUE UPPER(c.name) FROM c WHERE c.id = 'a'", ["ANN"]),
        ("SELECT VALUE LENGTH(c.name) FROM c WHERE c.id = 'a'", [3]),
        ("SELECT VALUE TRIM('  x ') FROM c WHERE c.id = 'a'", ["x"]),
        ("SELECT VALUE REPLACE(c.name, 'n', 'N') FROM c WHERE c.id = 'a'", ["ANN"]),
        ("SELECT VALUE SUBSTRING(c.name, 1, 2) FROM c WHERE c.id = 'b'", ["ob"]),
        ("SELECT VALUE CONCAT(c.name, '-', c.pk) FROM c WHERE c.id = 'a'", ["Ann-p1"]),
        ("SELECT VALUE STARTSWITH(c.age, 'x') FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE ARRAY_CONTAINS(c.tags, 'y') FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE ARRAY_CONTAINS(c.items, {'k': 1}, true) FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE ARRAY_CONTAINS(c.name, 'Ann') FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE ARRAY_LENGTH(c.tags) FROM c WHERE c.id = 'a'", [2]),
        ("SELECT VALUE ARRAY_LENGTH(c.name) FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE IS_DEFINED(c.score) FROM c WHERE c.id = 'c'", [False]),
        ("SELECT VALUE IS_NULL(c.note) FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE IS_STRING(c.name) FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE IS_NUMBER(c.age) FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE IS_BOOL(c.on) FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE IS_ARRAY(c.tags) FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE IS_OBJECT(c.addr) FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE IS_PRIMITIVE(c.name) FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE ABS(-c.age) FROM c WHERE c.id = 'a'", [30]),
        ("SELECT VALUE CEILING(c.score) FROM c WHERE c.id = 'a'", [2]),
        ("SELECT VALUE FLOOR(c.score) FROM c WHERE c.id = 'a'", [1]),
        ("SELECT VALUE ROUND(c.score) FROM c WHERE c.id = 'a'", [2]),
        ("SELECT VALUE SQRT(16) FROM c WHERE c.id = 'a'", [4.0]),
        ("SELECT VALUE SQRT(-1) FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE ABS(c.name) FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE c.age * 2 + 1 FROM c WHERE c.id = 'a'", [61]),
        ("SELECT VALUE c.age % 7 FROM c WHERE c.id = 'a'", [2]),
        ("SELECT VALUE c.age / 0 FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE c.age / 4 FROM c WHERE c.id = 'a'", [7.5]),
        ("SELECT VALUE c.age - 10 FROM c WHERE c.id = 'a'", [20]),
        ("SELECT VALUE c.name + 1 FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE c.name || '!' FROM c WHERE c.id = 'a'", ["Ann!"]),
        ("SELECT VALUE c.age || 'x' FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE c.age BETWEEN 25 AND 40 FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE [1, 'x'] FROM c WHERE c.id = 'a'", [[1, "x"]]),
        ("SELECT VALUE [] FROM c WHERE c.id = 'a'", [[]]),
        ("SELECT VALUE {'k': c.age} FROM c WHERE c.id = 'a'", [{"k": 30}]),
        ("SELECT VALUE {} FROM c WHERE c.id = 'a'", [{}]),
        ("SELECT VALUE null FROM c WHERE c.id = 'a'", [None]),
        ("SELECT VALUE undefined FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE true FROM c WHERE c.id = 'a'", [True]),
        ("SELECT VALUE c['name'] FROM c WHERE c.id = 'a'", ["Ann"]),
        ("SELECT VALUE c.items[0].k FROM c WHERE c.id = 'a'", [1]),
        ("SELECT VALUE c.items[9].k FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE c.addr.city FROM c WHERE c.id = 'b'", ["Rome"]),
    ],
)
async def test_an_expression_gives_the_value_the_query_states(
    sql: Master, text: str, expected: list[Any]
) -> None:
    assert await values(sql, text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SELECT VALUE c.id FROM c WHERE c.age >= 30 AND c.age <= 40 ORDER BY c.id", ["a", "b"]),
        ("SELECT VALUE c.id FROM c WHERE c.age BETWEEN 25 AND 40 ORDER BY c.id", ["a", "b", "c"]),
        ("SELECT VALUE c.id FROM c WHERE c.age NOT BETWEEN 25 AND 40 ORDER BY c.id", ["d"]),
        ("SELECT VALUE c.id FROM c WHERE c.name IN ('Ann', 'Cy') ORDER BY c.id", ["a", "c"]),
        ("SELECT VALUE c.id FROM c WHERE c.name NOT IN ('Ann') ORDER BY c.id", ["b", "c", "d"]),
        ("SELECT VALUE c.id FROM c WHERE c.pk <> 'p1' ORDER BY c.id", ["c", "d"]),
        ("SELECT VALUE c.id FROM c WHERE NOT (c.pk = 'p1') ORDER BY c.id", ["c", "d"]),
        ("SELECT VALUE c.id FROM c WHERE c.pk = 'p1' OR c.age = 25 ORDER BY c.id", ["a", "b", "c"]),
        ("SELECT VALUE c.id FROM c WHERE c.score > 2 ORDER BY c.id", ["b"]),
        ("SELECT VALUE c.id FROM c WHERE c.score < 2 ORDER BY c.id", ["a"]),
        ("SELECT VALUE c.id FROM c WHERE c.score <= 1.5 ORDER BY c.id", ["a"]),
        ("SELECT VALUE c.id FROM c WHERE c.name = 'ann' ORDER BY c.id", []),
        ("SELECT VALUE c.id FROM c WHERE c.on = true ORDER BY c.id", ["a", "c"]),
        ("SELECT VALUE c.id FROM c WHERE c.age = '30' ORDER BY c.id", []),
        ("SELECT VALUE c.id FROM c WHERE c.tags = c.tags ORDER BY c.id", ["a", "b", "c", "d"]),
    ],
)
async def test_a_where_clause_keeps_the_rows_it_holds_for(
    sql: Master, text: str, expected: list[str]
) -> None:
    assert await values(sql, text) == expected


async def test_the_parameters_give_the_values_of_the_names(sql: Master) -> None:
    got = await query(
        sql, "SELECT VALUE c.id FROM c WHERE c.name = @n", [{"name": "@n", "value": "Bob"}]
    )
    assert got.json()["Documents"] == ["b"]
    missing = await query(sql, "SELECT VALUE c.id FROM c WHERE c.name = @nobody")
    assert missing.status_code == 400
    assert "has no value" in message(missing)


async def test_subqueries_give_arrays_existence_and_scalars(sql: Master) -> None:
    arr = await values(
        sql, "SELECT VALUE ARRAY(SELECT VALUE t FROM t IN c.tags) FROM c WHERE c.id = 'a'"
    )
    assert arr == [["x", "y"]]
    exists = await values(
        sql,
        "SELECT VALUE EXISTS(SELECT VALUE t FROM t IN c.tags WHERE t = 'y') "
        "FROM c WHERE c.id = 'a'",
    )
    assert exists == [True]
    absent = await values(
        sql,
        "SELECT VALUE EXISTS(SELECT VALUE t FROM t IN c.tags WHERE t = 'q') "
        "FROM c WHERE c.id = 'a'",
    )
    assert absent == [False]
    scalar = await values(
        sql, "SELECT VALUE (SELECT VALUE COUNT(1) FROM t IN c.items) FROM c WHERE c.id = 'a'"
    )
    assert scalar == [2]
    none = await values(
        sql, "SELECT VALUE (SELECT VALUE t FROM t IN c.tags WHERE t = 'q') FROM c WHERE c.id = 'a'"
    )
    assert none == []
    many = await query(
        sql, "SELECT VALUE (SELECT VALUE t FROM t IN c.tags) FROM c WHERE c.id = 'a'"
    )
    assert many.status_code == 400
    assert "more than one value" in message(many)


async def test_a_join_over_an_array_makes_a_row_for_each_value(sql: Master) -> None:
    got = await values(sql, "SELECT c.id, t AS tag FROM c JOIN t IN c.tags WHERE c.id = 'a'")
    assert got == [{"id": "a", "tag": "x"}, {"id": "a", "tag": "y"}]


async def test_distinct_top_offset_and_order_shape_the_rows(sql: Master) -> None:
    assert await values(sql, "SELECT DISTINCT VALUE c.pk FROM c") == ["p1", "p2"]
    assert await values(sql, "SELECT TOP 2 VALUE c.id FROM c ORDER BY c.id") == ["a", "b"]
    assert await values(sql, "SELECT VALUE c.id FROM c ORDER BY c.id OFFSET 1 LIMIT 2") == [
        "b",
        "c",
    ]
    assert await values(sql, "SELECT VALUE c.id FROM c ORDER BY c.age DESC") == ["d", "b", "a", "c"]


async def test_aggregates_over_the_matching_rows(sql: Master) -> None:
    assert await values(sql, "SELECT VALUE SUM(c.age) FROM c") == [145]
    assert await values(sql, "SELECT VALUE AVG(c.age) FROM c") == [36.25]
    assert await values(sql, "SELECT VALUE MIN(c.age) FROM c") == [25]
    assert await values(sql, "SELECT VALUE MAX(c.name) FROM c") == ["dee"]
    assert await values(sql, "SELECT VALUE COUNT(c.score) FROM c") == [2]
    assert await values(sql, "SELECT VALUE SUM(c.name) FROM c") == []
    named = await values(sql, "SELECT COUNT(1) AS total, SUM(c.age) AS s FROM c")
    assert named == [{"total": 4, "s": 145}]


async def test_an_aggregate_with_a_plain_item_or_inside_an_expression_is_refused(
    sql: Master,
) -> None:
    plain = await query(sql, "SELECT c.id, COUNT(1) FROM c")
    assert plain.status_code == 400
    assert "every selected item must be an aggregate" in message(plain)
    inside = await query(sql, "SELECT VALUE COUNT(1) + 1 FROM c")
    assert inside.status_code == 400
    in_where = await query(sql, "SELECT VALUE c.id FROM c WHERE COUNT(1) > 1")
    assert in_where.status_code == 400
    assert "whole selected item" in message(in_where)


async def test_a_function_that_is_not_built_is_refused(sql: Master) -> None:
    got = await query(sql, "SELECT VALUE FOO(c.id) FROM c")
    assert got.status_code == 400
    assert "FOO is not built" in message(got)


async def test_a_word_the_server_refuses_is_named(sql: Master) -> None:
    for text, word in [
        ("SELECT VALUE c.id FROM c WHERE c.id = ?", "?"),
        ("SELECT c.id FROM c UNION SELECT c.id FROM c", "UNION"),
        ("SELECT c.pk FROM c GROUP BY c.pk HAVING COUNT(1) > 1", "HAVING"),
    ]:
        got = await query(sql, text)
        assert got.status_code == 400, text
        assert word in message(got)


async def test_a_bracket_in_a_path_takes_a_quoted_name_or_a_number(sql: Master) -> None:
    got = await query(sql, "SELECT VALUE c[name] FROM c")
    assert got.status_code == 400
    assert "quotes or a number" in message(got)


async def test_a_query_that_is_nested_too_deep_is_refused(sql: Master) -> None:
    nested = "(" * 70 + "1" + ")" * 70
    got = await query(sql, f"SELECT VALUE {nested} FROM c")
    assert got.status_code == 400
    assert "nested too deeply" in message(got)
    nots = "NOT " * 70 + "true"
    assert (await query(sql, f"SELECT VALUE c.id FROM c WHERE {nots}")).status_code == 400


async def test_a_query_over_the_sql_limit_is_refused(
    sql: Master, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_COSMOS_SQL_BYTES", "1024")
    long_text = "SELECT VALUE c.id FROM c WHERE c.id = '" + "x" * 2000 + "'"
    got = await query(sql, long_text)
    assert got.status_code == 400


@pytest.mark.parametrize("every", [1, 2])
async def test_a_query_that_runs_past_its_time_is_stopped(
    sql: Master, monkeypatch: pytest.MonkeyPatch, every: int
) -> None:
    monkeypatch.setenv("AZURE_DATA_QUERY_SECONDS", "0.000001")
    monkeypatch.setattr(evaluate, "DEADLINE_EVERY", every)
    got = await query(sql, "SELECT VALUE c.id FROM c JOIN t IN c.tags")
    assert got.status_code == 408


async def test_a_join_that_makes_too_many_rows_is_refused(
    sql: Master, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evaluate, "MAX_TUPLES", 2)
    got = await query(sql, "SELECT VALUE t FROM c JOIN t IN c.tags")
    assert got.status_code == 400
    assert "more rows than the server allows" in message(got)


async def test_a_join_over_an_item_that_is_not_an_array_makes_no_row(sql: Master) -> None:
    got = await values(sql, "SELECT VALUE t FROM c JOIN t IN c.name WHERE c.id = 'a'")
    assert got == []


@pytest.mark.parametrize(
    ("order", "expected"),
    [
        ("c.note", ["b", "c", "d", "a"]),
        ("c.on", ["d", "b", "a", "c"]),
        ("c.tags", ["a", "b", "d", "c"]),
        ("c.addr", ["d", "a", "c", "b"]),
        ("c.name", ["a", "b", "c", "d"]),
    ],
)
async def test_order_by_ranks_undefined_null_boolean_array_and_object(
    sql: Master, order: str, expected: list[str]
) -> None:
    assert await values(sql, f"SELECT VALUE c.id FROM c ORDER BY {order}") == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SELECT VALUE 'a\\u0041' FROM c WHERE c.id = 'a'", ["aA"]),
        ("SELECT VALUE 'x\\ty' FROM c WHERE c.id = 'a'", ["x\ty"]),
        ("SELECT VALUE 'it\\'s' FROM c WHERE c.id = 'a'", ["it's"]),
        ("SELECT VALUE name FROM c WHERE c.id = 'a'", ["Ann"]),
        ("SELECT VALUE LOWER(c.nope) FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE SUBSTRING(c.age, 0, 1) FROM c WHERE c.id = 'a'", []),
        ("SELECT VALUE c.id FROM c WHERE c.tags < c.tags", []),
        ("SELECT VALUE MIN(c.nope) FROM c", []),
        ("SELECT VALUE COUNT(1) FROM c GROUP BY c.pk", [2, 2]),
        ("SELECT VALUE c.nope FROM c GROUP BY c.nope", []),
    ],
)
async def test_escapes_and_undefined_values_follow_the_query_rules(
    sql: Master, text: str, expected: list[Any]
) -> None:
    assert await values(sql, text) == expected


async def test_an_unknown_escape_in_a_string_is_refused(sql: Master) -> None:
    got = await query(sql, "SELECT VALUE 'a\\q' FROM c WHERE c.id = 'a'")
    assert got.status_code == 400
    assert "escape it does not know" in message(got)
    short = await query(sql, "SELECT VALUE 'a\\u12' FROM c WHERE c.id = 'a'")
    assert short.status_code == 400


async def test_a_count_needs_an_argument(sql: Master) -> None:
    got = await query(sql, "SELECT VALUE COUNT() FROM c")
    assert got.status_code == 400
    assert "COUNT needs an argument" in message(got)


def test_undefined_is_equal_only_to_itself() -> None:
    from app.cloud.data.azure_cosmos_tree import UNDEFINED

    assert UNDEFINED == UNDEFINED
    assert UNDEFINED != 0
    assert hash(UNDEFINED) == 0


async def test_a_very_long_number_is_refused_not_read(sql: Master) -> None:
    got = await query(sql, "SELECT VALUE " + "1" * 5000 + " FROM c")
    assert got.status_code == 400
    assert "too long" in message(got)


async def test_a_string_built_past_the_text_limit_is_refused(sql: Master) -> None:
    big = {"id": "big", "pk": "p1", "big": "x" * 1_500_000}
    made = await sql.send(
        "POST",
        DOCS,
        "docs",
        "dbs/d1/colls/c1",
        big,
        {"x-ms-documentdb-partitionkey": json.dumps(["p1"])},
    )
    assert made.status_code == 201, made.text
    doubled = await query(sql, "SELECT VALUE CONCAT(c.big, c.big) FROM c WHERE c.id = 'big'")
    assert doubled.status_code == 400
    assert "longer than the server allows" in message(doubled)
    grown = await query(sql, "SELECT VALUE REPLACE(c.big, 'x', 'yyyy') FROM c WHERE c.id = 'big'")
    assert grown.status_code == 400


async def test_a_negated_aggregate_is_refused_as_part_of_an_expression(sql: Master) -> None:
    got = await query(sql, "SELECT VALUE -COUNT(1) FROM c")
    assert got.status_code == 400
    assert "whole selected item" in message(got) or "must be an aggregate" in message(got)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SELECT VALUE {a: c.age} FROM c WHERE c.id = 'a'", [{"a": 30}]),
        ("SELECT VALUE {'k': 1, 'j': 2} FROM c WHERE c.id = 'a'", [{"k": 1, "j": 2}]),
        ("SELECT VALUE (SELECT VALUE 5) FROM c WHERE c.id = 'a'", [5]),
        ("SELECT VALUE x.id FROM c AS x WHERE x.id = 'a'", ["a"]),
        ("SELECT VALUE x.id FROM c x WHERE x.id = 'a'", ["a"]),
        ("SELECT VALUE c.id FROM c ORDER BY c.id LIMIT 2", ["a", "b"]),
        ("SELECT VALUE c.id FROM c ORDER BY c.pk, c.age DESC", ["b", "a", "d", "c"]),
        (
            "SELECT c.pk, c.on, COUNT(1) AS n FROM c GROUP BY c.pk, c.on",
            [
                {"pk": "p1", "on": True, "n": 1},
                {"pk": "p1", "on": False, "n": 1},
                {"pk": "p2", "on": True, "n": 1},
                {"pk": "p2", "n": 1},
            ],
        ),
    ],
)
async def test_a_query_shape_the_parser_builds(sql: Master, text: str, expected: list[Any]) -> None:
    assert await values(sql, text) == expected


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("SELECT VALUE c.age BETWEEN 1 40 FROM c", "needs AND here"),
        ("SELECT VALUE c.id FROM c WHERE c.age =", "ends too early"),
        ("SELECT VALUE c.id FROM c WHERE c.age NOT 5", "NOT here needs BETWEEN or IN"),
        ("SELECT VALUE EXISTS(1) FROM c", "EXISTS is not built"),
        ("SELECT VALUE HAVING FROM c", "HAVING is not built"),
        ("SELECT VALUE c.id FROM c WHERE c.id § 'a'", "character the server does not read"),
        ("SELECT TOP x VALUE c.id FROM c", "whole number"),
        ("SELECT VALUE c.id, c.pk FROM c", "exactly one expression"),
        ("SELECT VALUE c.id FROM c extra words", "extra text at the end"),
        ("SELECT VALUE t FROM c.tags AS t", "Iterating a field in FROM"),
        ("SELECT VALUE c.id FROM c, d", "Several sources in FROM"),
        ("SELECT VALUE c.id FROM c JOIN 5 IN c.tags", "names its value with a word"),
    ],
)
async def test_a_query_the_parser_does_not_build_is_refused(
    sql: Master, text: str, reason: str
) -> None:
    got = await query(sql, text)
    assert got.status_code == 400, text
    assert reason in message(got), text
