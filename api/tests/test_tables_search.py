"""Search in a book: which rows it finds, in what order, how much it shows, and who may search."""

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pytest import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from test_tables_books import (
    column_named,
    column_named_or_new,
    first_table,
    make_book,
    ok,
    settings,  # noqa: F401 - the fixture turns tables on
)
from test_teams import Join, add, make_team

from app.models import BookTable
from app.tables import search
from app.tables.query import SLOW


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str]:
    """Ada's book. Returns her client, the team and the book."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    return ada, team, book


async def rows_of(client: AsyncClient, table: str, column: str, values: list[str]) -> None:
    rows = [{"cells": {column: value}} for value in values]
    await ok(client.post(f"/api/tables/{table}/rows", json={"rows": rows}))


async def find(client: AsyncClient, book: str, text: str) -> list[dict[str, Any]]:
    response = await ok(client.post(f"/api/books/{book}/search", json={"search": text}))
    return list(response.json())


async def test_rows_are_found_table_by_table_with_the_piece_that_holds_the_text(
    join: Join, app: FastAPI
) -> None:
    ada, _, book = await setup(join, app)
    first = await first_table(app, book)
    name = await column_named(app, first, "Name")
    notes = await column_named(app, first, "Notes")
    await ok(ada.post(f"/api/tables/{first}/rows", json={"rows": [{"cells": {name: "Eggs"}}]}))
    made = await ok(
        ada.post(
            f"/api/tables/{first}/rows",
            json={"rows": [{"cells": {name: "Milk", notes: "Buy Organic Milk today"}}]},
        )
    )
    row = made.json()[0]["id"]
    [hit] = await find(ada, book, "organic")
    assert hit == {
        "table_id": first,
        "row_id": row,
        "name": "Milk",
        "column_id": notes,
        "text": "Buy Organic Milk today",
    }
    assert await find(ada, book, "nothing like it") == []
    assert await find(ada, book, "   ") == []


async def test_a_choice_name_and_a_number_are_searched_as_written(join: Join, app: FastAPI) -> None:
    ada, _, book = await setup(join, app)
    first = await first_table(app, book)
    name = await column_named(app, first, "Name")
    amount = await column_named_or_new(ada, first, "Amount", "number", {})
    status = await column_named(app, first, "Status")
    columns = (await ok(ada.get(f"/api/books/{book}"))).json()["tables"][0]["columns"]
    choices = next(c for c in columns if c["id"] == status)["options"]["choices"]
    doing = next(c for c in choices if c["name"] == "Doing")
    cells = {name: "Desk", amount: 1250, status: doing["id"]}
    await ok(ada.post(f"/api/tables/{first}/rows", json={"rows": [{"cells": cells}]}))
    assert [hit["column_id"] for hit in await find(ada, book, "doin")] == [status]
    assert [hit["column_id"] for hit in await find(ada, book, "125")] == [amount]


async def test_a_long_cell_shows_a_piece_of_at_most_two_hundred_characters(
    join: Join, app: FastAPI
) -> None:
    ada, _, book = await setup(join, app)
    first = await first_table(app, book)
    notes = await column_named(app, first, "Notes")
    long = "a" * 400 + "NEEDLE" + "b" * 400
    await ok(ada.post(f"/api/tables/{first}/rows", json={"rows": [{"cells": {notes: long}}]}))
    [hit] = await find(ada, book, "needle")
    assert len(hit["text"]) <= 200
    assert "NEEDLE" in hit["text"]


async def test_at_most_twenty_rows_a_table_and_a_hundred_in_all(join: Join, app: FastAPI) -> None:
    ada, _, book = await setup(join, app)
    for number in range(5):
        await ok(ada.post(f"/api/books/{book}/tables", json={"title": f"Table {number}"}))
    tables = [table["id"] for table in (await ok(ada.get(f"/api/books/{book}"))).json()["tables"]]
    for table in tables[:6]:
        name = await column_named(app, table, "Name")
        await rows_of(ada, table, name, [f"match {n}" for n in range(25)])
    hits = await find(ada, book, "match")
    assert len(hits) == 100
    per_table = [sum(hit["table_id"] == table for hit in hits) for table in tables]
    assert per_table == [20, 20, 20, 20, 20, 0]


async def test_a_row_the_sql_finds_is_a_hit_even_when_no_cell_shows_its_text(
    join: Join, app: FastAPI, monkeypatch: MonkeyPatch
) -> None:
    ada, _, book = await setup(join, app)
    first = await first_table(app, book)
    name = await column_named(app, first, "Name")
    await rows_of(ada, first, name, ["Eggs"])
    monkeypatch.setattr(search, "texts_of", lambda column, ctx, value: [])
    [hit] = await find(ada, book, "eggs")
    assert (hit["column_id"], hit["text"]) == (name, "")


async def test_a_search_that_takes_too_long_says_so_and_other_errors_are_not_hidden(
    join: Join, app: FastAPI, monkeypatch: MonkeyPatch
) -> None:
    ada, _, book = await setup(join, app)

    class Orig(Exception):
        def __init__(self, code: str) -> None:
            super().__init__(code)
            self.sqlstate = code

    async def slow(*args: object) -> list[search.Hit]:
        raise DBAPIError("SELECT 1", {}, Orig("57014"))

    monkeypatch.setattr(search, "search_tables", slow)
    response = await ada.post(f"/api/books/{book}/search", json={"search": "x"})
    assert response.status_code == 422
    assert response.json()["detail"] == SLOW

    async def broken(*args: object) -> list[search.Hit]:
        raise DBAPIError("SELECT 1", {}, Orig("22001"))

    monkeypatch.setattr(search, "search_tables", broken)
    with pytest.raises(DBAPIError):
        await ada.post(f"/api/books/{book}/search", json={"search": "x"})


@pytest.mark.parametrize(
    ("who", "status"),
    [("owner", 200), ("member", 200), ("viewer", 200), ("outsider", 404), ("unknown", 404)],
)
async def test_every_role_may_search_only_if_it_is_in_the_team(
    join: Join, app: FastAPI, who: str, status: int
) -> None:
    ada, team, book = await setup(join, app)
    client = ada
    if who in ("member", "viewer", "outsider"):
        client = await join(who)
        if who != "outsider":
            await add(app, team, who, who)
    target = "00000000-0000-0000-0000-000000000000" if who == "unknown" else book
    response = await client.post(f"/api/books/{target}/search", json={"search": "x"})
    assert response.status_code == status, response.text


async def test_a_column_that_is_not_searched_is_passed_over(join: Join, app: FastAPI) -> None:
    ada, _, book = await setup(join, app)
    first = await first_table(app, book)
    due = await column_named_or_new(ada, first, "Due", "date", {})
    extra = await column_named_or_new(ada, first, "Extra", "text", {})
    cells = {due: "2026-01-02", extra: "Found the needle here"}
    await ok(ada.post(f"/api/tables/{first}/rows", json={"rows": [{"cells": cells}]}))
    [hit] = await find(ada, book, "needle")
    assert hit["column_id"] == extra


async def two_tables_with_eggs(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str]:
    ada, _, book = await setup(join, app)
    first = await first_table(app, book)
    await rows_of(ada, first, await column_named(app, first, "Name"), ["Eggs"])
    await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Second"}))
    async with app.state.sessions() as session:
        second = await session.scalar(
            select(BookTable.id).where(BookTable.book_id == book, BookTable.position == 2)
        )
    assert second is not None
    second_name = await column_named(app, str(second), "Name")
    await rows_of(ada, str(second), second_name, ["Eggs too"])
    return ada, book, first, str(second)


async def test_the_whole_search_has_ten_seconds_and_a_table_after_that_is_not_read(
    join: Join, app: FastAPI, monkeypatch: MonkeyPatch
) -> None:
    ada, book, _, _ = await two_tables_with_eggs(join, app)
    ticks = iter([0.0, 0.0, 10.0])
    monkeypatch.setattr(search, "monotonic", lambda: next(ticks))
    response = await ada.post(f"/api/books/{book}/search", json={"search": "eggs"})
    assert response.status_code == 422
    assert response.json()["detail"] == SLOW


async def test_a_search_with_time_left_finds_the_rows_of_every_table(
    join: Join, app: FastAPI, monkeypatch: MonkeyPatch
) -> None:
    ada, book, _, _ = await two_tables_with_eggs(join, app)
    ticks = iter([0.0, 0.0, 9.5])
    monkeypatch.setattr(search, "monotonic", lambda: next(ticks))
    hits = await find(ada, book, "eggs")
    assert [hit["name"] for hit in hits] == ["Eggs", "Eggs too"]
