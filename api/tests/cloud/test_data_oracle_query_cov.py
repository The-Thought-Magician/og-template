"""The queries of Oracle NoSQL over HTTP: which rows a condition keeps, each refusal of a statement
or a value, the limits on rows and bytes, the paging tokens, expired rows, and the summary and plan
of a statement. Each call goes through the same signed door as the other Oracle tests."""

from datetime import UTC, datetime
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update

from app.cloud.data.tables_oracle import NosqlRow

from .test_data_oracle_borneo import COMPARTMENT, KEY, Borneo, borneo, make_users  # noqa: F401
from .test_data_oracle_review import send

ROWS = f"/20190828/tables/users/rows?compartmentId={COMPARTMENT}"
QUERY = "/20190828/query"


async def put_user(api: Borneo, number: int, name: str | None) -> None:
    value: dict[str, object] = {"id": number, "name": name}
    response = await send(api, KEY, api.private, "PUT", ROWS, {"value": value})
    assert response.status_code == 200, response.text


async def seed(api: Borneo) -> None:
    """Four rows: ids 1 to 3 named ada, bob and cy, and id 4 with no name."""
    await make_users(api)
    for number, name in [(1, "ada"), (2, "bob"), (3, "cy"), (4, None)]:
        await put_user(api, number, name)


async def ask(api: Borneo, statement: str, **extra: object) -> httpx.Response:
    body: dict[str, object] = {"statement": statement, "compartmentId": COMPARTMENT, **extra}
    return await send(api, KEY, api.private, "POST", QUERY, body)


async def ids(api: Borneo, statement: str, **extra: object) -> list[int]:
    response = await ask(api, statement, **extra)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


async def test_comparisons_keep_the_rows_they_match_and_never_a_null(borneo: Borneo) -> None:
    await seed(borneo)
    assert await ids(borneo, "SELECT * FROM users WHERE id > 1") == [2, 3, 4]
    assert await ids(borneo, "SELECT * FROM users WHERE id >= 3") == [3, 4]
    assert await ids(borneo, "SELECT * FROM users WHERE id < 3") == [1, 2]
    assert await ids(borneo, "SELECT * FROM users WHERE id <= 2") == [1, 2]
    assert await ids(borneo, "SELECT * FROM users WHERE id = 2") == [2]
    assert await ids(borneo, "SELECT * FROM users WHERE id <> 2") == [1, 3, 4]
    assert await ids(borneo, "SELECT * FROM users WHERE name <> 'ada'") == [2, 3]
    assert await ids(borneo, "SELECT * FROM users WHERE id > $min", variables={"min": 2}) == [3, 4]


async def test_or_not_null_tests_and_lists_pick_the_rows_they_name(borneo: Borneo) -> None:
    await seed(borneo)
    assert await ids(borneo, "SELECT * FROM users WHERE id = 1 OR id = 3") == [1, 3]
    assert await ids(borneo, "SELECT * FROM users WHERE NOT id = 2") == [1, 3, 4]
    assert await ids(borneo, "SELECT * FROM users WHERE name IS NULL") == [4]
    assert await ids(borneo, "SELECT * FROM users WHERE name IS NOT NULL") == [1, 2, 3]
    assert await ids(borneo, "SELECT * FROM users WHERE id IN (1, 3)") == [1, 3]
    assert await ids(borneo, "SELECT * FROM users WHERE id NOT IN (1, 3)") == [2, 4]
    assert await ids(borneo, "SELECT * FROM users WHERE name IN ('ada')") == [1]
    assert await ids(borneo, "SELECT * FROM users WHERE name NOT IN ('ada')") == [2, 3]


