"""Logic in a form app: show rules and logic rules are checked when saved, a visitor reaches only
the questions the answers lead to, and a hidden question's answer is dropped, never missed."""

from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import select
from test_tables_books import ok
from test_teams import Join, make_team

from app.config import Settings
from app.forms_app.answer import checked_answers
from app.forms_app.logic import holds, normal, reached_keys
from app.models import TableColumn, TableForm, TableRow
from app.tables.kinds import Scope


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.forms_enabled = True
    settings.form_key = SecretStr("forms app test key")
    return settings


def page(key: str, *questions: dict[str, Any]) -> dict[str, Any]:
    return {"key": key, "questions": list(questions)}


def question(key: str, kind: str, label: str, **extra: object) -> dict[str, Any]:
    return {"key": key, "kind": kind, "label": label, **extra}


def route_design() -> dict[str, Any]:
    """Happy? Yes leads to Why. No leads to What went wrong, and a score below 5 ends the form.
    The note shows only for a score above 7."""
    return {
        "pages": [
            page(
                "start",
                question(
                    "happy",
                    "yes_no",
                    "Happy?",
                    required=True,
                    logic=[{"op": "is", "value": "No", "goto": "sorry"}],
                ),
            ),
            page(
                "yes",
                question(
                    "why",
                    "text",
                    "Why happy?",
                    required=True,
                    show_when={"question": "happy", "op": "is", "value": "Yes"},
                ),
            ),
            page(
                "sorry",
                question(
                    "wrong",
                    "text",
                    "What went wrong?",
                    required=True,
                    show_when={"question": "happy", "op": "is", "value": "No"},
                ),
                question(
                    "score",
                    "scale",
                    "Score",
                    logic=[{"op": "less", "value": 5, "goto": "end"}],
                ),
            ),
            page(
                "tail",
                question(
                    "note",
                    "text",
                    "Note",
                    show_when={"question": "score", "op": "more", "value": 7},
                ),
            ),
        ]
    }


def design_with(*questions: dict[str, Any]) -> dict[str, Any]:
    return {"pages": [page("first", *questions)]}


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str]:
    ada = await join("ada")
    team = await make_team(ada)
    made = (await ok(ada.post(f"/api/teams/{team}/form-apps", json={"title": "Survey"}))).json()
    return ada, team, made["id"], made["table_id"]


async def change(client: AsyncClient, app_id: str, design: dict[str, Any]) -> Response:
    return await client.post(f"/api/form-apps/{app_id}/design", json={"design": design})


async def save(client: AsyncClient, app_id: str, design: dict[str, Any]) -> None:
    await ok(change(client, app_id, design))


async def columns_by_title(app: FastAPI, table: str) -> dict[str, TableColumn]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(TableColumn).where(TableColumn.table_id == UUID(table))
        )
        return {column.title: column for column in found}


async def token_of(client: AsyncClient, app_id: str) -> str:
    link = (await ok(client.post(f"/api/forms/{app_id}/share"))).json()["link"]
    return str(link.split("#token=")[1])


async def stored_rows(app: FastAPI, table: str) -> list[dict[str, Any]]:
    async with app.state.sessions() as session:
        rows = await session.scalars(select(TableRow).where(TableRow.table_id == UUID(table)))
        return [row.cells for row in rows]


def choice_id(columns: dict[str, TableColumn], title: str, name: str) -> str:
    choices = columns[title].options["choices"]
    return next(str(choice["id"]) for choice in choices if choice["name"] == name)


async def send(client: AsyncClient, token: str, cells: dict[str, object]) -> Response:
    return await client.post("/api/forms/send", json={"token": token, "cells": cells})


