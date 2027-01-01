"""The question kinds of a form app: each one's column, the shape each one needs, what a matrix
row does when it is removed, and what a visitor's answer must hold for each kind."""

from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import select
from test_files import FakeStorage, use_rustfs
from test_tables_books import ok
from test_teams import Join, make_team

from app.config import Settings
from app.models import TableColumn, TableRow


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.forms_enabled = True
    settings.form_key = SecretStr("forms app test key")
    return settings


def question(key: str, kind: str, label: str | None = None, **extra: object) -> dict[str, Any]:
    return {"key": key, "kind": kind, "label": label or key.title(), **extra}


def design_of(*questions: dict[str, Any]) -> dict[str, Any]:
    return {"pages": [{"key": "first", "questions": list(questions)}]}


YES_NO_CHOICES = [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]


async def setup(join: Join) -> tuple[AsyncClient, str, str, str]:
    ada = await join("ada")
    team = await make_team(ada)
    made = (await ok(ada.post(f"/api/teams/{team}/form-apps", json={"title": "Survey"}))).json()
    return ada, team, made["id"], made["table_id"]


async def change(
    client: AsyncClient, app_id: str, design: dict[str, Any], **extra: object
) -> Response:
    return await client.post(f"/api/form-apps/{app_id}/design", json={"design": design, **extra})


async def columns_by_title(app: FastAPI, table: str) -> dict[str, TableColumn]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(TableColumn).where(TableColumn.table_id == UUID(table))
        )
        return {column.title: column for column in found}


async def share(client: AsyncClient, app_id: str) -> str:
    link = (await ok(client.post(f"/api/forms/{app_id}/share"))).json()["link"]
    return str(link.split("#token=")[1])


async def show(client: AsyncClient, token: str) -> dict[str, Any]:
    return (await ok(client.post("/api/forms/show", json={"token": token}))).json()


async def send(client: AsyncClient, token: str, cells: dict[str, object]) -> Response:
    return await client.post("/api/forms/send", json={"token": token, "cells": cells})


async def test_each_kind_makes_the_column_it_is_stored_in(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    design = design_of(
        question("mood", "yes_no", "Happy?"),
        question("score", "scale", "Score"),
        question("order", "ranking", "Order", choices=YES_NO_CHOICES),
        question(
            "rate",
            "matrix",
            "Rate",
            choices=YES_NO_CHOICES,
            rows=[{"label": "Speed"}, {"label": "Price"}],
        ),
        question("about", "section", "About", help="Some words."),
    )
    await ok(change(ada, made, design))
    columns = await columns_by_title(app, table)
    assert set(columns) == {"Answer", "Happy?", "Score", "Order", "Rate: Speed", "Rate: Price"}
    assert columns["Happy?"].kind == "choice"
    assert [choice["name"] for choice in columns["Happy?"].options["choices"]] == ["Yes", "No"]
    assert columns["Score"].kind == "number"
    assert columns["Order"].kind == "choices"
    assert columns["Rate: Speed"].kind == "choice" == columns["Rate: Price"].kind
    shown = (await ok(ada.get(f"/api/form-apps/{made}"))).json()["design"]
    questions = shown["pages"][0]["questions"]
    assert questions[0]["choices"][0]["name"] == "Yes"
    assert questions[3]["rows"][0]["column"] == str(columns["Rate: Speed"].id)
    assert questions[3]["choices"] != []
    assert questions[4]["column"] is None and questions[4]["rows"] == []


async def test_a_section_makes_no_column_and_no_field(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_of(question("about", "section", "About"))))
    assert set(await columns_by_title(app, table)) == {"Answer"}
    assert (await ok(ada.get(f"/api/form-apps/{made}"))).json()["design"]["pages"][0]["questions"]


@pytest.mark.parametrize(
    ("question_", "detail"),
    [
        (question("a", "yes_no", choices=YES_NO_CHOICES), "Only a choice, ranking or matrix"),
        (question("a", "ranking"), "A choice question needs at least one choice."),
        (question("a", "matrix", choices=YES_NO_CHOICES), "A matrix needs at least one row."),
        (question("a", "text", rows=[{"label": "x"}]), "Only a matrix has rows."),
        (question("a", "section", required=True), "A section asks nothing"),
    ],
)
async def test_each_kind_needs_the_parts_it_names(
    join: Join, question_: dict[str, Any], detail: str
) -> None:
    ada, _, made, _ = await setup(join)
    response = await change(ada, made, design_of(question_))
    assert response.status_code == 422
    assert detail in response.text


