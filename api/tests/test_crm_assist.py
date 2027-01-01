"""What the AI does in a CRM: suggestions from a pasted text, and a briefing before a call. Every
answer is checked, nothing is saved by the model, and the owner's switch decides what it reads."""

import json
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from test_ai_requests import Scripted
from test_crm_books import crm_with_roles
from test_crm_timeline import add_row, note
from test_tables_books import shown
from test_teams import Join, add

from app.config import Settings

SUGGESTION: dict[str, Any] = {
    "people": [{"name": "Ana Ruiz", "email": "ana@example.com", "phone": None, "company": "Acme"}],
    "company": {"name": "Acme", "site": None},
    "task": {"text": "Send the quote", "day": "2027-01-05"},
    "stage": "Talking",
}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.crm_enabled = True
    return settings


async def switch(client: AsyncClient, team: str, on: bool) -> None:
    response = await client.post(f"/api/teams/{team}/ai-reads-rows", json={"on": on})
    assert response.status_code == 204


async def test_a_pasted_text_becomes_suggestions_and_nothing_is_saved(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    app.state.writer = Scripted(json.dumps(SUGGESTION))
    before = await shown(ada, crm["book_id"])
    response = await ada.post(
        f"/api/crm/{crm['id']}/suggest", json={"text": "Ana Ruiz, Acme. Pilot next month."}
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "people": [
            {"name": "Ana Ruiz", "email": "ana@example.com", "phone": None, "company": "Acme"}
        ],
        "company": {"name": "Acme", "site": None},
        "task": {"text": "Send the quote", "day": "2027-01-05"},
        "stage": "Talking",
    }
    [prompt] = app.state.writer.prompts
    assert '<content label="text">' in prompt.messages[0].content
    assert await shown(ada, crm["book_id"]) == before


async def test_a_suggestion_is_checked_and_asked_again_once(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    wrong = json.dumps({**SUGGESTION, "stage": "Maybe"})
    app.state.writer = Scripted(wrong, json.dumps(SUGGESTION))
    response = await ada.post(f"/api/crm/{crm['id']}/suggest", json={"text": "Hi"})
    assert response.status_code == 200
    assert response.json()["stage"] == "Talking"
    assert len(app.state.writer.prompts) == 2


async def test_a_suggestion_that_never_fits_is_refused(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    wrong = json.dumps({**SUGGESTION, "stage": "Maybe"})
    app.state.writer = Scripted(wrong, wrong)
    response = await ada.post(f"/api/crm/{crm['id']}/suggest", json={"text": "Hi"})
    assert response.status_code == 502


async def test_suggestions_need_a_member_text_and_ai(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    app.state.writer = Scripted(json.dumps(SUGGESTION))
    assert (await ada.post(f"/api/crm/{crm['id']}/suggest", json={"text": ""})).status_code == 422
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    assert (await vic.post(f"/api/crm/{crm['id']}/suggest", json={"text": "Hi"})).status_code == 403
    outsider = await join("oli")
    assert (
        await outsider.post(f"/api/crm/{crm['id']}/suggest", json={"text": "Hi"})
    ).status_code == 404
    app.state.writer = None
    assert (await ada.post(f"/api/crm/{crm['id']}/suggest", json={"text": "Hi"})).status_code == 404


async def test_a_briefing_sums_up_the_timeline_when_the_owner_lets_rows_go_to_the_ai(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    await note(ada, crm["id"], ana, "Wants a demo on Friday")
    url = f"/api/crm/{crm['id']}/rows/{ana}/briefing"
    await switch(ada, team, False)
    refused = await ada.post(url)
    assert refused.status_code == 403
    assert refused.json() == {"detail": "The team's owner has not let the AI read its rows."}
    await switch(ada, team, True)
    app.state.writer = Scripted(json.dumps({"summary": "Ana wants a demo."}))
    response = await ada.post(url)
    assert response.status_code == 200
    assert response.json() == {"summary": "Ana wants a demo."}
    [prompt] = app.state.writer.prompts
    assert '<content label="timeline">' in prompt.messages[0].content
    assert "Wants a demo on Friday" in prompt.messages[0].content


async def test_a_briefing_of_a_row_with_nothing_written_is_not_sent_to_the_model(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    await switch(ada, team, True)
    app.state.writer = Scripted()
    response = await ada.post(f"/api/crm/{crm['id']}/rows/{ana}/briefing")
    assert response.json() == {"summary": "Nothing is written on this yet."}
    assert app.state.writer.prompts == []


async def test_a_briefing_takes_the_rows_it_links_to_and_names_them(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    deal = await add_row(app, ada, crm["roles"]["deals"], "Title", "Pilot")
    await ada.post(
        f"/api/tables/{crm['roles']['deals']}/rows/change",
        json={"rows": [{"id": deal, "cells": {crm["roles"]["deals.people"]: [ana]}}]},
    )
    await note(ada, crm["id"], deal, "Budget is set")
    await switch(ada, team, True)
    app.state.writer = Scripted(json.dumps({"summary": "Ana has a budget."}))
    response = await ada.post(f"/api/crm/{crm['id']}/rows/{ana}/briefing")
    assert response.json() == {"summary": "Ana has a budget."}
    [prompt] = app.state.writer.prompts
    assert "Pilot note: Budget is set" in prompt.messages[0].content


async def test_a_briefing_is_for_a_row_of_this_crm(join: Join, app: FastAPI) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    await switch(ada, team, True)
    response = await ada.post(f"/api/crm/{crm['id']}/rows/{uuid4()}/briefing")
    assert response.status_code == 422


async def test_a_briefing_sends_at_most_the_newest_60000_characters_of_the_timeline(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    ana = await add_row(app, ada, crm["roles"]["people"], "Name", "Ana")
    await note(ada, crm["id"], ana, "OLDEST " + "x" * 19_990)
    for _ in range(3):
        await note(ada, crm["id"], ana, "y" * 19_990)
    await note(ada, crm["id"], ana, "NEWEST " + "z" * 19_990)
    await switch(ada, team, True)
    app.state.writer = Scripted(json.dumps({"summary": "Ana."}))
    assert (await ada.post(f"/api/crm/{crm['id']}/rows/{ana}/briefing")).status_code == 200
    [prompt] = app.state.writer.prompts
    content = prompt.messages[0].content
    sent = content.split('<content label="timeline">')[1].split("</content>")[0]
    assert len(sent) <= 60_000
    assert "NEWEST" in sent
    assert "OLDEST" not in sent
