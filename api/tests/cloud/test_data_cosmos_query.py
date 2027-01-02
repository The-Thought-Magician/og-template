"""Cosmos queries with GROUP BY, JOIN over arrays, subqueries, and hierarchical partition keys,
through the HTTP door to the database. The topology call is refused. Nothing here needs a network.
"""

import base64
import json
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.data import azure_cosmos_eval, azure_keys
from app.cloud.data import azure_cosmos_sql as sql
from app.cloud.data.azure_errors import Failure
from app.config import Settings

from .data_azure_support import Master

ACCOUNT = "query-acct"
QUERY = {"content-type": "application/query+json", "x-ms-documentdb-isquery": "True"}
DOCS = [
    {"id": "a", "tenant": "t1", "dept": "eng", "n": 1, "tags": ["x", "y"]},
    {"id": "b", "tenant": "t1", "dept": "eng", "n": 5, "tags": ["y"]},
    {"id": "c", "tenant": "t2", "dept": "ops", "n": 3, "tags": []},
    {"id": "d", "tenant": "t2"},
]


def pk(*values: str) -> dict[str, str]:
    """The partition key header of a hierarchical key, one value per path."""
    return {"x-ms-documentdb-partitionkey": json.dumps(list(values))}


async def query(client: Master, text: str, container: str = "people") -> httpx.Response:
    return await client.send(
        "POST",
        f"/dbs/d1/colls/{container}/docs",
        "docs",
        f"dbs/d1/colls/{container}",
        {"query": text},
        QUERY,
    )


async def rows(client: Master, text: str) -> list:
    got = await query(client, text)
    assert got.status_code == 200, got.text
    return got.json()["Documents"]


@pytest.fixture
async def cosmos(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Master]:
    monkeypatch.setenv("AZURE_COSMOS_ENABLED", "true")
    async with cloud.state.sessions.begin() as session:
        text = await azure_keys.make_cosmos(session, cloud_settings, ACCOUNT, "")
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        client = Master(http, base64.b64decode(text), ACCOUNT)
        assert (await client.send("POST", "/dbs", "dbs", "", {"id": "d1"})).status_code == 201
        body = {
            "id": "people",
            "partitionKey": {"paths": ["/tenant"], "kind": "Hash", "version": 2},
        }
        assert (
            await client.send("POST", "/dbs/d1/colls", "colls", "dbs/d1", body)
        ).status_code == 201
        for doc in DOCS:
            made = await client.send(
                "POST",
                "/dbs/d1/colls/people/docs",
                "docs",
                "dbs/d1/colls/people",
                doc,
                {"x-ms-documentdb-partitionkey": json.dumps([doc["tenant"]])},
            )
            assert made.status_code == 201, made.text
        yield client


# GROUP BY


async def test_group_by_counts_and_sums_per_key(cosmos: Master) -> None:
    got = await rows(
        cosmos, "SELECT c.dept, COUNT(1) AS total, SUM(c.n) AS sum FROM c GROUP BY c.dept"
    )
    assert got == [
        {"dept": "eng", "total": 2, "sum": 6},
        {"dept": "ops", "total": 1, "sum": 3},
        {"total": 1},
    ]


async def test_group_by_refuses_an_item_that_is_neither_key_nor_aggregate(cosmos: Master) -> None:
    got = await query(cosmos, "SELECT c.dept, c.n FROM c GROUP BY c.dept")
    assert got.status_code == 400
    assert "group expression or an aggregate" in got.json()["message"]


async def test_order_by_with_group_by_is_refused(cosmos: Master) -> None:
    got = await query(cosmos, "SELECT c.dept FROM c GROUP BY c.dept ORDER BY c.dept")
    assert got.status_code == 400


async def test_having_is_refused(cosmos: Master) -> None:
    got = await query(
        cosmos, "SELECT c.dept, COUNT(1) AS n FROM c GROUP BY c.dept HAVING COUNT(1) > 1"
    )
    assert got.status_code == 400
    assert "HAVING" in got.json()["message"]


# JOIN over arrays


async def test_join_makes_one_row_per_array_value(cosmos: Master) -> None:
    got = await rows(cosmos, "SELECT c.id, t AS tag FROM c JOIN t IN c.tags")
    assert got == [{"id": "a", "tag": "x"}, {"id": "a", "tag": "y"}, {"id": "b", "tag": "y"}]


async def test_join_filters_on_the_array_value(cosmos: Master) -> None:
    assert await rows(cosmos, 'SELECT VALUE c.id FROM c JOIN t IN c.tags WHERE t = "y"') == [
        "a",
        "b",
    ]


async def test_select_star_with_join_is_refused(cosmos: Master) -> None:
    got = await query(cosmos, "SELECT * FROM c JOIN t IN c.tags")
    assert got.status_code == 400


async def test_subquery_in_join_and_from_are_refused(cosmos: Master) -> None:
    for text in [
        "SELECT c.id FROM c JOIN (SELECT VALUE t FROM t IN c.tags) AS x",
        "SELECT VALUE x FROM (SELECT VALUE c FROM c) x",
    ]:
        assert (await query(cosmos, text)).status_code == 400


# Subqueries


