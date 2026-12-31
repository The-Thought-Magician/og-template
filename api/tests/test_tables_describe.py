"""Describe it, get an app: the plan streamed as pieces, the samples marked and removed, a plan that
fails a check sent back once, and what cannot be made left out and said. The writer is a script
of answers, so no model is called."""

import json
from copy import deepcopy
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from test_ai_requests import Scripted
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import BookAction, BookTable, TableColumn, TableRow
from app.tables import describe

PLAN: dict[str, Any] = {
    "title": "Gym members",
    "tables": [
        {
            "title": "Members",
            "columns": [
                {"title": "Name", "kind": "text"},
                {
                    "title": "Plan",
                    "kind": "choice",
                    "options": {"choices": [{"name": "Monthly", "colour": "blue"}]},
                },
                {"title": "Paid on", "kind": "date"},
                {"title": "Fee", "kind": "number", "options": {"decimals": 2, "sign": "$"}},
                {"title": "Label", "kind": "formula", "options": {"formula": "{Name}"}},
            ],
            "views": [
                {
                    "title": "By name",
                    "kind": "grid",
                    "options": {"sort": [{"column": "Name", "dir": "asc"}]},
                }
            ],
            "rows": [{"Name": "Ana", "Plan": "Monthly", "Paid on": -3, "Fee": "10.00"}],
        },
        {
            "title": "Plans",
            "columns": [
                {"title": "Name", "kind": "text"},
                {"title": "Member", "kind": "link", "options": {"table": "Members"}},
            ],
            "views": [],
            "rows": [],
        },
    ],
    "forms": [
        {
            "table": "Members",
            "title": "Join",
            "about": "Sign up",
            "fields": [{"column": "Name", "label": "Your name"}],
        }
    ],
}
MISSING_TABLE: dict[str, Any] = deepcopy(PLAN)
MISSING_TABLE["tables"][1]["columns"][1]["options"] = {"table": "Nowhere"}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.ai_text_provider = "claude_cli"
    settings.claude_cli_owner_email = "owner@example.com"
    return settings


def parse(text: str) -> list[tuple[str, dict[str, Any]]]:
    """The server-sent events of a response, as (event, data) pairs."""
    pieces: list[tuple[str, dict[str, Any]]] = []
    for block in text.strip().split("\n\n"):
        name, data = block.split("\n")
        pieces.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return pieces


def pieces_named(pieces: list[tuple[str, dict[str, Any]]], event: str) -> list[dict[str, Any]]:
    return [data for name, data in pieces if name == event]


async def describe_with(client: AsyncClient, team: str, text: str = "Track my gym") -> list[Any]:
    response = await client.post(f"/api/teams/{team}/describe", json={"text": text})
    assert response.status_code == 200, response.text
    return parse(response.text)


async def made_book(app: FastAPI, client: AsyncClient, team: str) -> UUID:
    """A book made by describe, from the plan."""
    app.state.writer = Scripted(json.dumps(PLAN))
    pieces = await describe_with(client, team)
    return UUID(pieces[0][1]["id"])


async def rows_of(app: FastAPI, book: UUID) -> list[TableRow]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(TableRow)
            .join(BookTable, BookTable.id == TableRow.table_id)
            .where(BookTable.book_id == book)
        )
        return list(found)