@pytest.mark.parametrize(
    ("design", "detail"),
    [
        (
            {
                "pages": [
                    page(
                        "a",
                        question(
                            "x",
                            "text",
                            "X",
                            show_when={"question": "later", "op": "is", "value": "y"},
                        ),
                    ),
                    page("b", question("later", "text", "Later")),
                ]
            },
            "A question can only show when a question before it says so.",
        ),
        (
            {
                "pages": [
                    page("a", question("t", "text", "T")),
                    page(
                        "b",
                        question(
                            "x", "text", "X", show_when={"question": "t", "op": "more", "value": 2}
                        ),
                    ),
                ]
            },
            "Pick a rule that fits this question",
        ),
        (
            {
                "pages": [
                    page("a", question("h", "yes_no", "H")),
                    page(
                        "b",
                        question(
                            "x",
                            "text",
                            "X",
                            show_when={"question": "h", "op": "is", "value": "Maybe"},
                        ),
                    ),
                ]
            },
            "Give a value that fits this question",
        ),
        (
            {
                "pages": [
                    page("a", question("c", "checkbox", "C")),
                    page(
                        "b",
                        question(
                            "x",
                            "text",
                            "X",
                            show_when={"question": "c", "op": "is", "value": "yes"},
                        ),
                    ),
                ]
            },
            "Give a value that fits this question",
        ),
        (
            {
                "pages": [
                    page(
                        "a",
                        question(
                            "d",
                            "date",
                            "D",
                            logic=[{"op": "is", "value": "2027-01-01", "goto": "b"}],
                        ),
                    ),
                    page("b", question("x", "text", "X")),
                ]
            },
            "Only a question with one answer can have rules.",
        ),
        (
            {
                "pages": [
                    page(
                        "a",
                        question(
                            "s", "scale", "S", logic=[{"op": "more", "value": "abc", "goto": "b"}]
                        ),
                    ),
                    page("b", question("x", "text", "X")),
                ]
            },
            "Give a value that fits this question",
        ),
        (
            {
                "pages": [
                    page(
                        "a",
                        question(
                            "s", "scale", "S", logic=[{"op": "more", "value": True, "goto": "b"}]
                        ),
                    ),
                    page("b", question("x", "text", "X")),
                ]
            },
            "Give a value that fits this question",
        ),
        (
            {
                "pages": [
                    page(
                        "a",
                        question(
                            "t", "text", "T", logic=[{"op": "contains", "value": 4, "goto": "b"}]
                        ),
                    ),
                    page("b", question("x", "text", "X")),
                ]
            },
            "Give a value that fits this question",
        ),
        (
            {
                "pages": [
                    page(
                        "a",
                        question("t", "text", "T", logic=[{"op": "is", "value": "x", "goto": "a"}]),
                    )
                ]
            },
            "Go to a later page",
        ),
        (
            {
                "pages": [
                    page(
                        "a",
                        question(
                            "t", "text", "T", logic=[{"op": "is", "value": "x", "goto": "nowhere"}]
                        ),
                    )
                ]
            },
            "Go to a later page",
        ),
        ({"pages": [page("end", question("t", "text", "T"))]}, "cannot be called"),
    ],
)
async def test_a_rule_that_cannot_hold_is_refused_when_saved(
    join: Join, app: FastAPI, design: dict[str, Any], detail: str
) -> None:
    ada, _, made, _ = await setup(join, app)
    response = await change(ada, made, design)
    assert response.status_code == 422, response.text
    assert detail in response.text


async def test_a_valid_design_with_rules_is_saved_and_shown(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join, app)
    await save(ada, made, route_design())
    shown = (await ok(ada.get(f"/api/form-apps/{made}"))).json()["design"]
    questions = [item for page_ in shown["pages"] for item in page_["questions"]]
    assert questions[0]["logic"] == [{"op": "is", "value": "No", "goto": "sorry"}]
    assert questions[1]["show_when"] == {"question": "happy", "op": "is", "value": "Yes"}


async def test_a_yes_visitor_reaches_why_and_the_note_for_a_high_score(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join, app)
    await save(ada, made, route_design())
    token = await token_of(ada, made)
    columns = await columns_by_title(app, table)
    ids = {title: str(column.id) for title, column in columns.items()}
    yes = choice_id(columns, "Happy?", "Yes")
    sent = await send(
        ada,
        token,
        {
            ids["Happy?"]: yes,
            ids["Why happy?"]: "Friends",
            ids["What went wrong?"]: "dropped",
            ids["Score"]: 8,
            ids["Note"]: "kept",
        },
    )
    assert sent.status_code == 201, sent.text
    assert await stored_rows(app, table) == [
        {
            ids["Happy?"]: yes,
            ids["Why happy?"]: "Friends",
            ids["Score"]: "8",
            ids["Note"]: "kept",
            ids["Answer"]: "Friends",
        }
    ]


async def test_a_yes_visitor_with_a_middle_score_does_not_reach_the_note(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join, app)
    await save(ada, made, route_design())
    token = await token_of(ada, made)
    columns = await columns_by_title(app, table)
    ids = {title: str(column.id) for title, column in columns.items()}
    yes = choice_id(columns, "Happy?", "Yes")
    sent = await send(
        ada,
        token,
        {ids["Happy?"]: yes, ids["Why happy?"]: "Friends", ids["Note"]: "dropped", ids["Score"]: 6},
    )
    assert sent.status_code == 201, sent.text
    assert await stored_rows(app, table) == [
        {
            ids["Happy?"]: yes,
            ids["Why happy?"]: "Friends",
            ids["Score"]: "6",
            ids["Answer"]: "Friends",
        }
    ]


