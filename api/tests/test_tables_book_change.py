"""Change a book in words: what is added at once, the removals answered first and run on a second
call, and Undo for the last AI change. The writer is a script of answers, so no model is called."""

import json
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import AsyncClient, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_ai_requests import Scripted
from test_tables_describe import made_book, rows_of
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import Book, BookTable, TableColumn
from app.tables import book_change as change_book

ADD: dict[str, Any] = {
    "tables": [
        {
            "title": "Goals",
            "columns": [{"title": "Name", "kind": "text"}],
            "views": [{"title": "All goals", "kind": "grid", "options": {}}],
            "rows": [{"Name": "Run"}],
        },
        {
            "title": "Members",
            "columns": [{"title": "Email", "kind": "email"}],
            "rows": [{"Name": "Bo", "Email": "bo@example.com"}],
        },
    ],
    "forms": [
        {
            "table": "Goals",
            "title": "Goal",
            "about": "",
            "fields": [{"column": "Name", "label": "Goal"}],
        }
    ],
}
PHONE: dict[str, Any] = {
    "tables": [{"title": "Members", "columns": [{"title": "Phone", "kind": "phone"}]}]
}
REMOVALS: dict[str, Any] = {
    "remove_tables": ["Plans"],
    "remove_columns": [{"table": "Members", "column": "Fee"}],
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.ai_text_provider = "claude_cli"
    settings.claude_cli_owner_email = "owner@example.com"
    return settings


async def change(client: AsyncClient, book: UUID | str, body: dict[str, Any]) -> Response:
    return await client.post(f"/api/books/{book}/change", json=body)


async def undo(client: AsyncClient, book: UUID | str) -> Response:
    return await client.post(f"/api/books/{book}/undo")


async def empty_book(app: FastAPI, team: str) -> UUID:
    """A book with no tables, made straight in the database."""
    async with app.state.sessions.begin() as session:
        book = Book(team_id=UUID(team), title="Bare", colour="blue")
        session.add(book)
        await session.flush()
        return book.id


async def column_id(app: FastAPI, table_title: str, title: str) -> UUID:
    async with app.state.sessions() as session:
        found = await session.scalar(
            select(TableColumn.id)
            .join(BookTable, BookTable.id == TableColumn.table_id)
            .where(BookTable.title == table_title, TableColumn.title == title)
        )
    assert found is not None
    return found


async def column_exists(app: FastAPI, table_title: str, title: str) -> bool:
    async with app.state.sessions() as session:
        found = await session.scalar(
            select(TableColumn.id)
            .join(BookTable, BookTable.id == TableColumn.table_id)
            .where(BookTable.title == table_title, TableColumn.title == title)
        )
    return found is not None


async def table_titles(app: FastAPI, book: UUID) -> list[str]:
    async with app.state.sessions() as session:
        found = await session.scalars(select(BookTable.title).where(BookTable.book_id == book))
        return list(found)


async def test_change_adds_at_once_and_undo_takes_it_back(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    app.state.writer = Scripted(json.dumps(ADD))
    response = await change(owner, book, {"text": "Add goals and emails"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["done"].startswith("Made ")
    assert body["plan"] is None
    assert body["left_out"] == []
    assert "Goals" in await table_titles(app, book)
    assert (await undo(owner, book)).status_code == 204
    assert "Goals" not in await table_titles(app, book)
    assert (await undo(owner, book)).status_code == 409


async def test_change_names_the_rows_it_cannot_make(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    bad = {
        "tables": [
            {
                "title": "Goals",
                "columns": [{"title": "Name", "kind": "text"}],
                "rows": [{"Nope": "x"}],
            }
        ]
    }
    app.state.writer = Scripted(json.dumps(bad), json.dumps(bad))
    body = (await change(owner, book, {"text": "Goals"})).json()
    assert body["done"] == "Made 1 table, 1 column."
    assert body["left_out"] == ["Row 1 of Goals is left out: a value does not fit."]


async def test_change_names_a_column_that_clashes(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    clash = {"tables": [{"title": "Members", "columns": [{"title": "name", "kind": "text"}]}]}
    app.state.writer = Scripted(json.dumps(clash), json.dumps(clash))
    body = (await change(owner, book, {"text": "Add a name"})).json()
    assert body["done"] is None
    assert body["left_out"] == ["Column name: The database did not keep it."]


async def test_change_needs_either_words_or_a_plan(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    assert (await change(owner, book, {})).status_code == 422
    both = {"text": "Add", "plan": str(uuid4())}
    assert (await change(owner, book, both)).status_code == 422


async def test_change_plan_that_is_not_waiting_is_404(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    assert (await change(owner, book, {"plan": str(uuid4())})).status_code == 404


async def test_removals_wait_for_a_second_call_and_then_run(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    app.state.writer = Scripted(json.dumps(REMOVALS))
    asked = (await change(owner, book, {"text": "Drop Plans and Fee"})).json()
    assert asked["done"] is None
    assert asked["remove"] == [
        "Remove table Plans with 0 rows.",
        "Remove column Fee with 1 row.",
    ]
    confirmed = await change(owner, book, {"plan": asked["plan"]})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["done"] == "Removed table Plans. Removed column Fee."
    assert "Plans" not in await table_titles(app, book)
    assert not await column_exists(app, "Members", "Fee")


async def test_undo_is_refused_after_a_removal(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    app.state.writer = Scripted(json.dumps(REMOVALS))
    asked = (await change(owner, book, {"text": "Drop Plans and Fee"})).json()
    await change(owner, book, {"plan": asked["plan"]})
    refused = await undo(owner, book)
    assert refused.status_code == 409
    assert (
        refused.json()["detail"]
        == "That change removed or changed things. Those cannot be put back."
    )


async def test_removals_name_what_is_not_there(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    missing = {
        "remove_tables": ["Nope", "Plans"],
        "remove_columns": [
            {"table": "Nope", "column": "x"},
            {"table": "Members", "column": "Nope"},
            {"table": "Members", "column": "Name"},
            {"table": "Plans", "column": "Name"},
        ],
    }
    app.state.writer = Scripted(json.dumps(missing))
    body = (await change(owner, book, {"text": "Remove what is not there"})).json()
    assert body["left_out"] == [
        "Table Nope: is not in this book.",
        "Column x: is not in Nope.",
        "Column Nope: is not in Members.",
        "Column Name: it is the name of its table.",
    ]
    assert body["remove"] == ["Remove table Plans with 0 rows."]


async def test_change_of_a_book_with_no_tables(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await empty_book(app, team)
    writer = Scripted(json.dumps({}))
    app.state.writer = writer
    body = (await change(owner, book, {"text": "Nothing to change"})).json()
    assert body == {"done": None, "left_out": [], "plan": None, "remove": []}
    assert "The book has no tables." in writer.prompts[0].messages[0].content


async def test_undo_is_refused_when_nothing_was_changed_by_ai(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await empty_book(app, team)
    refused = await undo(owner, book)
    assert refused.status_code == 409
    assert refused.json()["detail"] == "There is no AI change to undo here."


async def test_undo_of_a_change_without_forms_or_views_twice_is_refused(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    app.state.writer = Scripted(json.dumps(PHONE))
    assert (await change(owner, book, {"text": "Add a phone"})).status_code == 200
    assert (await undo(owner, book)).status_code == 204
    again = await undo(owner, book)
    assert again.status_code == 409
    assert again.json()["detail"] == "There is no AI change to undo here."


async def test_undo_is_refused_when_a_row_was_edited(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    row = (await rows_of(app, book))[0]
    name = await column_id(app, "Members", "Name")
    edited = {"rows": [{"id": str(row.id), "cells": {str(name): "Bo"}}]}
    assert (
        await owner.post(f"/api/tables/{row.table_id}/rows/change", json=edited)
    ).status_code == 200
    refused = await undo(owner, book)
    assert refused.status_code == 409
    assert refused.json()["detail"].startswith("Someone changed these since")


async def test_undo_is_refused_when_a_row_was_deleted(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    row = (await rows_of(app, book))[0]
    gone = await owner.post(f"/api/tables/{row.table_id}/rows/delete", json={"ids": [str(row.id)]})
    assert gone.status_code == 204
    assert (await undo(owner, book)).status_code == 409


async def test_undo_is_refused_when_a_table_was_added(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    added = await owner.post(f"/api/books/{book}/tables", json={"title": "Extra"})
    assert added.status_code == 201
    assert (await undo(owner, book)).status_code == 409


async def test_undo_is_refused_when_a_column_of_the_change_was_removed(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    app.state.writer = Scripted(json.dumps(ADD))
    assert (await change(owner, book, {"text": "Add goals"})).status_code == 200
    goal = await column_id(app, "Goals", "Name")
    assert (await owner.delete(f"/api/columns/{goal}")).status_code == 422
    email = await column_id(app, "Members", "Email")
    assert (await owner.delete(f"/api/columns/{email}")).status_code == 204
    assert (await undo(owner, book)).status_code == 409


async def test_undo_takes_back_a_describe_by_deleting_the_book(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    assert (await undo(owner, book)).status_code == 204
    async with app.state.sessions() as session:
        assert await session.scalar(select(Book.id).where(Book.id == book)) is None


async def test_strangers_get_404_for_change_and_undo(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    eve = await join("eve")
    assert (await change(eve, book, {"text": "Add"})).status_code == 404
    assert (await undo(eve, book)).status_code == 404


async def test_change_is_off_without_ai(app: FastAPI, join: Join, settings: Settings) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    app.state.writer = None
    assert (await change(owner, book, {"text": "Add"})).status_code == 404


async def test_a_member_is_refused_the_owner_only_ai(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    ana = await join("ana")
    await add(app, team, "ana", "member")
    app.state.writer = Scripted(json.dumps(PHONE))
    assert (await change(ana, book, {"text": "Add"})).status_code == 403


async def column_kind(app: FastAPI, table_title: str, title: str) -> str:
    async with app.state.sessions() as session:
        found = await session.scalar(
            select(TableColumn.kind)
            .join(BookTable, BookTable.id == TableColumn.table_id)
            .where(BookTable.title == table_title, TableColumn.title == title)
        )
    assert found is not None
    return found


async def test_rows_that_match_a_filter_wait_for_a_second_call(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    name = await column_id(app, "Members", "Name")
    plan = {
        "remove_rows": [
            {"table": "Members", "filter": {"column": str(name), "op": "is", "value": "Ana"}}
        ]
    }
    app.state.writer = Scripted(json.dumps(plan))
    asked = (await change(owner, book, {"text": "Drop Ana"})).json()
    assert asked["remove"] == ["Remove 1 row of Members that match the filter."]
    confirmed = await change(owner, book, {"plan": asked["plan"]})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["done"] == "Removed 1 row of Members that matched."
    assert await rows_of(app, book) == []


async def test_a_changed_kind_shows_what_is_lost_and_runs_on_a_second_call(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    plan = {"change_columns": [{"table": "Members", "column": "Plan", "kind": "number"}]}
    app.state.writer = Scripted(json.dumps(plan))
    asked = (await change(owner, book, {"text": "Make the plan a number"})).json()
    assert asked["remove"][0].startswith("Change column Plan to number, which loses ")
    assert await column_kind(app, "Members", "Plan") == "choice"
    confirmed = await change(owner, book, {"plan": asked["plan"]})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["done"] == "Changed column Plan to number."
    assert await column_kind(app, "Members", "Plan") == "number"


async def test_rows_and_kinds_that_cannot_be_planned_are_left_out_and_said(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    plan = {
        "remove_rows": [
            {"table": "Nowhere", "filter": {}},
            {"table": "Members", "filter": {"column": "nope"}},
            {"table": "Plans", "filter": {}},
        ],
        "change_columns": [
            {"table": "Nowhere", "column": "Fee", "kind": "text"},
            {"table": "Members", "column": "Missing", "kind": "text"},
            {"table": "Members", "column": "Name", "kind": "link"},
            {"table": "Members", "column": "Fee", "kind": "text"},
            {"table": "Plans", "column": "Name", "kind": "text"},
        ],
        "remove_tables": ["Plans"],
        "remove_columns": [{"table": "Members", "column": "Fee"}],
    }
    app.state.writer = Scripted(json.dumps(plan))
    body = (await change(owner, book, {"text": "Clean up"})).json()
    assert body["remove"] == [
        "Remove table Plans with 0 rows.",
        "Remove column Fee with 1 row.",
    ]
    assert len(body["left_out"]) == 6
    assert body["left_out"][0] == "Rows of Nowhere: that table is not in this book."
    assert body["left_out"][1].startswith("Rows of Members: ")
    assert body["left_out"][2] == "Column Fee: is not in Nowhere."
    assert body["left_out"][3] == "Column Missing: is not in Members."
    assert body["left_out"][4] == "Column Name: A link or file column keeps its kind."
    assert body["left_out"][5] == "Column Fee: it is being removed."


async def test_a_plan_that_breaks_halfway_makes_none_of_its_changes(
    app: FastAPI, join: Join, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    name = await column_id(app, "Members", "Name")
    plan = {
        "remove_rows": [
            {"table": "Members", "filter": {"column": str(name), "op": "is", "value": "Ana"}}
        ],
        "remove_tables": ["Plans"],
    }
    app.state.writer = Scripted(json.dumps(plan))
    asked = (await change(owner, book, {"text": "Drop Ana and Plans"})).json()
    real = change_book.apply_item
    calls: list[str] = []

    async def breaking(session: AsyncSession, team_id: UUID, item: dict[str, Any]) -> None:
        calls.append(item["kind"])
        if len(calls) == 2:
            raise HTTPException(409, "Stopped for the test.")
        await real(session, team_id, item)

    monkeypatch.setattr(change_book, "apply_item", breaking)
    refused = await change(owner, book, {"plan": asked["plan"]})
    assert refused.status_code == 409
    assert calls == ["rows", "table"]
    assert len(await rows_of(app, book)) == 1
    assert "Plans" in await table_titles(app, book)


async def test_undo_is_refused_when_something_it_made_was_renamed(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    app.state.writer = Scripted(json.dumps(ADD))
    assert (await change(owner, book, {"text": "Add goals and emails"})).status_code == 200
    async with app.state.sessions() as session:
        goals = await session.scalar(select(BookTable.id).where(BookTable.title == "Goals"))
    assert goals is not None
    renamed = await owner.post(f"/api/tables/{goals}", json={"title": "Aims"})
    assert renamed.status_code == 204
    refused = await undo(owner, book)
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Someone changed these since, so Undo cannot take them back."


async def table_id_of(client: AsyncClient, book: UUID, title: str) -> str:
    shape = (await client.get(f"/api/books/{book}")).json()
    return next(item["id"] for item in shape["tables"] if item["title"] == title)


async def named_ana(app: FastAPI, book: UUID, name: UUID) -> int:
    return sum(1 for row in await rows_of(app, book) if row.cells.get(str(name)) == "Ana")


async def test_rows_added_after_the_list_wait_for_a_new_yes(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    name = await column_id(app, "Members", "Name")
    members = await table_id_of(owner, book, "Members")
    plan = {
        "remove_rows": [
            {"table": "Members", "filter": {"column": str(name), "op": "is", "value": "Ana"}}
        ]
    }
    app.state.writer = Scripted(json.dumps(plan))
    asked = (await change(owner, book, {"text": "Drop Ana"})).json()
    assert asked["remove"] == ["Remove 1 row of Members that match the filter."]
    added = await owner.post(
        f"/api/tables/{members}/rows", json={"rows": [{"cells": {str(name): "Ana"}}]}
    )
    assert added.status_code == 201, added.text
    again = (await change(owner, book, {"plan": asked["plan"]})).json()
    assert again["done"] is None
    assert again["plan"] == asked["plan"]
    assert again["remove"] == ["Remove 2 rows of Members that match the filter."]
    assert await named_ana(app, book, name) == 2
    confirmed = await change(owner, book, {"plan": asked["plan"]})
    assert confirmed.json()["done"] == "Removed 2 rows of Members that matched."
    assert await named_ana(app, book, name) == 0


async def test_a_removal_that_is_gone_is_not_run_and_the_list_is_made_again(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    app.state.writer = Scripted(json.dumps(REMOVALS))
    asked = (await change(owner, book, {"text": "Drop Plans and Fee"})).json()
    async with app.state.sessions.begin() as session:
        await session.execute(delete(BookTable).where(BookTable.title == "Plans"))
    again = (await change(owner, book, {"plan": asked["plan"]})).json()
    assert again["done"] is None
    assert again["plan"] == asked["plan"]
    assert again["remove"] == ["Remove column Fee with 1 row."]
    assert again["left_out"] == ["Table Plans: is not in this book."]
    assert await column_exists(app, "Members", "Fee")


async def test_a_removal_whose_every_part_is_gone_closes_the_plan(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    app.state.writer = Scripted(json.dumps({"remove_tables": ["Plans"]}))
    asked = (await change(owner, book, {"text": "Drop Plans"})).json()
    async with app.state.sessions.begin() as session:
        await session.execute(delete(BookTable).where(BookTable.title == "Plans"))
    again = (await change(owner, book, {"plan": asked["plan"]})).json()
    assert again["done"] is None
    assert again["plan"] is None
    assert again["remove"] == []
    assert again["left_out"] == ["Table Plans: is not in this book."]
    confirmed = await change(owner, book, {"plan": asked["plan"]})
    assert confirmed.status_code == 404
