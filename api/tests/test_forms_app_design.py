"""The design of a form app: its strict shape, how its questions make and keep their columns, and
what a removed question with answers asks first."""

from copy import deepcopy
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import delete, func, select
from test_tables_books import ok
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import TableColumn, TableForm, TableRow
from app.tables.form_rules import DAILY_LIMIT, THANKS
from app.usage import today


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.forms_enabled = True
    settings.form_key = SecretStr("forms app test key")
    return settings


def question(
    key: str, kind: str = "text", label: str | None = None, **extra: object
) -> dict[str, Any]:
    return {"key": key, "kind": kind, "label": key.title() if label is None else label, **extra}


def design_of(*questions: dict[str, Any], **extra: object) -> dict[str, Any]:
    page = {"key": "first", "title": "", "text": "", "questions": list(questions)}
    return {"pages": [page], **extra}


async def make_app(client: AsyncClient, team: str) -> dict[str, Any]:
    response = await client.post(f"/api/teams/{team}/form-apps", json={"title": "Survey"})
    assert response.status_code == 201, response.text
    return response.json()


async def change(
    client: AsyncClient, app_id: str, design: dict[str, Any], **extra: object
) -> Response:
    return await client.post(f"/api/form-apps/{app_id}/design", json={"design": design, **extra})


async def columns_of(app: FastAPI, table: str) -> dict[str, TableColumn]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(TableColumn).where(TableColumn.table_id == UUID(table))
        )
        return {column.title: column for column in found}


async def column_ids(app: FastAPI, table: str) -> dict[str, UUID]:
    return {title: column.id for title, column in (await columns_of(app, table)).items()}


async def add_answer(app: FastAPI, table: str, cells: dict[str, Any]) -> None:
    async with app.state.sessions.begin() as session:
        session.add(TableRow(table_id=UUID(table), cells=cells, position=1))


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, dict[str, Any]]:
    ada = await join("ada")
    team = await make_team(ada)
    made = await make_app(ada, team)
    return ada, team, made


