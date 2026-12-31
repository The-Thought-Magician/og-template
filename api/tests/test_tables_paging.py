"""Sorting and paging a table: the order of the rows, paging by value, and the cost of a page."""

import time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from test_tables_books import column_named, ok
from test_tables_filters import made_table
from test_tables_rows import add_rows, new_column, new_table
from test_teams import Join, add, user_id

from app.config import Settings
from app.tables import query
from app.tables.kinds import BAD_ZONE


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def query_rows(client: AsyncClient, table: str, **body: object) -> dict[str, Any]:
    return (await ok(client.post(f"/api/tables/{table}/query", json=body))).json()


def ordering(value: str | None, sign: int, place: int, id: str) -> tuple[bool, float, int, str]:
    """Empty values last, then by value in the direction, then by place and id."""
    return (value is None, float(value or 0) * sign, place, id)


async def names_in(client: AsyncClient, table: str, name: str, **body: object) -> list[str]:
    return [row["cells"][name] for row in (await query_rows(client, table, **body))["rows"]]


async def test_numbers_sort_as_numbers_with_empty_cells_last_both_ways(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number", {"decimals": 1}))["id"]
    for label, value in (("big", "12.5"), ("small", "3"), ("empty", None), ("middle", "10")):
        cells = {name: label, **({amount: value} if value else {})}
        await add_rows(ada, table, [{"cells": cells}])
    up = {"column": amount, "dir": "asc"}
    down = {"column": amount, "dir": "desc"}
    assert await names_in(ada, table, name, sort=[up]) == ["small", "middle", "big", "empty"]
    assert await names_in(ada, table, name, sort=[down]) == ["big", "middle", "small", "empty"]


async def test_a_choice_sorts_by_the_order_of_its_choices(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    colours = [{"name": n, "colour": "red"} for n in ("Red", "Blue", "Green")]
    pick = await new_column(ada, table, "Pick", "choice", {"choices": colours})
    red, blue, green = (choice["id"] for choice in pick["options"]["choices"])
    for label, value in (("g", green), ("r", red), ("e", None), ("b", blue)):
        cells = {name: label, **({pick["id"]: value} if value else {})}
        await add_rows(ada, table, [{"cells": cells}])
    up = {"column": pick["id"], "dir": "asc"}
    assert await names_in(ada, table, name, sort=[up]) == ["r", "b", "g", "e"]
    down = {"column": pick["id"], "dir": "desc"}
    assert await names_in(ada, table, name, sort=[down]) == ["g", "b", "r", "e"]


async def test_text_and_dates_sort_as_their_values_do(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    day = (await new_column(ada, table, "Day", "date"))["id"]
    for label, value in (("b", "2026-02-01"), ("c", None), ("a", "2025-12-31")):
        cells = {name: label, **({day: value} if value else {})}
        await add_rows(ada, table, [{"cells": cells}])
    assert await names_in(ada, table, name, sort=[{"column": name, "dir": "asc"}]) == [
        "a",
        "b",
        "c",
    ]
    assert await names_in(ada, table, name, sort=[{"column": day, "dir": "desc"}]) == [
        "b",
        "a",
        "c",
    ]


async def test_a_column_with_many_values_cannot_be_sorted(app: FastAPI, join: Join) -> None:
    ada, _, book, table, _ = await made_table(app, join)
    tags = (await new_column(ada, table, "Tags", "choices", {"choices": []}))["id"]
    other = await new_table(ada, book, "Other")
    links = (await new_column(ada, table, "Links", "link", {"table": other}))["id"]
    for column in (tags, links):
        response = await ada.post(f"/api/tables/{table}/query", json={"sort": [{"column": column}]})
        assert response.status_code == 422, column
    refused = await ada.post(f"/api/tables/{table}/query", json={"sort": [{"column": tags}]})
    assert refused.json() == {"detail": "You cannot sort by Tags."}


async def test_paging_gives_every_row_once_in_both_directions(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    cells = [
        {name: f"n{number}", **({amount: str(number % 7)} if number % 4 else {})}
        for number in range(450)
    ]
    made = (await add_rows(ada, table, [{"cells": item} for item in cells])).json()
    values = {row["id"]: row["cells"].get(amount) for row in made}
    ids = [row["id"] for row in made]
    for direction in ("asc", "desc"):
        sort = {"column": amount, "dir": direction}
        seen: list[str] = []
        after = None
        while True:
            page = await query_rows(ada, table, sort=[sort], limit=200, after=after)
            seen += [row["id"] for row in page["rows"]]
            after = page["next"]
            if after is None:
                break
        sign = 1 if direction == "asc" else -1
        expected = sorted(
            ids, key=lambda id, sign=sign: ordering(values[id], sign, ids.index(id), id)
        )
        assert seen == expected
        assert len(set(seen)) == 450
    up = {"column": amount, "dir": "asc"}
    assert await names_in(ada, table, name, sort=[up], limit=2) == ["n7", "n14"]


async def test_a_sort_by_a_column_of_another_table_is_refused(app: FastAPI, join: Join) -> None:
    ada, _, _, table, _ = await made_table(app, join)
    response = await ada.post(
        f"/api/tables/{table}/query", json={"sort": [{"column": str(UUID(int=5))}]}
    )
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "Pick a column of this table to sort by."},
    )


async def test_a_cursor_that_does_not_fit_the_sort_is_refused(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await add_rows(ada, table, [{"cells": {name: "a", amount: "1"}}, {"cells": {name: "b"}}])
    bad = {"sort": ["not a number"], "position": 1, "id": str(UUID(int=9))}
    response = await ada.post(
        f"/api/tables/{table}/query", json={"sort": [{"column": amount}], "after": bad}
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "That page link is not valid."}


async def test_a_page_takes_the_same_number_of_queries_for_one_row_and_for_200(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    other = await new_table(ada, book, "Other")
    other_name = await column_named(app, other, "Name")
    target = (await add_rows(ada, other, [{"cells": {other_name: "t"}}])).json()[0]["id"]
    link = (await new_column(ada, table, "Links", "link", {"table": other}))["id"]
    await add_rows(ada, table, [{"cells": {name: "one", amount: "1", link: [target]}}])
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    async def count() -> int:
        statements.clear()
        await query_rows(ada, table, sort=[{"column": amount}])
        return len(statements)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        one = await count()
        more = [{"cells": {name: f"more{n}", amount: str(n), link: [target]}} for n in range(199)]
        await add_rows(ada, table, more)
        many = await count()
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert one == many


async def fill(app: FastAPI, table: str, amount: str, name: str, rows: int) -> None:
    """Puts rows straight into the table, which is much quicker than one request for each."""
    statement = text(
        """
        INSERT INTO table_rows (id, table_id, cells, position, created_at, updated_at)
        SELECT gen_random_uuid(), CAST(:table AS uuid),
               jsonb_build_object(CAST(:amount AS text), (g % 1000)::text,
                                  CAST(:name AS text), 'row ' || g),
               g, now(), now()
        FROM generate_series(1, :rows) AS g
        """
    )
    async with app.state.sessions.begin() as session:
        await session.execute(
            statement, {"table": table, "amount": amount, "name": name, "rows": rows}
        )


async def test_a_page_of_200_from_50000_rows_with_a_filter_and_a_sort_is_quick(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await fill(app, table, amount, name, 50_000)
    body = {
        "filter": {"column": name, "op": "contains", "value": "row 1"},
        "sort": [{"column": amount, "dir": "desc"}],
        "limit": 200,
    }
    started = time.perf_counter()
    page = await query_rows(ada, table, **body)
    elapsed = time.perf_counter() - started
    assert len(page["rows"]) == 200
    assert page["total"] > 200
    assert page["next"] is not None
    assert elapsed < 5.0, f"{elapsed:.2f} seconds"


async def test_a_query_that_takes_too_long_is_refused(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await fill(app, table, amount, name, 50_000)
    monkeypatch.setattr(query, "STATEMENT_TIMEOUT", "1ms")
    response = await ada.post(
        f"/api/tables/{table}/query",
        json={"filter": {"column": name, "op": "contains", "value": "row"}},
    )
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "That query took too long. Narrow the filter or the sort."},
    )


@pytest.mark.parametrize(("who", "status"), [("owner", 200), ("viewer", 200), ("outsider", 404)])
async def test_every_role_may_read_pages(app: FastAPI, join: Join, who: str, status: int) -> None:
    ada, _, book, table, _ = await made_table(app, join)
    client = {"owner": ada, "viewer": await join("viewer"), "outsider": await join("outsider")}[who]
    if who == "viewer":
        await add(app, await team_of(ada, book), "viewer", "viewer")
    response = await client.post(f"/api/tables/{table}/query", json={})
    assert response.status_code == status, response.text


async def team_of(client: AsyncClient, book: str) -> str:
    return str((await ok(client.get(f"/api/books/{book}"))).json()["team_id"])


async def test_paging_without_a_sort_follows_the_order_of_the_rows(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    made = (await add_rows(ada, table, [{"cells": {name: f"n{n}"}} for n in range(450)])).json()
    seen: list[str] = []
    after = None
    while True:
        page = await query_rows(ada, table, limit=200, after=after)
        seen += [row["id"] for row in page["rows"]]
        after = page["next"]
        if after is None:
            break
    assert seen == [row["id"] for row in made]


async def rest_of_pages(
    client: AsyncClient, table: str, page: dict[str, Any], **body: object
) -> list[str]:
    """The ids of the rows after a page, read page by page until the last one."""
    seen: list[str] = []
    after = page["next"]
    while after is not None:
        page = await query_rows(client, table, after=after, **body)
        seen += [row["id"] for row in page["rows"]]
        after = page["next"]
    return seen


async def whole_order(client: AsyncClient, table: str, **body: object) -> list[str]:
    """Every id in the order of the query, read from the first page to the last."""
    first = await query_rows(client, table, **body)
    return [row["id"] for row in first["rows"]] + await rest_of_pages(client, table, first, **body)


async def numbered_rows(app: FastAPI, join: Join, count: int) -> tuple[AsyncClient, str, list[str]]:
    """Ada's table with rows n0, n1, ... in order, and their ids."""
    ada, _, _, table, name = await made_table(app, join)
    cells = [{name: f"n{number}"} for number in range(count)]
    made = (await add_rows(ada, table, [{"cells": item} for item in cells])).json()
    return ada, table, [row["id"] for row in made]


async def test_a_page_goes_on_from_its_row_when_rows_come_in_front(
    app: FastAPI, join: Join
) -> None:
    ada, table, ids = await numbered_rows(app, join, 450)
    first = await query_rows(ada, table, limit=200)
    await add_rows(ada, table, [{"cells": {}}], before=ids[0])
    assert await rest_of_pages(ada, table, first, limit=200) == ids[200:]


async def test_a_page_goes_on_from_its_row_when_another_row_moves(app: FastAPI, join: Join) -> None:
    ada, table, ids = await numbered_rows(app, join, 450)
    first = await query_rows(ada, table, limit=200)
    moved = await ada.post(f"/api/rows/{ids[5]}/move", json={"before": ids[0]})
    assert moved.status_code == 204
    assert await rest_of_pages(ada, table, first, limit=200) == ids[200:]


async def test_a_page_goes_on_by_the_place_in_its_link_when_its_row_is_gone(
    app: FastAPI, join: Join
) -> None:
    ada, table, ids = await numbered_rows(app, join, 450)
    first = await query_rows(ada, table, limit=200)
    await ok(ada.post(f"/api/tables/{table}/rows/delete", json={"ids": [ids[199]]}))
    assert await rest_of_pages(ada, table, first, limit=200) == ids[200:]


async def test_paging_with_three_sorts_matches_the_order_of_the_rows(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    day = (await new_column(ada, table, "Day", "date"))["id"]
    cells = []
    for number in range(60):
        item: dict[str, str] = {}
        if number % 5:
            item[name] = "a" if number % 2 else "b"
        if number % 4:
            item[amount] = str(number % 4)
        if number % 6:
            item[day] = f"2026-01-0{1 + number % 3}"
        cells.append({"cells": item})
    made = (await add_rows(ada, table, cells)).json()
    values = {row["id"]: row["cells"] for row in made}
    specs = [
        [
            {"column": amount, "dir": "asc"},
            {"column": day, "dir": "desc"},
            {"column": name, "dir": "asc"},
        ],
        [{"column": day, "dir": "desc"}, {"column": amount, "dir": "desc"}],
        [{"column": name, "dir": "desc"}],
    ]
    for sort in specs:
        expected = [row["id"] for row in made]
        for spec in reversed(sort):
            column = spec["column"]
            present = [i for i in expected if values[i].get(column) is not None]
            empty = [i for i in expected if values[i].get(column) is None]
            present.sort(
                key=lambda i, column=column: values[i][column], reverse=spec["dir"] == "desc"
            )
            expected = present + empty
        assert await whole_order(ada, table, sort=sort) == expected
        for limit in (1, 7, 16):
            assert await whole_order(ada, table, sort=sort, limit=limit) == expected


async def test_more_than_three_sorts_or_one_column_twice_is_refused(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    one, other = {"column": amount}, {"column": name}
    twice = await ada.post(f"/api/tables/{table}/query", json={"sort": [one, other, one]})
    assert (twice.status_code, twice.json()) == (422, {"detail": "Sort by each column once."})
    many = await ada.post(f"/api/tables/{table}/query", json={"sort": [one, other, one, other]})
    assert many.status_code == 422


@pytest.mark.parametrize(
    ("kind", "options", "bad"),
    [
        ("number", {}, "1e30"),
        ("number", {}, "NaN"),
        ("number", {}, "1E+999999999"),
        ("date", {"time": True}, "2026-01-01T10:00:00"),
        ("date", {"time": False}, "2026-13-01"),
        ("checkbox", {}, "maybe"),
        ("rating", {}, "99999999999"),
        ("person", {}, "not-a-uuid"),
        ("text", {}, "a\u0000b"),
    ],
)
async def test_a_page_link_with_a_value_that_does_not_read_is_refused(
    app: FastAPI, join: Join, kind: str, options: dict[str, Any], bad: str
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    column = (await new_column(ada, table, "Value", kind, options))["id"]
    row = (await add_rows(ada, table, [{"cells": {name: "x"}}])).json()[0]["id"]
    body = {"sort": [{"column": column}], "after": {"sort": [bad], "position": 0, "id": row}}
    response = await ada.post(f"/api/tables/{table}/query", json=body)
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "That page link is not valid."},
    )


async def test_a_page_link_with_a_place_out_of_range_or_another_sort_is_refused(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    row = (await add_rows(ada, table, [{"cells": {name: "x", amount: "1"}}])).json()[0]["id"]
    sort = [{"column": amount}]
    places = [
        {"sort": ["1"], "position": 2**31, "id": row},
        {"sort": ["1"], "position": -(2**31) - 1, "id": row},
    ]
    for after in [*places, {"sort": [], "position": 0, "id": row}]:
        response = await ada.post(f"/api/tables/{table}/query", json={"sort": sort, "after": after})
        assert (response.status_code, response.json()) == (
            422,
            {"detail": "That page link is not valid."},
        )


def unknown_zone() -> ZoneInfo:
    with open("/usr/share/zoneinfo/UTC", "rb") as file:
        return ZoneInfo.from_file(file, key="Mars/Olympus")


async def test_a_zone_that_python_knows_and_postgres_does_not_is_refused(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No zone here is known to Python and not to Postgres, so a real zone file gets a new name.
    monkeypatch.setattr(query, "zone_of", lambda name: unknown_zone())
    ada, _, _, table, name = await made_table(app, join)
    made = (await new_column(ada, table, "Made", "created_at"))["id"]
    await add_rows(ada, table, [{"cells": {name: "x"}}])
    body = {"filter": {"column": made, "op": "within", "value": "today"}, "zone": "Mars/Olympus"}
    response = await ada.post(f"/api/tables/{table}/query", json=body)
    assert (response.status_code, response.json()) == (422, {"detail": BAD_ZONE})


async def test_a_zone_that_python_knows_and_postgres_does_not_is_fine_without_a_date_filter(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(query, "zone_of", lambda name: unknown_zone())
    ada, _, _, table, name = await made_table(app, join)
    await add_rows(ada, table, [{"cells": {name: "x"}}])
    response = await ada.post(f"/api/tables/{table}/query", json={"zone": "Mars/Olympus"})
    assert (response.status_code, len(response.json()["rows"])) == (200, 1)


async def test_an_error_of_the_database_that_is_not_a_timeout_is_not_called_slow(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    statement = text(
        """
        INSERT INTO table_rows (id, table_id, cells, position, created_at, updated_at)
        VALUES (gen_random_uuid(), CAST(:table AS uuid), CAST(:cells AS jsonb), 0, now(), now())
        """
    )
    cells = f'{{"{amount}": "not a number"}}'
    async with app.state.sessions.begin() as session:
        await session.execute(statement, {"table": table, "cells": cells})
    with pytest.raises(DBAPIError) as failed:
        await ada.post(f"/api/tables/{table}/query", json={"sort": [{"column": amount}]})
    assert failed.value.orig is not None
    assert getattr(failed.value.orig, "sqlstate", None) != "57014"
    assert name


@pytest.mark.parametrize(
    ("kind", "options", "values"),
    [
        ("text", {}, ["b", "a", None]),
        ("number", {}, ["10", "2", None]),
        ("date", {}, ["2026-01-02", "2026-01-01", None]),
        ("date", {"time": True}, ["2026-01-01T10:00:00+05:30", "2026-01-01T04:00:00+00:00", None]),
        ("checkbox", {}, [True, None]),
        ("rating", {}, ["1", "5", "3", None]),
        ("url", {}, ["https://b.example", "https://a.example", None]),
    ],
)
async def test_paging_by_each_kind_matches_the_whole_order(
    app: FastAPI, join: Join, kind: str, options: dict[str, Any], values: list[object]
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    column = (await new_column(ada, table, "Value", kind, options))["id"]
    cells = []
    for number in range(30):
        item: dict[str, object] = {name: f"n{number}"}
        if (value := values[number % len(values)]) is not None:
            item[column] = value
        cells.append({"cells": item})
    await add_rows(ada, table, cells)
    for direction in ("asc", "desc"):
        sort = [{"column": column, "dir": direction}]
        whole = await whole_order(ada, table, sort=sort)
        assert len(whole) == 30
        for limit in (4, 9):
            assert await whole_order(ada, table, sort=sort, limit=limit) == whole


async def test_paging_by_a_choice_and_by_a_person_matches_the_whole_order(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    colours = [{"name": n, "colour": "red"} for n in ("Red", "Blue", "Green")]
    pick = await new_column(ada, table, "Pick", "choice", {"choices": colours})
    owner = (await new_column(ada, table, "Owner", "person"))["id"]
    choices = [choice["id"] for choice in pick["options"]["choices"]]
    people = [str(await user_id(app, "ada")), str(await user_id(app, "bob"))]
    cells = []
    for number in range(30):
        item: dict[str, object] = {name: f"n{number}"}
        if number % 4 != 3:
            item[pick["id"]] = choices[number % 3]
        if number % 5 != 4:
            item[owner] = people[number % 2]
        cells.append({"cells": item})
    await add_rows(ada, table, cells)
    for column in (pick["id"], owner):
        for direction in ("asc", "desc"):
            sort = [{"column": column, "dir": direction}]
            whole = await whole_order(ada, table, sort=sort)
            assert len(whole) == 30
            assert await whole_order(ada, table, sort=sort, limit=4) == whole