async def test_a_projection_returns_only_the_named_columns(borneo: Borneo) -> None:
    await seed(borneo)
    response = await ask(borneo, "SELECT name FROM users WHERE id = 2")
    assert response.json()["items"] == [{"name": "bob"}]


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT nope FROM users",
        "SELECT * FROM users WHERE nope = 1",
        "SELECT * FROM users WHERE id = 1 OR nope IS NULL",
        "SELECT * FROM users WHERE NOT nope = 1",
        "SELECT * FROM users WHERE nope IN (1)",
        "SELECT * FROM users WHERE nope IS NULL",
        "SELECT * FROM users ORDER BY nope",
    ],
)
async def test_a_name_the_table_does_not_have_is_refused(borneo: Borneo, statement: str) -> None:
    await seed(borneo)
    response = await ask(borneo, statement)
    assert response.status_code == 400
    assert response.json()["code"] == "InvalidParameter"


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM users OFFSET 1",
        "SELECT * FROM users ORDER BY name",
        "SELECT * FROM users ORDER BY id, name",
        "SELECT * FROM users ORDER BY id DESC",
    ],
)
async def test_an_offset_or_an_order_the_scan_cannot_keep_is_refused(
    borneo: Borneo, statement: str
) -> None:
    await seed(borneo)
    assert (await ask(borneo, statement)).status_code == 400


async def test_an_ascending_order_on_the_key_is_read_in_key_order(borneo: Borneo) -> None:
    await seed(borneo)
    assert await ids(borneo, "SELECT * FROM users ORDER BY id ASC") == [1, 2, 3, 4]


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM users WHERE id > 'abc'",
        "SELECT * FROM users WHERE id IN (1, 'x')",
        "SELECT * FROM users WHERE 1 = 2",
        "SELECT * FROM users WHERE id > $x",
    ],
)
async def test_a_value_the_column_cannot_hold_is_refused_before_the_scan(
    borneo: Borneo, statement: str
) -> None:
    await seed(borneo)
    assert (await ask(borneo, statement)).status_code == 400


async def test_two_columns_compared_with_each_other_are_refused_not_crashed(borneo: Borneo) -> None:
    await seed(borneo)
    response = await ask(borneo, "SELECT * FROM users WHERE id < name")
    assert response.status_code == 400


async def test_a_query_past_the_byte_limit_of_the_call_is_refused(borneo: Borneo) -> None:
    await seed(borneo)
    await put_user(borneo, 5, "x" * 600)
    await put_user(borneo, 6, "y" * 600)
    response = await ask(borneo, "SELECT * FROM users WHERE id > 4", maxReadInKBs=1)
    assert response.status_code == 413
    assert response.json()["code"] == "RequestSizeLimitExceeded"
    assert "more bytes" in response.json()["message"]


async def test_a_query_that_reads_more_rows_than_the_limit_is_refused(
    borneo: Borneo, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed(borneo)
    monkeypatch.setenv("ORACLE_NOSQL_QUERY_ROWS", "2")
    response = await ask(borneo, "SELECT * FROM users WHERE id = 9")
    assert response.status_code == 413
    assert "reads more rows" in response.json()["message"]


async def test_a_limit_in_the_statement_stops_the_scan_and_gives_no_next_page(
    borneo: Borneo,
) -> None:
    await seed(borneo)
    response = await ask(borneo, "SELECT * FROM users LIMIT 1")
    assert [item["id"] for item in response.json()["items"]] == [1]
    assert "opc-next-page" not in response.headers


async def test_a_page_gives_a_token_and_the_next_page_follows_it(borneo: Borneo) -> None:
    await seed(borneo)
    first = await send(borneo, KEY, borneo.private, "POST", QUERY + "?limit=2", {
        "statement": "SELECT * FROM users", "compartmentId": COMPARTMENT})  # fmt: skip
    assert [item["id"] for item in first.json()["items"]] == [1, 2]
    token = first.headers["opc-next-page"]
    second = await send(borneo, KEY, borneo.private, "POST",
        f"{QUERY}?limit=2&page={quote(token, safe='')}",
        {"statement": "SELECT * FROM users", "compartmentId": COMPARTMENT})  # fmt: skip
    assert [item["id"] for item in second.json()["items"]] == [3, 4]


async def ask_page(api: Borneo, page: str, statement: str) -> httpx.Response:
    target = f"{QUERY}?limit=1&page={quote(page, safe='')}"
    return await send(api, KEY, api.private, "POST", target,
        {"statement": statement, "compartmentId": COMPARTMENT})  # fmt: skip


async def test_a_page_token_that_is_not_text_from_this_server_is_refused(borneo: Borneo) -> None:
    await seed(borneo)
    response = await ask_page(borneo, "garbage", "SELECT * FROM users")
    assert response.status_code == 400
    assert "page token is not valid" in response.json()["message"]


async def test_a_page_token_from_another_statement_is_refused(borneo: Borneo) -> None:
    await seed(borneo)
    first = await send(borneo, KEY, borneo.private, "POST", QUERY + "?limit=1",
        {"statement": "SELECT * FROM users", "compartmentId": COMPARTMENT})  # fmt: skip
    token = first.headers["opc-next-page"]
    response = await ask_page(borneo, token, "SELECT * FROM users WHERE id > 0")
    assert response.status_code == 400
    assert "page token is not valid" in response.json()["message"]


async def test_an_expired_row_is_in_neither_a_query_nor_a_read(
    cloud: FastAPI, borneo: Borneo
) -> None:
    await seed(borneo)
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(NosqlRow)
            .where(NosqlRow.pkey == "[2]")
            .values(expires_at=datetime(2000, 1, 1, tzinfo=UTC))
        )
    assert await ids(borneo, "SELECT * FROM users") == [1, 3, 4]
    read = await send(borneo, KEY, borneo.private, "GET", ROWS + "&key=id:2")
    assert read.json() == {"usage": {"readUnitsConsumed": 1, "writeUnitsConsumed": 0}}


