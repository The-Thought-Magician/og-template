"""Form apps from our templates or from a design of their own, and the quiz: its score, and the
right answers, which a visitor sees only when the maker shows them."""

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
from app.forms_app.design import FormDesign
from app.forms_app.templates import TEMPLATES
from app.models import TableColumn, TableForm
from app.tables.form_rules import THANKS

KEYS = ["contact", "event", "feedback", "job", "order", "quiz"]


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.forms_enabled = True
    settings.form_key = SecretStr("forms app test key")
    return settings


async def setup(join: Join) -> tuple[AsyncClient, str]:
    ada = await join("ada")
    return ada, await make_team(ada)


async def make(client: AsyncClient, team: str, body: dict[str, Any]) -> Response:
    return await client.post(f"/api/teams/{team}/form-apps", json={"title": "Made", **body})


async def columns_by_title(app: FastAPI, table: str) -> dict[str, TableColumn]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(TableColumn).where(TableColumn.table_id == UUID(table))
        )
        return {column.title: column for column in found}


async def stored_design(app: FastAPI, app_id: str) -> dict[str, Any]:
    async with app.state.sessions() as session:
        form = await session.get(TableForm, UUID(app_id))
    assert form is not None
    return form.design


async def share(client: AsyncClient, app_id: str) -> str:
    link = (await ok(client.post(f"/api/forms/{app_id}/share"))).json()["link"]
    return str(link.split("#token=")[1])


async def answer(client: AsyncClient, token: str, cells: dict[str, object]) -> Response:
    return await client.post("/api/forms/send", json={"token": token, "cells": cells})


def quiz_design(quiz_answers: bool) -> dict[str, Any]:
    return {
        "pages": [
            {
                "key": "quiz",
                "questions": [
                    {
                        "key": "capital",
                        "kind": "choice",
                        "label": "Capital?",
                        "choices": [
                            {"name": "Paris", "colour": "blue"},
                            {"name": "Lyon", "colour": "red"},
                        ],
                        "correct": "Paris",
                    },
                    {"key": "water", "kind": "yes_no", "label": "Wet?", "correct": "Yes"},
                    {"key": "note", "kind": "text", "label": "Note"},
                ],
            }
        ],
        "quiz": True,
        "quiz_answers": quiz_answers,
    }


def test_each_template_is_a_valid_design() -> None:
    assert [template["key"] for template in TEMPLATES] == KEYS
    for template in TEMPLATES:
        design = FormDesign.model_validate(template["design"])
        assert design.pages[0].questions


async def test_the_templates_are_listed_for_the_team(join: Join, app: FastAPI) -> None:
    ada, team = await setup(join)
    listed = (await ok(ada.get(f"/api/teams/{team}/form-app-templates"))).json()
    assert [item["key"] for item in listed] == KEYS
    assert all(item["title"] and item["about"] for item in listed)


@pytest.mark.parametrize("key", KEYS)
async def test_each_template_makes_its_form_app_with_its_columns(
    join: Join, app: FastAPI, key: str
) -> None:
    ada, team = await setup(join)
    made = await make(ada, team, {"template": key})
    assert made.status_code == 201, made.text
    app_id, table = made.json()["id"], made.json()["table_id"]
    design = await stored_design(app, app_id)
    questions = [question for page in design["pages"] for question in page["questions"]]
    assert questions
    columns = await columns_by_title(app, table)
    assert "Answer" in columns
    assert all(question["column"] for question in questions if question["kind"] != "section")


async def test_a_quiz_template_scores_its_answers_and_shows_the_right_ones(
    join: Join, app: FastAPI
) -> None:
    ada, team = await setup(join)
    made = (await make(ada, team, {"template": "quiz"})).json()
    token = await share(ada, made["id"])
    shown = (await ok(ada.post("/api/forms/show", json={"token": token}))).json()
    assert "correct" not in shown["design"]["pages"][0]["questions"][1]
    columns = await columns_by_title(app, made["table_id"])
    paris = next(
        choice["id"]
        for choice in columns["What is the capital of France?"].options["choices"]
        if choice["name"] == "Paris"
    )
    four = next(
        choice["id"]
        for choice in columns["What is 2 + 2?"].options["choices"]
        if choice["name"] == "4"
    )
    sent = await answer(
        ada,
        token,
        {
            str(columns["What is the capital of France?"].id): paris,
            str(columns["What is 2 + 2?"].id): four,
        },
    )
    assert sent.status_code == 201, sent.text
    body = sent.json()
    assert body["score"] == 2 and body["out_of"] == 3
    assert body["right"] == {"capital": "Paris", "sum": "4", "water": "Yes"}