async def test_a_no_visitor_skips_the_yes_question_and_a_low_score_ends_the_form(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join, app)
    await save(ada, made, route_design())
    token = await token_of(ada, made)
    columns = await columns_by_title(app, table)
    ids = {title: str(column.id) for title, column in columns.items()}
    no = choice_id(columns, "Happy?", "No")
    sent = await send(
        ada,
        token,
        {
            ids["Happy?"]: no,
            ids["Why happy?"]: "dropped",
            ids["What went wrong?"]: "Slow",
            ids["Score"]: 3,
            ids["Note"]: "dropped",
        },
    )
    assert sent.status_code == 201, sent.text
    assert await stored_rows(app, table) == [
        {
            ids["Happy?"]: no,
            ids["What went wrong?"]: "Slow",
            ids["Score"]: "3",
            ids["Answer"]: "Slow",
        }
    ]


async def test_a_required_question_that_is_reached_is_still_asked(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join, app)
    await save(ada, made, route_design())
    token = await token_of(ada, made)
    columns = await columns_by_title(app, table)
    no = choice_id(columns, "Happy?", "No")
    missing = await send(ada, token, {str(columns["Happy?"].id): no})
    assert missing.status_code == 422
    assert missing.json()["detail"] == "What went wrong? is required."


async def test_a_required_question_that_is_hidden_is_not_missed(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join, app)
    await save(ada, made, route_design())
    token = await token_of(ada, made)
    columns = await columns_by_title(app, table)
    yes = choice_id(columns, "Happy?", "Yes")
    sent = await send(
        ada, token, {str(columns["Happy?"].id): yes, str(columns["Why happy?"].id): "Friends"}
    )
    assert sent.status_code == 201, sent.text


async def test_an_answer_to_a_question_not_reached_is_dropped(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join, app)
    await save(ada, made, route_design())
    columns = await columns_by_title(app, table)
    async with app.state.sessions() as session:
        design = (await session.get(TableForm, UUID(made))).design
        kept, _ = await checked_answers(
            session,
            design,
            UUID(table),
            {
                str(columns["Happy?"].id): choice_id(columns, "Happy?", "No"),
                str(columns["What went wrong?"].id): "Slow",
                str(columns["Why happy?"].id): "dropped",
            },
            Scope(session, UUID(int=0)),
        )
    assert str(columns["Why happy?"].id) not in kept


def test_a_choice_id_and_a_number_are_read_as_the_rules_see_them() -> None:
    ids = {"a"}
    assert normal("checkbox", True, set()) is True
    assert normal("checkbox", None, set()) is False
    assert normal("choice", None, ids) is None
    assert normal("choice", "a", ids) == "a"
    assert normal("choice", "zz", ids) is None
    assert normal("choices", "a", ids) == []
    assert normal("choices", ["a", "zz"], ids) == ["a"]
    assert normal("scale", "7", set()) == Decimal("7")
    assert normal("scale", "soon", set()) is None
    assert normal("text", 12, set()) == "12"


def test_a_rule_holds_for_the_answers_it_names() -> None:
    assert holds("checkbox", "is", True, True) is True
    assert holds("checkbox", "is", False, True) is False
    assert holds("text", "is", "Ada", None) is False
    assert holds("choice", "is", "Yes", "Yes") is True
    assert holds("choice", "is_not", "Yes", None) is True
    assert holds("text", "is", "ADA", "ada") is True
    assert holds("scale", "is", 7, Decimal("7")) is True
    assert holds("choices", "contains", "Fast", ["Fast", "Cheap"]) is True
    assert holds("choices", "contains", "Slow", []) is False
    assert holds("text", "contains", "ell", "Hello") is True
    assert holds("text", "contains", "x", None) is False
    assert holds("scale", "more", 5, Decimal("6")) is True
    assert holds("scale", "less", 5, Decimal("6")) is False
    assert holds("scale", "more", 5, None) is False
    assert holds("text", "more", 5, "six") is False


def test_a_question_whose_source_is_not_reached_is_hidden() -> None:
    hidden = question(
        "hidden",
        "text",
        "Hidden",
        column="c1",
        logic=[],
        show_when={"question": "never", "op": "is", "value": "x"},
    )
    asked = question("asked", "text", "Asked", column="c2", logic=[], show_when=None)
    stored = {"pages": [page("a", hidden), page("b", asked)]}
    assert reached_keys(stored, {}, {"c1": set(), "c2": set()}) == {"asked"}


