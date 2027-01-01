"""How far visitors get in a form app, counted a day at a time with no visitor kept, and the results
a team reads: the counts, the days, and each question's counts from the summary code."""

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import select, update
from test_files import FakeStorage, use_rustfs
from test_tables_books import first_table, make_book, ok
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import FormCount, TableColumn, TableForm
from app.usage import today


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.forms_enabled = True
    settings.form_key = SecretStr("forms app test key")
    return settings


def design_of(*questions: dict[str, Any]) -> dict[str, Any]:
    return {"pages": [{"key": "first", "questions": list(questions)}]}


async def setup(join: Join, app: FastAPI) -> tuple[AsyncClient, str, str, str]:
    ada = await join("ada")
    team = await make_team(ada)
    made = (await ok(ada.post(f"/api/teams/{team}/form-apps", json={"title": "Survey"}))).json()
    return ada, team, made["id"], made["table_id"]


async def token_of(client: AsyncClient, app_id: str) -> str:
    link = (await ok(client.post(f"/api/forms/{app_id}/share"))).json()["link"]
    return str(link.split("#token=")[1])


async def progress(
    client: AsyncClient, token: str, event: str, question: str | None = None
) -> Response:
    body: dict[str, object] = {"token": token, "event": event}
    if question is not None:
        body["question"] = question
    return await client.post("/api/forms/progress", json=body)


async def columns_by_title(app: FastAPI, table: str) -> dict[str, TableColumn]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(TableColumn).where(TableColumn.table_id == UUID(table))
        )
        return {column.title: column for column in found}


async def results(client: AsyncClient, app_id: str) -> dict[str, Any]:
    return (await ok(client.get(f"/api/form-apps/{app_id}/results"))).json()


