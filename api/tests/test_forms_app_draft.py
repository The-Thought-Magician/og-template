"""Describe a form: the model's draft comes back for the person to look at, names no id, and is not
made into a form app until the person makes it."""

import json
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import func, select
from test_ai_requests import Scripted
from test_teams import Join, add, make_team

from app.config import Settings
from app.forms_app.draft import PROMPT
from app.models import BookTable

DRAFT: dict[str, Any] = {
    "title": "Trip feedback",
    "design": {
        "pages": [
            {
                "key": "trip",
                "title": "",
                "text": "",
                "questions": [
                    {
                        "key": "mood",
                        "kind": "yes_no",
                        "label": "Did you enjoy it?",
                        "required": True,
                        "column": str(uuid4()),
                        "logic": [{"op": "is", "value": "No", "goto": "sorry"}],
                    }
                ],
            },
            {
                "key": "sorry",
                "title": "",
                "text": "",
                "questions": [
                    {
                        "key": "why",
                        "kind": "choice",
                        "label": "What went wrong?",
                        "choices": [{"id": str(uuid4()), "name": "Food", "colour": "red"}],
                        "show_when": {"question": "mood", "op": "is", "value": "No"},
                    }
                ],
            },
        ]
    },
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.forms_enabled = True
    settings.form_key = SecretStr("forms app test key")
    return settings


async def setup(join: Join) -> tuple[AsyncClient, str]:
    ada = await join("ada")
    return ada, await make_team(ada)


async def describe(client: AsyncClient, team: str, text: str = "A trip feedback form") -> Response:
    return await client.post(f"/api/teams/{team}/form-apps/describe", json={"text": text})


async def app_count(app: FastAPI) -> int:
    async with app.state.sessions() as session:
        return int(await session.scalar(select(func.count()).select_from(BookTable)) or 0)


async def test_a_draft_comes_back_without_any_id_and_is_not_made(join: Join, app: FastAPI) -> None:
    ada, team = await setup(join)
    app.state.writer = Scripted(json.dumps(DRAFT))
    response = await describe(ada, team)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["title"] == "Trip feedback"
    first, second = body["design"]["pages"]
    assert first["questions"][0]["column"] is None
    assert second["questions"][0]["choices"][0]["id"] is None
    assert second["questions"][0]["show_when"]["question"] == "mood"
    assert await app_count(app) == 0
    [prompt] = app.state.writer.prompts
    assert PROMPT in prompt.messages[0].content
    assert "A trip feedback form" in prompt.messages[0].content


async def test_a_draft_that_does_not_fit_is_asked_again_then_refused(
    join: Join, app: FastAPI
) -> None:
    ada, team = await setup(join)
    bad = json.dumps({"title": "x", "design": {"pages": []}})
    app.state.writer = Scripted(bad, bad)
    response = await describe(ada, team)
    assert response.status_code == 502
    assert len(app.state.writer.prompts) == 2


async def test_a_draft_asked_again_can_succeed(join: Join, app: FastAPI) -> None:
    ada, team = await setup(join)
    app.state.writer = Scripted("not json", json.dumps(DRAFT))
    response = await describe(ada, team)
    assert response.status_code == 201
    assert len(app.state.writer.prompts) == 2


async def test_a_draft_with_a_file_needs_files_to_be_on(join: Join, app: FastAPI) -> None:
    ada, team = await setup(join)
    with_file = json.loads(json.dumps(DRAFT))
    with_file["design"]["pages"][0]["questions"].append(
        {"key": "docs", "kind": "file", "label": "Docs"}
    )
    app.state.writer = Scripted(json.dumps(with_file))
    response = await describe(ada, team)
    assert response.status_code == 422
    assert response.json()["detail"] == "Files are off, so there are no file questions."


async def test_describing_takes_a_member_and_needs_ai_on_and_a_short_text(
    join: Join, app: FastAPI
) -> None:
    ada, team = await setup(join)
    bob = await join("bob")
    await add(app, team, "bob", "viewer")
    assert (await describe(bob, team)).status_code == 403
    eve = await join("eve")
    assert (await describe(eve, team)).status_code == 404
    assert (await describe(ada, team, "  ")).status_code == 422
    assert (await describe(ada, team, "x" * 2001)).status_code == 422
    app.state.writer = None
    assert (await describe(ada, team)).status_code == 404
    assert (await describe(ada, team)).json()["detail"] == "AI is not set up here."