async def test_scalar_count_subquery_in_the_projection(cosmos: Master) -> None:
    got = await rows(
        cosmos,
        'SELECT c.id, (SELECT VALUE COUNT(1) FROM t IN c.tags) AS n FROM c WHERE c.tenant = "t1"',
    )
    assert got == [{"id": "a", "n": 2}, {"id": "b", "n": 1}]


async def test_exists_subquery_filters_rows(cosmos: Master) -> None:
    got = await rows(
        cosmos,
        'SELECT VALUE c.id FROM c WHERE EXISTS (SELECT VALUE t FROM t IN c.tags WHERE t = "x")',
    )
    assert got == ["a"]


async def test_array_subquery_projects_a_list(cosmos: Master) -> None:
    got = await rows(
        cosmos,
        'SELECT c.id, ARRAY (SELECT VALUE t FROM t IN c.tags) AS tags FROM c WHERE c.id = "a"',
    )
    assert got == [{"id": "a", "tags": ["x", "y"]}]


async def test_scalar_subquery_with_two_values_is_refused(cosmos: Master) -> None:
    got = await query(
        cosmos, 'SELECT VALUE (SELECT VALUE t FROM t IN c.tags) FROM c WHERE c.id = "a"'
    )
    assert got.status_code == 400


async def test_subqueries_nest_only_so_far(cosmos: Master) -> None:
    inner = "1"
    for _ in range(9):
        inner = f"(SELECT VALUE {inner})"
    assert (await query(cosmos, f"SELECT VALUE {inner} FROM c")).status_code == 400


# Hierarchical partition keys


async def test_hierarchical_container_keeps_its_paths(cosmos: Master) -> None:
    body = {
        "id": "tenants",
        "partitionKey": {"paths": ["/tenant", "/user"], "kind": "MultiHash", "version": 2},
    }
    made = await cosmos.send("POST", "/dbs/d1/colls", "colls", "dbs/d1", body)
    assert made.status_code == 201, made.text
    assert made.json()["partitionKey"] == {
        "paths": ["/tenant", "/user"],
        "kind": "MultiHash",
        "version": 2,
    }


async def test_hierarchical_documents_take_one_value_per_path(cosmos: Master) -> None:
    body = {
        "id": "tenants",
        "partitionKey": {"paths": ["/tenant", "/user"], "kind": "MultiHash", "version": 2},
    }
    assert (await cosmos.send("POST", "/dbs/d1/colls", "colls", "dbs/d1", body)).status_code == 201
    doc = {"id": "s1", "tenant": "t1", "user": "u1"}
    made = await cosmos.send(
        "POST", "/dbs/d1/colls/tenants/docs", "docs", "dbs/d1/colls/tenants", doc, pk("t1", "u1")
    )
    assert made.status_code == 201, made.text
    link = "dbs/d1/colls/tenants/docs/s1"
    read = await cosmos.send(
        "GET", "/dbs/d1/colls/tenants/docs/s1", "docs", link, None, pk("t1", "u1")
    )
    assert read.status_code == 200
    wrong = await cosmos.send("GET", "/dbs/d1/colls/tenants/docs/s1", "docs", link, None, pk("t1"))
    assert wrong.status_code == 400


async def test_hierarchical_key_shapes_are_refused(cosmos: Master) -> None:
    shapes = [
        {"paths": ["/a"], "kind": "MultiHash", "version": 2},
        {"paths": ["/a", "/b", "/c", "/d"], "kind": "MultiHash", "version": 2},
        {"paths": ["/a", "/b"], "kind": "MultiHash", "version": 1},
        {"paths": ["/a", "/a"], "kind": "MultiHash", "version": 2},
        {"paths": ["/a", "/b"], "kind": "Hash", "version": 2},
    ]
    for index, key in enumerate(shapes):
        body = {"id": f"bad{index}", "partitionKey": key}
        assert (
            await cosmos.send("POST", "/dbs/d1/colls", "colls", "dbs/d1", body)
        ).status_code == 400


# The topology call


async def test_topology_is_refused_with_a_reason(cosmos: Master) -> None:
    got = await cosmos.send("GET", "/topology", "topology", "")
    assert got.status_code == 400
    assert "regions" in got.json()["message"]


# The parser and the evaluator, without HTTP


def test_the_tree_keeps_joins_groups_and_subqueries() -> None:
    parsed = sql.parse_query(
        "SELECT c.a, COUNT(1) AS n FROM c JOIN t IN c.tags GROUP BY c.a", 10_000
    )
    assert [name for name, _ in parsed.joins] == ["t"]
    assert len(parsed.group) == 1
    assert parsed.aggregate is False


def test_the_join_row_cap_is_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(azure_cosmos_eval, "MAX_TUPLES", 2)
    parsed = sql.parse_query("SELECT VALUE t FROM c JOIN t IN c.tags", 10_000)
    with pytest.raises(Failure):
        azure_cosmos_eval.run(parsed, [{"tags": [1, 2, 3]}], {}, 5.0)


def test_a_subquery_from_needs_alias_in_field() -> None:
    with pytest.raises(Failure):
        sql.parse_query("SELECT (SELECT VALUE c FROM c) FROM c", 10_000)
