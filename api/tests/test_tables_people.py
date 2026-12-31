"""Someone who leaves a team is taken out of the person cells of its books, and only those."""

import asyncio
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from live_fake import Silent, use
from sqlalchemy import event, select
from test_tables_books import first_table, make_book, ok
from test_tables_rows import add_rows, new_column, row_order
from test_teams import Join, add, holding, make_team, user_id, waiting

from app.config import Settings
from app.models import TableRow


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def cells(app: FastAPI, row: str) -> dict[str, object]:
    async with app.state.sessions() as session:
        found = await session.scalar(select(TableRow.cells).where(TableRow.id == UUID(row)))
    assert found is not None
    return dict(found)


async def owners_of(app: FastAPI, ada: AsyncClient, team: str) -> tuple[str, str, str, str]:
    """Two people columns in the team's first table, with Bob in one row and Ada in another."""
    book = await make_book(ada, team)
    table = await first_table(app, book)
    owner = (await new_column(ada, table, "Owner", "person"))["id"]
    checker = (await new_column(ada, table, "Checker", "person"))["id"]
    bob_row, ada_row = (await row_order(app, table))[:2]
    bob, ada_id = str(await user_id(app, "bob")), str(await user_id(app, "ada"))
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change",
            json={
                "rows": [
                    {"id": bob_row, "cells": {owner: bob, checker: bob}},
                    {"id": ada_row, "cells": {owner: ada_id, checker: bob}},
                ]
            },
        )
    )
    return table, owner, checker, bob_row


async def test_a_person_who_leaves_is_taken_out_of_every_person_cell(
    app: FastAPI, join: Join
) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    table, owner, _, bob_row = await owners_of(app, ada, team)
    ada_row = (await row_order(app, table))[1]
    assert (
        await bob.delete(f"/api/teams/{team}/people/{await user_id(app, 'bob')}")
    ).status_code == 204
    assert await cells(app, bob_row) == {}
    assert await cells(app, ada_row) == {owner: str(await user_id(app, "ada"))}


async def test_a_removal_by_an_owner_takes_the_person_out_too(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    _, _, _, bob_row = await owners_of(app, ada, team)
    url = f"/api/teams/{team}/people/{await user_id(app, 'bob')}"
    assert (await ada.delete(url)).status_code == 204
    assert await cells(app, bob_row) == {}


async def test_another_team_keeps_the_same_person_in_its_cells(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    await owners_of(app, ada, team)
    mine = await make_team(bob, "Mine")
    book = await make_book(bob, mine)
    table = await first_table(app, book)
    owner = (await new_column(bob, table, "Owner", "person"))["id"]
    own_row = (
        await add_rows(bob, table, [{"cells": {owner: str(await user_id(app, "bob"))}}])
    ).json()[0]["id"]
    await ok(bob.delete(f"/api/teams/{team}/people/{await user_id(app, 'bob')}"))
    assert await cells(app, own_row) == {owner: str(await user_id(app, "bob"))}


async def test_leaving_tells_the_books_of_the_team(app: FastAPI, join: Join) -> None:
    platform = use(app, Silent())
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    await owners_of(app, ada, team)
    book = (await ok(ada.get(f"/api/teams/{team}/books"))).json()[0]["id"]
    platform.sent.clear()
    await ok(ada.delete(f"/api/teams/{team}/people/{await user_id(app, 'bob')}"))
    channel = f"private-user-{await user_id(app, 'ada')}"
    assert (channel, "changed", {"kind": "book", "id": book}) in platform.sent


async def test_a_change_made_while_someone_leaves_is_kept(app: FastAPI, join: Join) -> None:
    # The row is held by a lock, so the removal and the change both read it before either writes.
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    table = await first_table(app, await make_book(ada, team))
    owner = (await new_column(ada, table, "Owner", "person"))["id"]
    notes = (await new_column(ada, table, "Remark", "text"))["id"]
    bob_id = str(await user_id(app, "bob"))
    row = (await add_rows(ada, table, [{"cells": {owner: bob_id}}])).json()[0]["id"]
    leave = bob.delete(f"/api/teams/{team}/people/{bob_id}")
    change = ada.post(
        f"/api/tables/{table}/rows/change", json={"rows": [{"id": row, "cells": {notes: "Hi"}}]}
    )
    async with holding(app, f"SELECT id FROM table_rows WHERE id = '{row}' FOR UPDATE"):
        requests = [asyncio.ensure_future(leave), asyncio.ensure_future(change)]
        await waiting(app, requests)
    answers = [await request for request in requests]
    assert [answer.status_code for answer in answers] == [204, 200]
    assert await cells(app, row) == {notes: "Hi"}


async def test_a_person_cell_reads_the_team_once_for_one_row_and_for_five_hundred(
    app: FastAPI, join: Join
) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    table = await first_table(app, await make_book(ada, team))
    owner = (await new_column(ada, table, "Owner", "person"))["id"]
    bob_id = str(await user_id(app, "bob"))
    statements: list[str] = []
    engine = app.state.sessions.kw["bind"].sync_engine

    def seen(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    async def count_adds(amount: int) -> int:
        statements.clear()
        await add_rows(bob, table, [{"cells": {owner: bob_id}}] * amount)
        return len(statements)

    event.listen(engine, "before_cursor_execute", seen)
    try:
        one = await count_adds(1)
        many = await count_adds(500)
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert one == many


async def test_a_team_whose_books_have_no_person_column_loses_a_member_quietly(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    await make_book(ada, team)
    url = f"/api/teams/{team}/people/{await user_id(app, 'bob')}"
    assert (await ada.delete(url)).status_code == 204