async def test_a_statement_that_is_not_a_select_is_refused_as_a_query(borneo: Borneo) -> None:
    await seed(borneo)
    response = await ask(borneo, "DROP TABLE users")
    assert response.status_code == 400
    assert "must be a SELECT" in response.json()["message"]


async def test_the_summary_names_the_operation_and_its_table_or_index(borneo: Borneo) -> None:
    cases = {
        "CREATE TABLE IF NOT EXISTS t2 (id INTEGER, PRIMARY KEY (id))": {
            "operation": "CREATE_TABLE", "tableName": "t2",
            "isIfNotExists": True, "isIfExists": False,
        },  # fmt: skip
        "DROP TABLE IF EXISTS t2": {
            "operation": "DROP_TABLE", "tableName": "t2",
            "isIfNotExists": False, "isIfExists": True,
        },  # fmt: skip
        "CREATE INDEX ix ON users (name)": {
            "operation": "CREATE_INDEX", "indexName": "ix", "tableName": "users",
        },  # fmt: skip
        "DROP INDEX ix ON users": {
            "operation": "DROP_INDEX", "indexName": "ix", "tableName": "users",
        },  # fmt: skip
        "SELECT * FROM users": {"operation": "SELECT", "tableName": "users"},
    }  # fmt: skip
    for statement, expected in cases.items():
        response = await send(
            borneo, KEY, borneo.private, "GET",
            "/20190828/query/summarize?statement=" + quote(statement, safe=""),
        )  # fmt: skip
        assert response.json() == expected, statement


async def test_a_summary_of_a_broken_statement_gives_its_sentence_and_no_operation(
    borneo: Borneo,
) -> None:
    response = await send(
        borneo, KEY, borneo.private, "GET",
        "/20190828/query/summarize?statement=" + quote("SELECT FROM", safe=""),
    )  # fmt: skip
    assert response.status_code == 200
    assert response.json()["operation"] is None
    assert response.json()["syntaxError"]


async def test_the_plan_of_a_select_names_its_table_and_its_scan(borneo: Borneo) -> None:
    response = await send(
        borneo, KEY, borneo.private, "GET",
        "/20190828/query/prepare?statement=" + quote("SELECT * FROM users WHERE id > 1", safe=""),
    )  # fmt: skip
    assert response.json() == {
        "statement": "SELECT * FROM users WHERE id > 1",
        "queryPlan": {"table": "users", "scan": "primary key order"},
    }