async def test_a_design_makes_a_column_for_each_question(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    design = design_of(question("full", label="Full name"), question("mail", "email", "Email"))
    await ok(change(ada, made["id"], design))
    columns = await column_ids(app, made["table_id"])
    assert set(columns) == {"Answer", "Full name", "Email"}
    shown = (await ok(ada.get(f"/api/form-apps/{made['id']}"))).json()["design"]
    first = shown["pages"][0]["questions"]
    assert [item["column"] for item in first] == [str(columns["Full name"]), str(columns["Email"])]
    assert [item["label"] for item in first] == ["Full name", "Email"]
    async with app.state.sessions() as session:
        stored = await session.get(TableForm, UUID(made["id"]))
    assert stored is not None
    assert [field["label"] for field in stored.fields] == ["Full name", "Email"]
    assert (
        stored.title == "Survey" and stored.thanks == THANKS and stored.daily_limit == DAILY_LIMIT
    )


async def test_a_saved_design_keeps_its_columns_when_it_is_sent_again(
    join: Join, app: FastAPI
) -> None:
    ada, _, made = await setup(join, app)
    design = design_of(question("full", label="Full name"))
    await ok(change(ada, made["id"], design))
    before = await column_ids(app, made["table_id"])
    await ok(change(ada, made["id"], design))
    assert await column_ids(app, made["table_id"]) == before


async def test_changing_words_changes_only_the_label(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    await ok(change(ada, made["id"], design_of(question("full", label="Full name"))))
    before = await column_ids(app, made["table_id"])
    await ok(change(ada, made["id"], design_of(question("full", label="Your full name"))))
    assert await column_ids(app, made["table_id"]) == before
    shown = (await ok(ada.get(f"/api/form-apps/{made['id']}"))).json()["design"]
    assert shown["pages"][0]["questions"][0]["label"] == "Your full name"
    async with app.state.sessions() as session:
        stored = await session.get(TableForm, UUID(made["id"]))
    assert stored is not None and stored.fields[0]["label"] == "Your full name"


async def test_a_question_keeps_its_kind(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    await ok(change(ada, made["id"], design_of(question("full", label="Full name"))))
    response = await change(ada, made["id"], design_of(question("full", "long_text", "Full name")))
    assert response.status_code == 422
    assert "keeps its kind" in response.json()["detail"]


async def test_a_removed_question_with_answers_asks_first(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    await ok(change(ada, made["id"], design_of(question("full", label="Full name"))))
    column = (await column_ids(app, made["table_id"]))["Full name"]
    await add_answer(app, made["table_id"], {str(column): "Ada"})
    response = await change(ada, made["id"], design_of(question("mail", "email", "Email")))
    assert response.status_code == 409
    assert response.json()["detail"].startswith('The question "Full name" has 1 answers.')
    await ok(change(ada, made["id"], design_of(question("mail", "email", "Email")), confirm=True))
    columns = await column_ids(app, made["table_id"])
    assert columns["Full name"] == column
    async with app.state.sessions() as session:
        answers = await session.scalar(select(func.count()).select_from(TableRow))
    assert answers == 1


async def test_a_removed_question_without_answers_keeps_its_column(
    join: Join, app: FastAPI
) -> None:
    ada, _, made = await setup(join, app)
    await ok(change(ada, made["id"], design_of(question("full", label="Full name"))))
    await ok(change(ada, made["id"], design_of(question("mail", "email", "Email"))))
    assert "Full name" in await column_ids(app, made["table_id"])
    again = await change(ada, made["id"], design_of(question("full2", label="Full name")))
    assert again.status_code == 204
    assert {"Full name", "Full name 2"} <= set(await column_ids(app, made["table_id"]))


async def test_a_removed_question_loses_its_column_only_when_told(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    await ok(change(ada, made["id"], design_of(question("full", label="Full name"))))
    await ok(
        change(ada, made["id"], design_of(question("mail", "email", "Email")), delete_columns=True)
    )
    assert "Full name" not in await column_ids(app, made["table_id"])


async def test_delete_columns_keeps_a_column_another_question_now_asks(
    join: Join, app: FastAPI
) -> None:
    ada, _, made = await setup(join, app)
    await ok(change(ada, made["id"], design_of(question("full", label="Full name"))))
    column = str((await column_ids(app, made["table_id"]))["Full name"])
    await ok(
        change(
            ada,
            made["id"],
            design_of(question("mail", "text", "Kept", column=column)),
            delete_columns=True,
        )
    )
    assert (await column_ids(app, made["table_id"]))["Full name"] == UUID(column)


async def test_a_question_names_a_column_of_its_table_or_is_refused(
    join: Join, app: FastAPI
) -> None:
    ada, _, made = await setup(join, app)
    response = await change(
        ada, made["id"], design_of(question("full", column=str(uuid4()), label="Full"))
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Pick a column of this table."


async def test_each_column_is_asked_once(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    await ok(change(ada, made["id"], design_of(question("full", label="Full name"))))
    column = str((await column_ids(app, made["table_id"]))["Full name"])
    response = await change(
        ada,
        made["id"],
        design_of(question("a", label="A", column=column), question("b", label="B", column=column)),
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Ask for each column once."


async def test_a_taken_title_gets_a_number_and_is_never_refused(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    design = design_of(question("one", "text", "Answer"), question("two", "text", "answer"))
    await ok(change(ada, made["id"], design))
    assert set(await columns_of(app, made["table_id"])) == {"Answer", "Answer 2", "answer 3"}
    shown = (await ok(ada.get(f"/api/form-apps/{made['id']}"))).json()["design"]
    assert [item["label"] for item in shown["pages"][0]["questions"]] == ["Answer", "answer"]


async def test_a_long_taken_title_is_cut_to_fit_its_number(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    long = "x" * 200
    await ok(change(ada, made["id"], design_of(question("long", "text", long))))
    await ok(
        change(
            ada,
            made["id"],
            design_of(question("long", "text", long), question("again", "text", long)),
        )
    )
    titles = set(await columns_of(app, made["table_id"]))
    assert "x" * 198 + " 2" in titles


async def test_a_question_cannot_name_a_column_of_another_kind(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    await ok(change(ada, made["id"], design_of(question("score", "number", "Score"))))
    score = (await column_ids(app, made["table_id"]))["Score"]
    named = {**question("words", "text", "Words"), "column": str(score)}
    response = await change(ada, made["id"], design_of(named))
    assert response.status_code == 422
    assert "keeps its kind" in response.json()["detail"]


async def test_a_table_holds_a_limited_number_of_columns(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    async with app.state.sessions.begin() as session:
        session.add_all(
            TableColumn(
                table_id=UUID(made["table_id"]),
                title=f"Extra {number}",
                kind="text",
                options={},
                position=number,
            )
            for number in range(99)
        )
    response = await change(ada, made["id"], design_of(question("more", label="More")))
    assert response.status_code == 409
    assert response.json()["detail"] == "A table holds 100 columns."


async def test_a_choice_question_keeps_the_ids_of_its_choices(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    first = [{"name": "Yes", "colour": "green"}, {"name": "No", "colour": "red"}]
    await ok(change(ada, made["id"], design_of(question("ok", "choice", "Okay?", choices=first))))
    shown = (await ok(ada.get(f"/api/form-apps/{made['id']}"))).json()["design"]
    choices = shown["pages"][0]["questions"][0]["choices"]
    assert [choice["name"] for choice in choices] == ["Yes", "No"]
    kept = [{**choices[0], "name": "Sure"}, {**choices[1]}]
    await ok(change(ada, made["id"], design_of(question("ok", "choice", "Okay?", choices=kept))))
    again = (await ok(ada.get(f"/api/form-apps/{made['id']}"))).json()["design"]
    after = again["pages"][0]["questions"][0]["choices"]
    assert after[0]["id"] == choices[0]["id"] and after[0]["name"] == "Sure"
    assert after[1]["id"] == choices[1]["id"]


@pytest.mark.parametrize(
    ("questions", "detail"),
    [
        ([question("x", "choice")], "A choice question needs at least one choice."),
        (
            [question("x", choices=[{"name": "Yes", "colour": "red"}])],
            "Only a choice, ranking or matrix question has choices.",
        ),
        (
            [
                question(
                    "x",
                    "choice",
                    choices=[{"name": "Yes", "colour": "red"}, {"name": "yes", "colour": "red"}],
                )
            ],
            "Two choices cannot have the same name.",
        ),
    ],
)
async def test_choices_fit_their_question(
    join: Join, app: FastAPI, questions: list[dict[str, Any]], detail: str
) -> None:
    ada, _, made = await setup(join, app)
    response = await change(ada, made["id"], design_of(*questions))
    assert response.status_code == 422
    assert detail in response.text


async def test_a_design_has_a_known_shape(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    valid = design_of(question("full", label="Full name"))
    cases: list[dict[str, Any]] = [
        {**valid, "pages": []},
        {**valid, "surprise": True},
        {**valid, "colour": "teal"},
        {**valid, "button": "  "},
        {**valid, "go_to": "http://example.com"},
        {**valid, "go_to": "https://user@example.com"},
        {**valid, "go_to": "https://"},
        design_of(question("full", label="Full name"), question("full", label="Again")),
        design_of(question("Bad Key", label="x")),
        design_of(question("x", label="")),
        design_of(question("x", "colour", label="x")),
    ]
    for design in cases:
        response = await change(ada, made["id"], design)
        assert response.status_code == 422, design
    too_many = {
        "pages": [
            {
                "key": f"p{page}",
                "questions": [question(f"q{page}-{number}") for number in range(10)],
            }
            for page in range(11)
        ]
    }
    response = await change(ada, made["id"], too_many)
    assert response.status_code == 422
    assert "at most 100 questions" in response.text
    for design in [
        {**valid, "go_to": "https://example.com/thanks"},
        {**valid, "step": "page", "colour": "green", "cover": "Hello", "button": "Go"},
    ]:
        await ok(change(ada, made["id"], design))


async def test_a_change_needs_a_member_and_a_form_app(join: Join, app: FastAPI) -> None:
    ada, team, made = await setup(join, app)
    bob = await join("bob")
    await add(app, team, "bob", "viewer")
    assert (await change(bob, made["id"], design_of())).status_code == 403
    eve = await join("eve")
    assert (await change(eve, made["id"], design_of())).status_code == 404
    plain = await ok(
        ada.post(
            f"/api/tables/{made['table_id']}/forms",
            json={
                "title": "Plain",
                "fields": [
                    {
                        "column": str((await column_ids(app, made["table_id"]))["Answer"]),
                        "label": "Name",
                    }
                ],
            },
        )
    )
    assert (await change(ada, plain.json()["id"], design_of())).status_code == 404


async def test_a_design_is_saved_with_the_form_and_the_design_is_copied_unchanged(
    join: Join, app: FastAPI
) -> None:
    ada, _, made = await setup(join, app)
    design = design_of(question("full", label="Full name"), go_to=None)
    snapshot = deepcopy(design)
    await ok(change(ada, made["id"], design))
    assert design == snapshot


async def rows_of(app: FastAPI, table: str) -> list[dict[str, Any]]:
    async with app.state.sessions() as session:
        found = await session.scalars(select(TableRow).where(TableRow.table_id == UUID(table)))
        return [row.cells for row in found]


async def send(client: AsyncClient, app_id: str, cells: dict[str, Any]) -> Response:
    link = (await ok(client.post(f"/api/forms/{app_id}/share"))).json()["link"]
    token = link.split("#token=")[1]
    return await client.post("/api/forms/send", json={"token": token, "cells": cells})


async def test_the_answer_column_holds_the_first_text_answer(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    design = design_of(
        question("score", "number", "Score"),
        question("unasked", "text", "Unasked"),
        question("name", "text", "Name"),
        question("notes", "text", "Notes"),
    )
    await ok(change(ada, made["id"], design))
    columns = await column_ids(app, made["table_id"])
    sent = await send(ada, made["id"], {str(columns["Score"]): 4, str(columns["Notes"]): "Hi"})
    assert sent.status_code == 201, sent.text
    assert await rows_of(app, made["table_id"]) == [
        {str(columns["Score"]): "4", str(columns["Notes"]): "Hi", str(columns["Answer"]): "Hi"}
    ]


async def test_the_answer_column_holds_the_day_without_a_text_answer(
    join: Join, app: FastAPI
) -> None:
    ada, _, made = await setup(join, app)
    await ok(change(ada, made["id"], design_of(question("score", "number", "Score"))))
    columns = await column_ids(app, made["table_id"])
    assert (await send(ada, made["id"], {str(columns["Score"]): 9})).status_code == 201
    [cells] = await rows_of(app, made["table_id"])
    assert cells[str(columns["Answer"])] == today().isoformat()


async def test_the_answer_column_is_left_out_when_it_is_gone(join: Join, app: FastAPI) -> None:
    ada, _, made = await setup(join, app)
    await ok(change(ada, made["id"], design_of(question("score", "number", "Score"))))
    columns = await column_ids(app, made["table_id"])
    async with app.state.sessions.begin() as session:
        await session.execute(delete(TableColumn).where(TableColumn.id == columns["Answer"]))
    assert (await send(ada, made["id"], {str(columns["Score"]): 9})).status_code == 201
    [cells] = await rows_of(app, made["table_id"])
    assert cells == {str(columns["Score"]): "9"}