async def test_visitors_starts_finishes_and_leavings_are_counted_a_day(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, _ = await setup(join, app)
    await ok(
        ada.post(
            f"/api/form-apps/{made}/design",
            json={
                "design": design_of(
                    {"key": "name", "kind": "text", "label": "Name2"},
                    {"key": "mood", "kind": "text", "label": "Mood"},
                )
            },
        )
    )
    token = await token_of(ada, made)
    assert (await progress(ada, token, "start")).status_code == 204
    assert (await progress(ada, token, "start")).status_code == 204
    assert (await progress(ada, token, "left", "name")).status_code == 204
    assert (await progress(ada, token, "finish")).status_code == 204
    shown = await results(ada, made)
    assert shown["counts"] == {"started": 1, "finished": 1, "answers": 0, "left": {"name": 1}}
    [day] = shown["days"]
    assert day["day"] == today().isoformat()
    assert day["started"] == 1 and day["finished"] == 1 and day["left"] == {"name": 1}


async def test_a_visitor_counts_are_refused_when_they_do_not_fit(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join, app)
    await ok(
        ada.post(
            f"/api/form-apps/{made}/design",
            json={"design": design_of({"key": "name", "kind": "text", "label": "Name2"})},
        )
    )
    token = await token_of(ada, made)
    assert (await progress(ada, token, "left")).status_code == 422
    assert (await progress(ada, token, "start", "name")).status_code == 422
    response = await progress(ada, token, "left", "nowhere")
    assert response.status_code == 422
    assert response.json()["detail"] == "Pick a question of this form."
    assert (await progress(ada, token, "jump")).status_code == 422
    assert (await progress(ada, "not-a-link", "start")).status_code == 404
    assert (await progress(ada, "not-a-link", "start")).headers["Cache-Control"] == "no-store"


async def test_a_plain_form_does_not_count_progress(join: Join, app: FastAPI) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    columns = await columns_by_title(app, table)
    plain = await ok(
        ada.post(
            f"/api/tables/{table}/forms",
            json={
                "title": "Plain",
                "fields": [{"column": str(columns["Name"].id), "label": "Name"}],
            },
        )
    )
    token = await token_of(ada, plain.json()["id"])
    assert (await progress(ada, token, "start")).status_code == 404


async def test_the_results_are_for_the_team_and_count_each_question(
    join: Join, app: FastAPI
) -> None:
    ada, team, made, table = await setup(join, app)
    bob = await join("bob")
    await add(app, team, "bob", "viewer")
    design = design_of(
        {"key": "mood", "kind": "yes_no", "label": "Happy?", "required": True},
        {"key": "score", "kind": "scale", "label": "Score"},
        {
            "key": "rate",
            "kind": "matrix",
            "label": "Rate",
            "choices": [{"name": "Good", "colour": "green"}],
            "rows": [{"label": "Speed"}, {"label": "Price"}],
        },
        {"key": "about", "kind": "section", "label": "About"},
    )
    await ok(ada.post(f"/api/form-apps/{made}/design", json={"design": design}))
    token = await token_of(ada, made)
    columns = await columns_by_title(app, table)
    yes = str(columns["Happy?"].options["choices"][0]["id"])
    for score in (7, 7, 3):
        sent = await ada.post(
            "/api/forms/send",
            json={
                "token": token,
                "cells": {str(columns["Happy?"].id): yes, str(columns["Score"].id): score},
            },
        )
        assert sent.status_code == 201, sent.text
    shown = await results(bob, made)
    assert [item["label"] for item in shown["questions"]] == [
        "Happy?",
        "Score",
        "Rate: Speed",
        "Rate: Price",
    ]
    happy = shown["questions"][0]
    assert happy["answered"] == 3 and happy["kind"] == "yes_no"
    assert sum(group["count"] for group in happy["groups"]) == 3
    score = shown["questions"][1]
    assert score["answered"] == 3
    assert sorted(group["count"] for group in score["groups"] if group["key"] is not None) == [1, 2]
    assert shown["questions"][2]["answered"] == 0
    assert (await bob.get(f"/api/form-apps/{made}/results")).status_code == 200
    stranger = await join("eve")
    assert (await stranger.get(f"/api/form-apps/{made}/results")).status_code == 404


async def test_results_count_days_and_leave_out_the_old_ones(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join, app)
    old = today() - timedelta(days=120)
    recent = today() - timedelta(days=1)
    async with app.state.sessions.begin() as session:
        session.add_all(
            [
                FormCount(form_id=UUID(made), day=old, event="start", question="", count=4),
                FormCount(form_id=UUID(made), day=recent, event="finish", question="", count=2),
                FormCount(form_id=UUID(made), day=recent, event="left", question="name", count=1),
            ]
        )
    shown = await results(ada, made)
    assert shown["counts"]["started"] == 4
    assert shown["counts"]["finished"] == 2
    assert shown["counts"]["left"] == {"name": 1}
    [only] = shown["days"]
    assert only["day"] == recent.isoformat()
    assert only["left"] == {"name": 1}
    assert only["started"] == 0
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(TableForm).where(TableForm.id == UUID(made)).values(open=False)
        )
    assert (await results(ada, made))["counts"]["finished"] == 2


async def test_a_results_route_for_a_plain_form_or_a_stranger_is_not_found(
    join: Join, app: FastAPI
) -> None:
    ada, team, made, table = await setup(join, app)
    columns = await columns_by_title(app, table)
    plain = await ok(
        ada.post(
            f"/api/tables/{table}/forms",
            json={
                "title": "Plain",
                "fields": [{"column": str(columns["Answer"].id), "label": "Name"}],
            },
        )
    )
    assert (await ada.get(f"/api/form-apps/{plain.json()['id']}/results")).status_code == 404


