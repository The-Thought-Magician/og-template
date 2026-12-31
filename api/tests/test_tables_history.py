"""The history of a row: what each change wrote, who may read it, and what it shows once a choice,
a person or a column is gone."""

from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, event
from test_tables_books import (
    column_named,
    column_named_or_new,
    first_table,
    make_book,
    ok,
    settings,  # noqa: F401 - the fixture turns tables on
    shown,
)
from test_teams import Join, add, make_team, user_id

from app.models import TeamMember


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str, dict[str, str]]:
    """Ada's book with its first table. Returns her client, the team, the book, the table and the
    ids of Name, Notes and Status."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    ids = {title: await column_named(app, table, title) for title in ("Name", "Notes", "Status")}
    return ada, team, book, table, ids


async def add_row(client: AsyncClient, table: str, cells: dict[str, Any]) -> str:
    response = await ok(client.post(f"/api/tables/{table}/rows", json={"rows": [{"cells": cells}]}))
    return str(response.json()[0]["id"])


async def change(client: AsyncClient, table: str, row: str, cells: dict[str, Any]) -> None:
    body = {"rows": [{"id": row, "cells": cells}]}
    await ok(client.post(f"/api/tables/{table}/rows/change", json=body))


async def history(client: AsyncClient, row: str) -> list[dict[str, Any]]:
    return list((await ok(client.get(f"/api/rows/{row}/history"))).json())


async def choices_of(client: AsyncClient, book: str, title: str) -> list[dict[str, Any]]:
    columns = (await shown(client, book))["tables"][0]["columns"]
    return list(next(c for c in columns if c["title"] == title)["options"]["choices"])


async def test_a_change_keeps_only_the_cells_that_differ(join: Join, app: FastAPI) -> None:
    ada, _, _, table, ids = await setup(join, app)
    row = await add_row(ada, table, {ids["Name"]: "Eggs", ids["Notes"]: "free range"})
    await change(ada, table, row, {ids["Name"]: "Milk", ids["Notes"]: "free range"})
    [entry] = await history(ada, row)
    assert entry["who"] == "Team member"
    assert entry["cells"] == [
        {"column_id": ids["Name"], "title": "Name", "kind": "text", "old": "Eggs", "new": "Milk"}
    ]


async def test_nothing_is_written_when_no_cell_differs(join: Join, app: FastAPI) -> None:
    ada, _, _, table, ids = await setup(join, app)
    row = await add_row(ada, table, {ids["Name"]: "Eggs"})
    await change(ada, table, row, {ids["Name"]: "Eggs"})
    await change(ada, table, row, {})
    assert await history(ada, row) == []


async def test_a_text_is_kept_up_to_its_first_thousand_characters(join: Join, app: FastAPI) -> None:
    ada, _, _, table, ids = await setup(join, app)
    row = await add_row(ada, table, {ids["Notes"]: "short"})
    await change(ada, table, row, {ids["Notes"]: "x" * 1500})
    [entry] = await history(ada, row)
    assert entry["cells"][0]["new"] == "x" * 1000


async def test_the_last_fifty_changes_are_kept_newest_first(join: Join, app: FastAPI) -> None:
    ada, _, _, table, ids = await setup(join, app)
    row = await add_row(ada, table, {ids["Name"]: "0"})
    for number in range(1, 56):
        await change(ada, table, row, {ids["Name"]: str(number)})
    entries = await history(ada, row)
    assert len(entries) == 50
    assert entries[0]["cells"][0]["new"] == "55"
    assert entries[-1]["cells"][0]["new"] == "6"


async def test_a_choice_shows_its_present_name_and_a_removed_one_says_so(
    join: Join, app: FastAPI
) -> None:
    ada, _, book, table, ids = await setup(join, app)
    choices = await choices_of(ada, book, "Status")
    doing = next(c for c in choices if c["name"] == "Doing")
    row = await add_row(ada, table, {ids["Name"]: "Eggs", ids["Status"]: doing["id"]})
    await change(ada, table, row, {ids["Status"]: None})
    renamed = [dict(c, name="Working") if c["id"] == doing["id"] else c for c in choices]
    await ok(ada.post(f"/api/columns/{ids['Status']}", json={"options": {"choices": renamed}}))
    assert (await history(ada, row))[0]["cells"][0]["old"] == "Working"
    kept = [c for c in renamed if c["id"] != doing["id"]]
    await ok(ada.post(f"/api/columns/{ids['Status']}", json={"options": {"choices": kept}}))
    [entry] = await history(ada, row)
    assert entry["cells"][0]["old"] == "Removed choice"
    assert entry["cells"][0]["new"] is None


async def test_people_and_choices_show_names_and_a_person_who_left_is_a_former_member(
    join: Join, app: FastAPI
) -> None:
    ada, team, book, table, ids = await setup(join, app)
    await join("bo")
    await add(app, team, "bo", "member")
    bo = await user_id(app, "bo")
    owner = await column_named_or_new(ada, table, "Owner", "person", {})
    tags = await column_named_or_new(
        ada, table, "Tags", "choices", {"choices": [{"name": "Hot", "colour": "red"}]}
    )
    hot = (await choices_of(ada, book, "Tags"))[0]["id"]
    row = await add_row(ada, table, {ids["Name"]: "Eggs"})
    await change(ada, table, row, {owner: str(bo), tags: [hot]})
    [entry] = await history(ada, row)
    assert {cell["title"]: cell["new"] for cell in entry["cells"]} == {
        "Owner": "Team member",
        "Tags": ["Hot"],
    }
    async with app.state.sessions.begin() as session:
        await session.execute(delete(TeamMember).where(TeamMember.user_id == bo))
    [entry] = await history(ada, row)
    assert {cell["title"]: cell["new"] for cell in entry["cells"]}["Owner"] == "Former member"


async def test_a_column_that_is_gone_is_left_out_of_the_history(join: Join, app: FastAPI) -> None:
    ada, _, _, table, ids = await setup(join, app)
    row = await add_row(ada, table, {ids["Name"]: "Eggs"})
    await change(ada, table, row, {ids["Name"]: "Milk", ids["Notes"]: "cold"})
    await ok(ada.delete(f"/api/columns/{ids['Notes']}"))
    [entry] = await history(ada, row)
    assert [cell["title"] for cell in entry["cells"]] == ["Name"]


async def test_a_link_is_kept_as_the_names_of_its_rows_at_that_time(
    join: Join, app: FastAPI
) -> None:
    ada, team, book, table, ids = await setup(join, app)
    await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Projects"}))
    other = (await shown(ada, book))["tables"][1]["id"]
    target = await add_row(ada, other, {await column_named(app, other, "Name"): "Garden"})
    projects = await column_named_or_new(ada, table, "Projects", "link", {"table": other})
    row = await add_row(ada, table, {ids["Name"]: "Eggs"})
    await change(ada, table, row, {projects: [target]})
    await change(ada, table, row, {projects: []})
    newest, first = await history(ada, row)
    assert first["cells"][0]["old"] == {"names": [], "count": 0}
    assert first["cells"][0]["new"] == {"names": ["Garden"], "count": 1}
    assert newest["cells"][0]["old"] == {"names": ["Garden"], "count": 1}
    assert newest["cells"][0]["new"] == {"names": [], "count": 0}


async def test_a_change_of_many_rows_takes_the_same_queries_as_one(
    join: Join, app: FastAPI
) -> None:
    ada, _, _, table, ids = await setup(join, app)
    made = await ok(
        ada.post(
            f"/api/tables/{table}/rows",
            json={"rows": [{"cells": {ids["Name"]: "n"}} for _ in range(500)]},
        )
    )
    rows = [row["id"] for row in made.json()]
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    async def count(batch: list[str]) -> int:
        body = {"rows": [{"id": row, "cells": {ids["Name"]: "m"}} for row in batch]}
        statements.clear()
        await ok(ada.post(f"/api/tables/{table}/rows/change", json=body))
        return len(statements)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        one = await count(rows[:1])
        many = await count(rows[1:])
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert one == many


@pytest.mark.parametrize(
    ("who", "status"),
    [("owner", 200), ("member", 200), ("viewer", 200), ("outsider", 404)],
)
async def test_the_history_is_for_everyone_in_the_team(
    join: Join, app: FastAPI, who: str, status: int
) -> None:
    ada, team, _, table, ids = await setup(join, app)
    client = ada
    if who != "owner":
        client = await join(who)
        if who != "outsider":
            await add(app, team, who, who)
    row = await add_row(ada, table, {ids["Name"]: "Eggs"})
    assert (await client.get(f"/api/rows/{row}/history")).status_code == status


async def test_an_unknown_row_has_no_history(join: Join, app: FastAPI) -> None:
    ada, _, _, _, _ = await setup(join, app)
    assert (await ada.get(f"/api/rows/{uuid4()}/history")).status_code == 404


async def test_a_worked_out_column_is_not_part_of_a_change(join: Join, app: FastAPI) -> None:
    ada, _, _, table, ids = await setup(join, app)
    await column_named_or_new(ada, table, "Made", "created_at", {})
    row = await add_row(ada, table, {ids["Name"]: "Eggs"})
    await change(ada, table, row, {ids["Name"]: "Milk"})
    [entry] = await history(ada, row)
    assert [cell["title"] for cell in entry["cells"]] == ["Name"]


async def test_the_other_side_of_a_link_writes_no_history(join: Join, app: FastAPI) -> None:
    ada, _, book, table, ids = await setup(join, app)
    await ok(ada.post(f"/api/books/{book}/tables", json={"title": "Projects"}))
    other = (await shown(ada, book))["tables"][1]["id"]
    target = await add_row(ada, other, {await column_named(app, other, "Name"): "Garden"})
    projects = await column_named_or_new(ada, table, "Projects", "link", {"table": other})
    row = await add_row(ada, table, {ids["Name"]: "Eggs"})
    await change(ada, table, row, {projects: [target]})
    assert len(await history(ada, row)) == 1
    assert await history(ada, target) == []


async def test_a_text_that_becomes_a_person_still_shows_as_text(join: Join, app: FastAPI) -> None:
    ada, _, _, table, ids = await setup(join, app)
    row = await add_row(ada, table, {ids["Name"]: "Eggs", ids["Notes"]: "hello"})
    await change(ada, table, row, {ids["Notes"]: "bye"})
    await ok(ada.post(f"/api/columns/{ids['Notes']}", json={"kind": "person", "options": {}}))
    [entry] = await history(ada, row)
    assert entry["cells"] == [
        {
            "column_id": ids["Notes"],
            "title": "Notes",
            "kind": "long_text",
            "old": "hello",
            "new": "bye",
        }
    ]


async def test_a_choice_that_becomes_text_never_shows_an_id(join: Join, app: FastAPI) -> None:
    ada, _, book, table, ids = await setup(join, app)
    doing = next(c for c in await choices_of(ada, book, "Status") if c["name"] == "Doing")
    row = await add_row(ada, table, {ids["Name"]: "Eggs", ids["Status"]: doing["id"]})
    await change(ada, table, row, {ids["Status"]: None})
    await ok(ada.post(f"/api/columns/{ids['Status']}", json={"kind": "text", "options": {}}))
    [entry] = await history(ada, row)
    assert entry["cells"][0]["kind"] == "choice"
    assert entry["cells"][0]["old"] == "Removed choice"


async def test_a_person_that_becomes_text_shows_a_name_not_an_id(join: Join, app: FastAPI) -> None:
    ada, team, _, table, ids = await setup(join, app)
    await join("bo")
    await add(app, team, "bo", "member")
    bo = await user_id(app, "bo")
    owner = await column_named_or_new(ada, table, "Owner", "person", {})
    row = await add_row(ada, table, {ids["Name"]: "Eggs", owner: str(bo)})
    await change(ada, table, row, {owner: None})
    await ok(ada.post(f"/api/columns/{owner}", json={"kind": "text", "options": {}}))
    [entry] = await history(ada, row)
    assert entry["cells"][0]["kind"] == "person"
    assert entry["cells"][0]["old"] == "Team member"


async def test_a_number_that_becomes_choices_keeps_its_number(join: Join, app: FastAPI) -> None:
    ada, _, _, table, ids = await setup(join, app)
    score = await column_named_or_new(ada, table, "Score", "number", {})
    row = await add_row(ada, table, {ids["Name"]: "Eggs", score: 5})
    await change(ada, table, row, {score: 6})
    options = {"choices": [{"name": "Hot", "colour": "red"}]}
    await ok(ada.post(f"/api/columns/{score}", json={"kind": "choices", "options": options}))
    [entry] = await history(ada, row)
    assert entry["cells"] == [
        {"column_id": score, "title": "Score", "kind": "number", "old": "5", "new": "6"}
    ]