async def test_a_quiz_without_shown_answers_gives_only_the_score(join: Join, app: FastAPI) -> None:
    ada, team = await setup(join)
    made = (await make(ada, team, {"design": quiz_design(quiz_answers=False)})).json()
    token = await share(ada, made["id"])
    columns = await columns_by_title(app, made["table_id"])
    wrong = next(
        choice["id"]
        for choice in columns["Capital?"].options["choices"]
        if choice["name"] == "Lyon"
    )
    body = (
        await answer(
            ada, token, {str(columns["Capital?"].id): wrong, str(columns["Note"].id): "hi"}
        )
    ).json()
    assert body == {"thanks": THANKS, "score": 0, "out_of": 2}


async def test_a_form_that_is_not_a_quiz_has_no_score(join: Join, app: FastAPI) -> None:
    ada, team = await setup(join)
    made = (await make(ada, team, {"template": "contact"})).json()
    token = await share(ada, made["id"])
    columns = await columns_by_title(app, made["table_id"])
    sent = await answer(
        ada,
        token,
        {
            str(columns["Your name"].id): "Ada",
            str(columns["Your email"].id): "ada@example.com",
            str(columns["Message"].id): "Hi",
        },
    )
    assert sent.status_code == 201
    assert set(sent.json()) == {"thanks"}


async def test_the_event_template_asks_the_guests_only_when_coming(
    join: Join, app: FastAPI
) -> None:
    ada, team = await setup(join)
    made = (await make(ada, team, {"template": "event"})).json()
    token = await share(ada, made["id"])
    columns = await columns_by_title(app, made["table_id"])
    not_coming = next(
        choice["id"]
        for choice in columns["Are you coming?"].options["choices"]
        if choice["name"] == "No"
    )
    sent = await answer(
        ada,
        token,
        {
            str(columns["Your name"].id): "Ada",
            str(columns["Your email"].id): "a@example.com",
            str(columns["Are you coming?"].id): not_coming,
            str(columns["How many people are coming with you?"].id): 3,
        },
    )
    assert sent.status_code == 201, sent.text
    async with app.state.sessions() as session:
        rows = (
            await session.scalars(
                select(__import__("app.models", fromlist=["TableRow"]).TableRow).where(
                    __import__("app.models", fromlist=["TableRow"]).TableRow.table_id
                    == UUID(made["table_id"])
                )
            )
        ).all()
    assert str(columns["How many people are coming with you?"].id) not in rows[0].cells


async def test_a_body_names_a_template_or_a_design_not_both(join: Join, app: FastAPI) -> None:
    ada, team = await setup(join)
    response = await make(
        ada, team, {"template": "quiz", "design": quiz_design(quiz_answers=False)}
    )
    assert response.status_code == 422
    assert "not both" in response.text
    missing = await make(ada, team, {"template": "nope"})
    assert missing.status_code == 422
    assert missing.json()["detail"] == "That template does not exist."


async def test_a_form_app_can_start_from_a_design_of_its_own(join: Join, app: FastAPI) -> None:
    ada, team = await setup(join)
    made = await make(ada, team, {"design": quiz_design(quiz_answers=True)})
    assert made.status_code == 201, made.text
    design = await stored_design(app, made.json()["id"])
    assert design["quiz_answers"] is True


async def test_a_design_of_its_own_is_checked_when_it_is_made(join: Join, app: FastAPI) -> None:
    ada, team = await setup(join)
    text_with_answer = quiz_design(quiz_answers=False)
    text_with_answer["pages"][0]["questions"][2]["correct"] = "Something"
    assert (await make(ada, team, {"design": text_with_answer})).status_code == 422
    answers_only = quiz_design(quiz_answers=True)
    answers_only["quiz"] = False
    response = await make(ada, team, {"design": answers_only})
    assert response.status_code == 422
    assert "Turn the quiz on" in response.text
    wrong_pick = quiz_design(quiz_answers=False)
    wrong_pick["pages"][0]["questions"][0]["correct"] = "Nice"
    response = await make(ada, team, {"design": wrong_pick})
    assert response.status_code == 422
    assert "Pick the right answer" in response.text


async def test_files_and_one_answer_an_email_need_their_features_when_a_form_is_made(
    join: Join, app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, team = await setup(join)
    with_file = {
        "pages": [{"key": "p", "questions": [{"key": "docs", "kind": "file", "label": "Docs"}]}]
    }
    response = await make(ada, team, {"design": with_file})
    assert response.status_code == 422
    assert response.json()["detail"] == "Files are off, so there are no file questions."
    use_rustfs(monkeypatch)
    settings.storage_provider = "rustfs"
    app.state.storage = FakeStorage()
    assert (await make(ada, team, {"design": with_file})).status_code == 201
    email_once = {
        "pages": [{"key": "p", "questions": [{"key": "mail", "kind": "email", "label": "Mail"}]}],
        "one_answer_an_email": True,
    }
    app.state.email = None
    response = await make(ada, team, {"design": email_once})
    assert response.status_code == 422
    assert "cannot take one answer an email" in response.json()["detail"]