async def test_a_file_question_has_its_count_and_no_groups(
    join: Join, app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_rustfs(monkeypatch)
    settings.storage_provider = "rustfs"
    app.state.storage = FakeStorage()
    ada, _, made, _ = await setup(join, app)
    design = design_of(
        {"key": "docs", "kind": "file", "label": "Docs"},
        {"key": "name", "kind": "text", "label": "Name2"},
    )
    await ok(ada.post(f"/api/form-apps/{made}/design", json={"design": design}))
    shown = await results(ada, made)
    assert [(item["label"], item["answered"], item["groups"]) for item in shown["questions"]] == [
        ("Docs", 0, []),
        ("Name2", 0, []),
    ]


async def test_results_work_for_every_kind_of_question(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join, app)
    two = [{"name": "One", "colour": "green"}, {"name": "Two", "colour": "blue"}]
    plain = ["text", "long_text", "url", "email", "phone", "number", "checkbox", "date"]
    kinds = [*plain, "rating", "yes_no", "scale", "choice", "choices", "ranking"]
    questions = [
        {
            "key": kind.replace("_", "-"),
            "kind": kind,
            "label": kind,
            **({"choices": two} if kind in ("choice", "choices", "ranking") else {}),
        }
        for kind in kinds
    ]
    design = {"design": design_of(*questions)}
    await ok(ada.post(f"/api/form-apps/{made}/design", json=design))
    columns = await columns_by_title(app, table)

    def picks(kind: str) -> list[str]:
        return [str(choice["id"]) for choice in columns[kind].options["choices"]]

    values: dict[str, Any] = {
        "text": "Ada",
        "long_text": "A long story",
        "url": "https://a.example",
        "email": "ada@example.com",
        "phone": "+91 98450 00000",
        "number": 4,
        "checkbox": True,
        "date": "2027-01-01",
        "rating": 5,
        "yes_no": picks("yes_no")[0],
        "scale": 9,
        "choice": picks("choice")[0],
        "choices": picks("choices"),
        "ranking": picks("ranking"),
    }
    token = await token_of(ada, made)
    cells = {str(columns[kind].id): value for kind, value in values.items()}
    sent = await ada.post("/api/forms/send", json={"token": token, "cells": cells})
    assert sent.status_code == 201, sent.text
    shown = {item["kind"]: item for item in (await results(ada, made))["questions"]}
    assert {kind: item["answered"] for kind, item in shown.items()} == dict.fromkeys(kinds, 1)
    assert [kind for kind in kinds if shown[kind]["groups"] == []] == plain[:5]
    assert shown["date"]["groups"][0]["key"] == "2027-01-01"


async def test_only_an_answer_counts_as_an_answer(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join, app)
    async with app.state.sessions.begin() as session:
        session.add_all(
            [
                FormCount(form_id=UUID(made), day=today(), event="confirm", question="", count=5),
                FormCount(form_id=UUID(made), day=today(), event="answer", question="", count=1),
            ]
        )
    shown = await results(ada, made)
    assert shown["counts"]["answers"] == 1
    [day] = shown["days"]
    assert day["answers"] == 1


async def test_results_name_a_question_by_its_present_label(join: Join, app: FastAPI) -> None:
    ada, _, made, table = await setup(join, app)
    first = {"key": "mood", "kind": "text", "label": "Mood"}
    await ok(ada.post(f"/api/form-apps/{made}/design", json={"design": design_of(first)}))
    renamed = {**first, "label": "How are you?"}
    await ok(ada.post(f"/api/form-apps/{made}/design", json={"design": design_of(renamed)}))
    columns = await columns_by_title(app, table)
    assert "Mood" in columns
    shown = await results(ada, made)
    assert [item["label"] for item in shown["questions"]] == ["How are you?"]


async def test_progress_counts_one_start_and_one_finish_a_minute_and_fifty_lefts(
    join: Join, app: FastAPI
) -> None:
    ada, _, made, _ = await setup(join, app)
    await ok(
        ada.post(
            f"/api/form-apps/{made}/design",
            json={"design": design_of({"key": "name", "kind": "text", "label": "Name2"})},
        )
    )
    token = await token_of(ada, made)
    assert (await progress(ada, token, "start")).status_code == 204
    assert (await progress(ada, token, "start")).status_code == 204
    assert (await progress(ada, token, "finish")).status_code == 204
    assert (await progress(ada, token, "finish")).status_code == 204
    for _ in range(51):
        assert (await progress(ada, token, "left", "name")).status_code == 204
    shown = await results(ada, made)
    assert shown["counts"] == {"started": 1, "finished": 1, "answers": 0, "left": {"name": 50}}
    keys = set(app.state.progress_limit["start"].times)
    assert keys and all("127.0.0.1" not in key for key in keys)


async def test_each_address_has_its_own_progress_counts(join: Join, app: FastAPI) -> None:
    ada, _, made, _ = await setup(join, app)
    await ok(
        ada.post(
            f"/api/form-apps/{made}/design",
            json={"design": design_of({"key": "name", "kind": "text", "label": "Name2"})},
        )
    )
    token = await token_of(ada, made)
    assert (await progress(ada, token, "start")).status_code == 204
    other = AsyncClient(
        transport=ASGITransport(app=app, client=("203.0.113.9", 1234)),
        base_url="http://test",
    )
    assert (await progress(other, token, "start")).status_code == 204
    assert (await results(ada, made))["counts"]["started"] == 2