async def test_describe_streams_each_piece_and_marks_the_samples(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    app.state.writer = Scripted(json.dumps(PLAN))
    pieces = await describe_with(owner, team)
    names = [name for name, _ in pieces]
    assert names[0] == "title"
    assert names[-1] == "done"
    assert names.count("table") == 2
    assert "column" in names and "view" in names and "form" in names
    assert pieces[-1][1]["left_out"] == []
    book = UUID(pieces[0][1]["id"])
    rows = await rows_of(app, book)
    assert [row.sample for row in rows] == [True]
    async with app.state.sessions() as session:
        action = await session.scalar(select(BookAction).where(BookAction.book_id == book))
        assert action is not None
        assert action.state == "done"
        assert action.made["book"] == str(book)
        assert action.made["after"]["tables"] == 2


async def test_describe_sends_the_plan_back_once(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    writer = Scripted(json.dumps(MISSING_TABLE), json.dumps(PLAN))
    app.state.writer = writer
    pieces = await describe_with(owner, team)
    assert len(writer.prompts) == 2
    assert "Sample table Nowhere is missing." in writer.prompts[1].messages[0].content
    assert pieces[-1][1]["left_out"] == []


async def test_describe_leaves_out_what_fails_twice_and_says_so(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    app.state.writer = Scripted(json.dumps(MISSING_TABLE), json.dumps(MISSING_TABLE))
    pieces = await describe_with(owner, team)
    assert pieces[-1][1]["left_out"] == ["Column Member: Sample table Nowhere is missing."]
    assert "Plans" in [data["title"] for data in pieces_named(pieces, "table")]


async def test_describe_names_each_part_it_cannot_make(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    bad: dict[str, Any] = deepcopy(PLAN)
    bad["tables"].append(deepcopy(PLAN["tables"][0]))
    bad["tables"].append({"title": "Empty", "columns": []})
    bad["tables"][0]["columns"].append(
        {"title": "Broken", "kind": "formula", "options": {"formula": "{Name} +"}}
    )
    bad["tables"][0]["views"].append(
        {"title": "Bad view", "kind": "board", "options": {"by": "Missing"}}
    )
    bad["tables"][0]["rows"].append({"Nope": "x"})
    bad["forms"].append(
        {
            "table": "Nowhere",
            "title": "Lost",
            "about": "",
            "fields": [{"column": "Name", "label": "Name"}],
        }
    )
    app.state.writer = Scripted(json.dumps(bad), json.dumps(bad))
    pieces = await describe_with(owner, team)
    left = pieces[-1][1]["left_out"]
    assert "Table Members: its title is used twice." in left
    assert "Table Empty: A new table needs at least one column." in left
    assert "View Bad view: Missing is missing here." in left
    assert "Row 2 of Members is left out: a value does not fit." in left
    assert "Form Lost: Sample table Nowhere is missing." in left
    assert any(item.startswith("Column Broken: ") for item in left)


async def test_describe_refuses_an_answer_that_is_not_a_plan(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    app.state.writer = Scripted("not a plan", "still not a plan")
    response = await owner.post(f"/api/teams/{team}/describe", json={"text": "Track gym"})
    assert response.status_code == 502
    assert "did not give an answer the app can use" in response.text


async def test_describe_is_off_without_ai(app: FastAPI, join: Join, settings: Settings) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    app.state.writer = None
    response = await owner.post(f"/api/teams/{team}/describe", json={"text": "Track gym"})
    assert response.status_code == 404


async def test_describe_is_for_the_owner_only(app: FastAPI, join: Join, settings: Settings) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    ana = await join("ana")
    await add(app, team, "ana", "member")
    app.state.writer = Scripted(json.dumps(PLAN))
    response = await ana.post(f"/api/teams/{team}/describe", json={"text": "Track gym"})
    assert response.status_code == 403
    assert response.json()["detail"] == "AI is set up for its owner only here."


async def test_describe_is_404_for_a_stranger(app: FastAPI, join: Join, settings: Settings) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    eve = await join("eve")
    app.state.writer = Scripted(json.dumps(PLAN))
    response = await eve.post(f"/api/teams/{team}/describe", json={"text": "Track gym"})
    assert response.status_code == 404


async def test_describe_stops_at_the_book_limit(
    app: FastAPI, join: Join, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    monkeypatch.setattr(describe, "BOOKS_PER_TEAM", 0)
    app.state.writer = Scripted(json.dumps(PLAN))
    response = await owner.post(f"/api/teams/{team}/describe", json={"text": "Track gym"})
    assert response.status_code == 409


async def test_remove_samples_keeps_the_rows_that_are_not_samples(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    table = next(row.table_id for row in await rows_of(app, book))
    made = await owner.post(f"/api/tables/{table}/rows", json={"rows": [{"cells": {}}]})
    assert made.status_code == 201
    assert made.json()[0]["sample"] is False
    removed = await owner.delete(f"/api/books/{book}/samples")
    assert removed.status_code == 204
    rows = await rows_of(app, book)
    assert [row.sample for row in rows] == [False]


async def test_the_book_counts_its_sample_rows_and_the_count_falls_when_they_go(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    counted = sum(row.sample for row in await rows_of(app, book))
    assert counted > 0
    shown = await owner.get(f"/api/books/{book}")
    assert shown.json()["samples"] == counted
    await owner.delete(f"/api/books/{book}/samples")
    again = await owner.get(f"/api/books/{book}")
    assert again.json()["samples"] == 0


async def test_remove_samples_is_404_for_a_stranger(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    book = await made_book(app, owner, team)
    eve = await join("eve")
    response = await eve.delete(f"/api/books/{book}/samples")
    assert response.status_code == 404


async def test_a_sample_row_that_does_not_fit_is_left_out_alone(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    plan = deepcopy(PLAN)
    plan["tables"][0]["rows"].append({"Nope": "Bo"})
    # The part that fails is sent back once, and the model answers the same plan again.
    app.state.writer = Scripted(json.dumps(plan), json.dumps(plan))
    pieces = await describe_with(owner, team)
    assert pieces[-1][1]["left_out"] == ["Row 2 of Members is left out: a value does not fit."]
    rows = await rows_of(app, UUID(pieces[0][1]["id"]))
    assert [row.sample for row in rows] == [True]


async def test_a_link_to_a_name_no_row_has_is_left_out_and_said(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    plan = deepcopy(PLAN)
    plan["tables"][1]["rows"] = [{"Name": "Gym", "Member": ["Nobody"]}]
    app.state.writer = Scripted(json.dumps(plan), json.dumps(plan))
    pieces = await describe_with(owner, team)
    assert pieces[-1][1]["left_out"] == [
        "A link in row 1 of Member is left out: no row is named Nobody."
    ]
    book = UUID(pieces[0][1]["id"])
    assert len(await rows_of(app, book)) == 2


async def test_a_plan_over_the_free_row_limit_is_made_without_its_rows_and_says_why(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    settings.free_team_rows = 1
    owner = await join("owner")
    team = await make_team(owner)
    plan = deepcopy(PLAN)
    plan["tables"][0]["rows"].append({"Name": "Bo", "Plan": "Monthly", "Paid on": 2, "Fee": "5.00"})
    app.state.writer = Scripted(json.dumps(plan), json.dumps(plan))
    pieces = await describe_with(owner, team)
    assert pieces[-1][1]["left_out"] == [
        "Rows: A free team holds 1 rows in all its books. Upgrade to Pro, or delete rows."
    ]
    assert pieces_named(pieces, "rows") == []
    assert await rows_of(app, UUID(pieces[0][1]["id"])) == []


async def test_a_lookup_whose_link_is_missing_is_left_out_and_said(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    plan = deepcopy(PLAN)
    plan["tables"][1]["columns"].append(
        {"title": "Fee lookup", "kind": "lookup", "options": {"link": "Nowhere", "column": "Fee"}}
    )
    app.state.writer = Scripted(json.dumps(plan), json.dumps(plan))
    pieces = await describe_with(owner, team)
    assert pieces[-1][1]["left_out"] == ["Column Fee lookup: Sample column Nowhere is missing."]
    assert "Fee lookup" not in [data["title"] for data in pieces_named(pieces, "column")]


async def test_a_choices_column_takes_its_names_and_a_row_with_another_name_is_left_out(
    app: FastAPI, join: Join, settings: Settings
) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    plan = deepcopy(PLAN)
    plan["tables"][0]["columns"].append(
        {
            "title": "Tags",
            "kind": "choices",
            "options": {
                "choices": [
                    {"name": "Gym", "colour": "green"},
                    {"name": "Pool", "colour": "blue"},
                ]
            },
        }
    )
    plan["tables"][0]["rows"].append({"Name": "Bo", "Plan": "Monthly", "Tags": ["Gym", "Pool"]})
    plan["tables"][0]["rows"].append({"Name": "Cy", "Plan": "Yearly"})
    app.state.writer = Scripted(json.dumps(plan), json.dumps(plan))
    pieces = await describe_with(owner, team)
    assert pieces[-1][1]["left_out"] == ["Row 3 of Members is left out: a value does not fit."]
    book = UUID(pieces[0][1]["id"])
    async with app.state.sessions() as session:
        tags = await session.scalar(select(TableColumn).where(TableColumn.title == "Tags"))
    assert tags is not None
    ids = {choice["name"]: choice["id"] for choice in tags.options["choices"]}
    cells = [row.cells for row in await rows_of(app, book)]
    assert len(cells) == 2
    assert [ids["Gym"], ids["Pool"]] in [cell.get(str(tags.id)) for cell in cells]