def test_a_walk_jumps_forward_and_ends_on_the_end() -> None:
    go = question(
        "go",
        "choice",
        "Go",
        column="c1",
        show_when=None,
        logic=[{"op": "is", "value": "y", "goto": "c"}],
    )
    skipped = question("skipped", "text", "Skipped", column="c2", show_when=None, logic=[])
    kept = question(
        "kept",
        "text",
        "Kept",
        column="c3",
        show_when=None,
        logic=[{"op": "is", "value": "x", "goto": "end"}],
    )
    after = question("after", "text", "After", column="c4", show_when=None, logic=[])
    stored = {"pages": [page("a", go), page("b", skipped), page("c", kept), page("d", after)]}
    names = {"c1": {"y"}, "c2": set(), "c3": set(), "c4": set()}
    assert reached_keys(stored, {"c1": "y"}, names) == {"go", "kept", "after"}
    assert reached_keys(stored, {"c3": "x"}, names) == {"go", "skipped", "kept"}
    assert reached_keys(stored, {"c1": "y", "c3": "x"}, names) == {"go", "kept"}


def test_a_jump_past_the_last_page_ends_the_form() -> None:
    go = question(
        "go",
        "text",
        "Go",
        column="c1",
        show_when=None,
        logic=[{"op": "is", "value": "x", "goto": "z"}],
    )
    never = question("never", "text", "Never", column="c2", show_when=None, logic=[])
    stored = {"pages": [page("a", go), page("b", never), page("z")]}
    assert reached_keys(stored, {"c1": "x"}, {"c1": set(), "c2": set()}) == {"go"}


async def stored_design(app: FastAPI, app_id: str) -> dict[str, Any]:
    async with app.state.sessions() as session:
        form = await session.get(TableForm, UUID(app_id))
    assert form is not None
    return form.design


def colour_design(choices: list[dict[str, Any]], rule: str) -> dict[str, Any]:
    """A colour question, and a question after it that shows only when the colour is the rule's."""
    return {
        "pages": [
            page("first", question("colour", "choice", "Colour", choices=choices)),
            page(
                "second",
                question(
                    "why",
                    "text",
                    "Why",
                    show_when={"question": "colour", "op": "is", "value": rule},
                ),
            ),
        ]
    }


async def test_a_rule_names_its_choice_by_id_and_shows_the_word(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join, app)
    red = [{"name": "Red", "colour": "red"}, {"name": "Blue", "colour": "blue"}]
    await save(ada, made, colour_design(red, "Red"))
    columns = await columns_by_title(app, table)
    stored = await stored_design(app, made)
    assert stored["pages"][1]["questions"][0]["show_when"]["value"] == choice_id(
        columns, "Colour", "Red"
    )
    shown = (await ok(ada.get(f"/api/form-apps/{made}"))).json()["design"]
    assert shown["pages"][1]["questions"][0]["show_when"]["value"] == "Red"


async def test_a_renamed_choice_keeps_its_rules(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join, app)
    await save(ada, made, colour_design([{"name": "Red", "colour": "red"}], "Red"))
    red = choice_id(await columns_by_title(app, table), "Colour", "Red")
    renamed = [{"id": red, "name": "Crimson", "colour": "red"}]
    await save(ada, made, colour_design(renamed, "Red"))
    stored = await stored_design(app, made)
    assert stored["pages"][1]["questions"][0]["show_when"]["value"] == red
    shown = (await ok(ada.get(f"/api/form-apps/{made}"))).json()["design"]
    assert shown["pages"][1]["questions"][0]["show_when"]["value"] == "Crimson"


async def test_a_choice_a_rule_uses_cannot_be_removed(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join, app)
    await save(ada, made, colour_design([{"name": "Red", "colour": "red"}], "Red"))
    removed = colour_design([{"name": "Blue", "colour": "blue"}], "Red")
    response = await change(ada, made, removed)
    assert response.status_code == 422
    assert (
        response.json()["detail"]
        == 'The choice "Red" is used by a rule or a right answer of "Colour".'
    )


async def test_a_yes_no_question_keeps_its_choice_ids_when_saved_again(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, table = await setup(join, app)
    await save(ada, made, route_design())
    first = choice_id(await columns_by_title(app, table), "Happy?", "Yes")
    await save(ada, made, route_design())
    assert choice_id(await columns_by_title(app, table), "Happy?", "Yes") == first


async def test_a_right_answer_is_kept_by_id_and_cannot_be_removed(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join, app)
    choices = [{"name": "Paris", "colour": "red"}, {"name": "Rome", "colour": "blue"}]
    quiz = {
        "pages": [
            page(
                "first", question("capital", "choice", "Capital", choices=choices, correct="Paris")
            )
        ],
        "quiz": True,
    }
    await save(ada, made, quiz)
    paris = choice_id(await columns_by_title(app, table), "Capital", "Paris")
    stored = await stored_design(app, made)
    assert stored["pages"][0]["questions"][0]["correct"] == paris
    quiz["pages"][0]["questions"][0]["choices"] = [{"name": "Rome", "colour": "blue"}]
    response = await change(ada, made, quiz)
    assert response.status_code == 422
    assert (
        response.json()["detail"]
        == 'The choice "Paris" is used by a rule or a right answer of "Capital".'
    )