async def test_a_file_question_needs_files_to_be_on(
    join: Join, app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, _, made, table = await setup(join)
    response = await change(ada, made, design_of(question("docs", "file", "Docs")))
    assert response.status_code == 422
    assert response.json()["detail"] == "Files are off, so there are no file questions."
    use_rustfs(monkeypatch)
    settings.storage_provider = "rustfs"
    app.state.storage = FakeStorage()
    await ok(change(ada, made, design_of(question("docs", "file", "Docs"))))
    assert (await columns_by_title(app, table))["Docs"].kind == "file"


async def test_a_question_keeps_its_kind_in_its_column(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join)
    await ok(change(ada, made, design_of(question("score", "scale", "Score"))))
    response = await change(ada, made, design_of(question("score", "rating", "Score")))
    assert response.status_code == 422
    assert "keeps its kind" in response.json()["detail"]


async def test_a_matrix_row_keeps_its_column_by_its_label(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    matrix = question(
        "rate",
        "matrix",
        "Rate",
        choices=YES_NO_CHOICES,
        rows=[{"label": "Speed"}, {"label": "Price"}],
    )
    await ok(change(ada, made, design_of(matrix)))
    before = (await columns_by_title(app, table))["Rate: Speed"].id
    renamed = question(
        "rate",
        "matrix",
        "Rate",
        choices=YES_NO_CHOICES,
        rows=[{"label": "speed"}, {"label": "Care"}],
    )
    await ok(change(ada, made, design_of(renamed)))
    columns = await columns_by_title(app, table)
    assert columns["Rate: Speed"].id == before
    assert "Rate: Care" in columns and "Rate: Price" in columns


async def test_a_removed_matrix_row_with_answers_asks_first(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    matrix = question(
        "rate",
        "matrix",
        "Rate",
        choices=YES_NO_CHOICES,
        rows=[{"label": "Speed"}, {"label": "Price"}],
    )
    await ok(change(ada, made, design_of(matrix)))
    column = (await columns_by_title(app, table))["Rate: Price"].id
    async with app.state.sessions.begin() as session:
        session.add(TableRow(table_id=UUID(table), cells={str(column): "x"}, position=1))
    shorter = question("rate", "matrix", "Rate", choices=YES_NO_CHOICES, rows=[{"label": "Speed"}])
    response = await change(ada, made, design_of(shorter))
    assert response.status_code == 409
    assert response.json()["detail"].startswith('The question "Rate: Price" has 1 answers.')


async def test_a_visitor_sees_the_design_with_the_choices_and_their_ids(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join)
    await ok(
        change(
            ada,
            made,
            design_of(question("mood", "yes_no", "Happy?"), question("about", "section", "About")),
        )
    )
    token = await share(ada, made)
    shown = await show(ada, token)
    assert shown["design"]["pages"][0]["questions"][0]["choices"][0]["name"] == "Yes"
    assert [field["label"] for field in shown["fields"]] == ["Happy?"]
    assert shown["fields"][0]["choices"][0]["name"] == "Yes"


async def test_a_visitor_answer_is_checked_for_each_kind(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join)
    design = design_of(
        question("mood", "yes_no", "Happy?", required=True),
        question("score", "scale", "Score"),
        question("order", "ranking", "Order", choices=YES_NO_CHOICES),
        question("rate", "matrix", "Rate", choices=YES_NO_CHOICES, rows=[{"label": "Speed"}]),
        question("mail", "email", "Mail"),
        question("about", "section", "About"),
    )
    await ok(change(ada, made, design))
    token = await share(ada, made)
    columns = await columns_by_title(app, table)
    yes = str(columns["Happy?"].options["choices"][0]["id"])
    red, blue = (str(choice["id"]) for choice in columns["Order"].options["choices"])
    speed = str(columns["Rate: Speed"].id)
    speed_choice = str(columns["Rate: Speed"].options["choices"][0]["id"])
    ok_cells = {
        str(columns["Happy?"].id): yes,
        str(columns["Score"].id): 7,
        str(columns["Order"].id): [blue, red],
        speed: speed_choice,
        str(columns["Mail"].id): "ada@example.com",
    }
    sent = await send(ada, token, ok_cells)
    assert sent.status_code == 201, sent.text
    async with app.state.sessions() as session:
        rows = list(await session.scalars(select(TableRow).where(TableRow.table_id == UUID(table))))
    stored = [row.cells for row in rows if row.cells.get(str(columns["Happy?"].id))]
    assert stored and stored[0][str(columns["Score"].id)] == "7"
    for bad, detail in [
        ({**ok_cells, str(columns["Happy?"].id): None}, "Happy? is required."),
        ({**ok_cells, str(columns["Score"].id): 11}, "Score: Use a whole number from 0 to 10."),
        ({**ok_cells, str(columns["Score"].id): "2.5"}, "Score: Use a whole number from 0 to 10."),
        ({**ok_cells, str(columns["Score"].id): "soon"}, "Score: Use a number, as text"),
        (
            {**ok_cells, str(columns["Order"].id): [blue]},
            "Order: Put each choice in order, once each.",
        ),
        ({**ok_cells, str(columns["Order"].id): "red"}, "Order: Pick choices from the list."),
        ({**ok_cells, str(columns["Mail"].id): "not-an-address"}, "Mail: Use an email address"),
    ]:
        response = await send(ada, token, bad)
        assert response.status_code == 422, bad
        assert detail in response.text, response.text
    only_the_required = await send(ada, token, {str(columns["Happy?"].id): yes})
    assert only_the_required.status_code == 201, only_the_required.text
    unknown = await send(ada, token, {str(uuid_of()): "x"})
    assert unknown.status_code == 422
    assert unknown.json()["detail"] == "Pick a field of this form."


def uuid_of() -> UUID:
    return UUID("00000000-0000-0000-0000-000000000001")


async def test_a_visitor_sends_a_file_with_the_file_routes_only(
    join: Join, app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_rustfs(monkeypatch)
    settings.storage_provider = "rustfs"
    app.state.storage = FakeStorage()
    ada, _, made, table = await setup(join)
    await ok(change(ada, made, design_of(question("docs", "file", "Docs"))))
    token = await share(ada, made)
    column = str((await columns_by_title(app, table))["Docs"].id)
    response = await send(ada, token, {column: "report.pdf"})
    assert response.status_code == 422
    assert response.json()["detail"] == "Docs: Send each file with its id and its secret."
