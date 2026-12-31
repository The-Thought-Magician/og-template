"""Automations through the routes: making, reading, switching on, deleting, describing, the stop
link and the notes in the app. Each route is checked for every role it allows."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from test_ai_requests import Scripted
from test_boards import lists_of, make_board
from test_tables_books import column_named, first_table, make_book, ok
from test_teams import Join, add, make_team

from app.automations import saved
from app.automations.checks import NO_ROW_VALUES, PICK_TABLE, WRONG_BOARD, WRONG_STEP
from app.config import Settings
from app.models import Automation, AutomationRun, AutomationStop, Notice, User


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.boards_enabled = True
    settings.automations_enabled = True
    settings.ai_text_provider = "claude_cli"
    settings.claude_cli_owner_email = "owner@example.com"
    return settings


def row_made(table: str, steps: list[dict[str, Any]], title: str = "Welcome") -> dict[str, Any]:
    return {
        "title": title,
        "trigger": {"kind": "row_made", "table_id": table},
        "steps": steps,
    }


def change_name(column: str) -> dict[str, Any]:
    return {"kind": "change", "cells": {column: "Hi {Name}"}}


async def book_with_table(app: FastAPI, owner: AsyncClient) -> tuple[str, str, str]:
    team = await make_team(owner)
    book = await make_book(owner, team)
    table = await first_table(app, book)
    return team, book, table


async def make_one(client: AsyncClient, book: str, body: dict[str, Any]) -> dict[str, Any]:
    response = await client.post(f"/api/books/{book}/automations", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def test_a_member_makes_an_automation_turned_off_in_test_mode(
    app: FastAPI, join: Join
) -> None:
    owner = await join("ada")
    _, book, table = await book_with_table(app, owner)
    name = await column_named(app, table, "Name")
    made = await make_one(owner, book, row_made(table, [change_name(name)]))
    assert (made["turned_on"], made["test"], made["failures"]) == (False, True, 0)
    assert made["secret"] is None
    listed = await ok(owner.get(f"/api/books/{book}/automations"))
    assert [row["id"] for row in listed.json()] == [made["id"]]


async def test_a_web_step_gets_its_secret_once_and_the_list_never_shows_it(
    app: FastAPI, join: Join
) -> None:
    owner = await join("ada")
    _, book, table = await book_with_table(app, owner)
    step = {"kind": "web", "url": "https://example.com/hook", "columns": []}
    made = await make_one(owner, book, row_made(table, [step]))
    assert isinstance(made["secret"], str) and len(made["secret"]) > 20
    [listed] = (await ok(owner.get(f"/api/books/{book}/automations"))).json()
    assert "secret" not in listed


async def test_email_and_web_steps_need_an_owner(app: FastAPI, join: Join) -> None:
    owner = await join("ada")
    team, book, table = await book_with_table(app, owner)
    mia = await join("mia")
    await add(app, team, "mia", "member")
    step = {"kind": "email", "user_id": await owner_id(app, "ada"), "subject": "s", "text": "t"}
    response = await mia.post(f"/api/books/{book}/automations", json=row_made(table, [step]))
    assert response.status_code == 403
    made = await make_one(owner, book, row_made(table, [step]))
    assert made["turned_on"] is False


async def owner_id(app: FastAPI, name: str) -> str:
    async with app.state.sessions() as session:
        found = await session.scalar(select(User.id).where(User.email == f"{name}@example.com"))
    assert found is not None
    return str(found)


async def test_a_step_or_trigger_that_does_not_fit_is_refused(app: FastAPI, join: Join) -> None:
    owner = await join("ada")
    _, book, table = await book_with_table(app, owner)
    name = await column_named(app, table, "Name")
    every = {"kind": "every", "time": "09:00", "zone": "Europe/London"}
    bad = [
        {"title": "t", "trigger": every, "steps": [change_name(name)]},
        {
            "title": "t",
            "trigger": every,
            "steps": [{"kind": "give", "user_id": await owner_id(app, "ada"), "column": name}],
        },
        {
            "title": "t",
            "trigger": {"kind": "card_made"},
            "steps": [{"kind": "notify", "user_id": await owner_id(app, "ada"), "text": "x"}],
        },
        row_made(table, [{"kind": "change", "cells": {str(uuid4()): "x"}}]),
        row_made(table, [{"kind": "change", "cells": {name: "{Nobody}"}}]),
        row_made(
            str(uuid4()), [{"kind": "notify", "user_id": await owner_id(app, "ada"), "text": "x"}]
        ),
        row_made(table, [{"kind": "make_card", "list_id": str(uuid4()), "title": "x"}]),
        row_made(table, [{"kind": "email", "column": name, "subject": "s", "text": "t"}]),
        row_made(table, [{"kind": "web", "url": "http://example.com/x"}]),
        row_made(table, [{"kind": "notify", "user_id": str(uuid4()), "text": "x"}]),
        {"title": "t", "trigger": {"kind": "row_made", "table_id": table, "x": 1}, "steps": []},
        row_made(
            table,
            [
                {
                    "kind": "email",
                    "column": name,
                    "user_id": await owner_id(app, "ada"),
                    "subject": "s",
                    "text": "t",
                }
            ],
        ),
        row_made(table, [{"kind": "email", "subject": "s", "text": "t"}]),
        row_made(table, [{"kind": "email", "column": str(uuid4()), "subject": "s", "text": "t"}]),
        row_made(table, [{"kind": "give", "user_id": await owner_id(app, "ada")}]),
        row_made(table, [{"kind": "give", "user_id": await owner_id(app, "ada"), "column": name}]),
        {
            "title": "t",
            "trigger": {"kind": "date_arrives", "table_id": table, "column": name, "zone": "UTC"},
            "steps": [change_name(name)],
        },
        {
            "title": "t",
            "trigger": {"kind": "form_answer", "table_id": table, "form_id": str(uuid4())},
            "steps": [change_name(name)],
        },
        {
            "title": "t",
            "trigger": {"kind": "every", "time": "09:00", "zone": "UTC"},
            "steps": [{"kind": "web", "url": "https://example.com/x", "columns": [name]}],
        },
        {
            "title": "t",
            "trigger": {"kind": "row_made", "table_id": table},
            "steps": [change_name(name)],
            "conditions": {"column": name, "op": "is", "value": "x"},
            "extra": 1,
        },
    ]
    for body in bad:
        response = await owner.post(f"/api/books/{book}/automations", json=body)
        assert response.status_code in (403, 422), response.text


async def test_a_board_automation_runs_on_cards_and_refuses_row_triggers(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board = await make_board(ada, team)
    [first, *_] = await lists_of(ada, board)
    me = await owner_id(app, "ada")
    body = {
        "title": "Tell me",
        "trigger": {"kind": "card_made"},
        "steps": [{"kind": "notify", "user_id": me, "text": "New card {Title}"}],
    }
    made = await ok(ada.post(f"/api/boards/{board}/automations", json=body))
    assert made.status_code == 201
    assert made.json()["board_id"] == board
    row = {
        "title": "x",
        "trigger": {"kind": "row_made", "table_id": str(uuid4())},
        "steps": [{"kind": "notify", "user_id": me, "text": "x"}],
    }
    refused = await ada.post(f"/api/boards/{board}/automations", json=row)
    assert (refused.status_code, refused.json()) == (422, {"detail": WRONG_BOARD})
    rows_step = {
        "title": "x",
        "trigger": {"kind": "card_made"},
        "steps": [{"kind": "change", "cells": {str(uuid4()): "x"}}],
    }
    refused = await ada.post(f"/api/boards/{board}/automations", json=rows_step)
    assert (refused.status_code, refused.json()) == (422, {"detail": WRONG_STEP})
    moved = {
        "title": "Moved",
        "trigger": {"kind": "card_moved", "list_id": first},
        "steps": [{"kind": "make_card", "list_id": first, "title": "Copy {Title}"}],
    }
    assert (await ada.post(f"/api/boards/{board}/automations", json=moved)).status_code == 201
    assert len((await ok(ada.get(f"/api/boards/{board}/automations"))).json()) == 2
    stray = {
        "title": "x",
        "trigger": {"kind": "card_moved", "list_id": str(uuid4())},
        "steps": [{"kind": "notify", "user_id": me, "text": "x"}],
    }
    assert (await ada.post(f"/api/boards/{board}/automations", json=stray)).status_code == 422
    filtered = {
        "title": "x",
        "trigger": {"kind": "card_made"},
        "conditions": {"column": "x", "op": "is", "value": "y"},
        "steps": [{"kind": "notify", "user_id": me, "text": "x"}],
    }
    assert (await ada.post(f"/api/boards/{board}/automations", json=filtered)).status_code == 422
    column_give = {
        "title": "x",
        "trigger": {"kind": "card_made"},
        "steps": [{"kind": "give", "user_id": me, "column": first}],
    }
    assert (await ada.post(f"/api/boards/{board}/automations", json=column_give)).status_code == 422


async def test_a_book_holds_a_limited_number_of_automations(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await join("ada")
    _, book, table = await book_with_table(app, owner)
    monkeypatch.setattr(saved, "PER_SCOPE", 1)
    await make_one(
        owner,
        book,
        row_made(table, [{"kind": "notify", "user_id": await owner_id(app, "ada"), "text": "x"}]),
    )
    response = await owner.post(
        f"/api/books/{book}/automations",
        json=row_made(
            table, [{"kind": "notify", "user_id": await owner_id(app, "ada"), "text": "x"}]
        ),
    )
    assert response.status_code == 409


async def test_switching_on_needs_a_member_and_an_owner_for_email(app: FastAPI, join: Join) -> None:
    owner = await join("ada")
    team, book, table = await book_with_table(app, owner)
    plain = await make_one(
        owner,
        book,
        row_made(table, [{"kind": "notify", "user_id": await owner_id(app, "ada"), "text": "x"}]),
    )
    mia = await join("mia")
    await add(app, team, "mia", "member")
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    outsider = await join("oli")
    on = {"turned_on": True, "test": False}
    assert (await vic.post(f"/api/automations/{plain['id']}/switch", json=on)).status_code == 403
    assert (
        await outsider.post(f"/api/automations/{plain['id']}/switch", json=on)
    ).status_code == 404
    unknown = await owner.post(f"/api/automations/{uuid4()}/switch", json=on)
    assert unknown.status_code == 404
    switched = await ok(mia.post(f"/api/automations/{plain['id']}/switch", json=on))
    assert (switched.json()["turned_on"], switched.json()["test"]) == (True, False)
    email = {"kind": "email", "user_id": await owner_id(app, "ada"), "subject": "s", "text": "t"}
    owned = await make_one(owner, book, row_made(table, [email]))
    assert (await mia.post(f"/api/automations/{owned['id']}/switch", json=on)).status_code == 403
    assert (await owner.post(f"/api/automations/{owned['id']}/switch", json=on)).status_code == 200
    off = await ok(
        owner.post(
            f"/api/automations/{owned['id']}/switch", json={"turned_on": False, "test": True}
        )
    )
    assert (off.json()["turned_on"], off.json()["test"]) == (False, True)


async def test_a_member_deletes_an_automation_and_a_viewer_cannot(app: FastAPI, join: Join) -> None:
    owner = await join("ada")
    team, book, table = await book_with_table(app, owner)
    made = await make_one(
        owner,
        book,
        row_made(table, [{"kind": "notify", "user_id": await owner_id(app, "ada"), "text": "x"}]),
    )
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    assert (await vic.delete(f"/api/automations/{made['id']}")).status_code == 403
    assert (await owner.delete(f"/api/automations/{made['id']}")).status_code == 204
    assert (await ok(owner.get(f"/api/books/{book}/automations"))).json() == []


async def test_runs_are_read_by_anyone_who_sees_the_book(app: FastAPI, join: Join) -> None:
    owner = await join("ada")
    team, book, table = await book_with_table(app, owner)
    made = await make_one(
        owner,
        book,
        row_made(table, [{"kind": "notify", "user_id": await owner_id(app, "ada"), "text": "x"}]),
    )
    async with app.state.sessions.begin() as session:
        session.add(
            AutomationRun(
                id=uuid4(),
                automation_id=UUID(made["id"]),
                key=f"{made['id']}:x:y",
                state="tested",
                depth=1,
                target_id=None,
                what="Would tell a person in the app.",
                created_at=datetime.now(UTC),
            )
        )
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    runs = await ok(vic.get(f"/api/automations/{made['id']}/runs"))
    assert [run["state"] for run in runs.json()] == ["tested"]
    oli = await join("oli")
    assert (await oli.get(f"/api/automations/{made['id']}/runs")).status_code == 404


async def test_describe_drafts_an_automation_in_test_mode(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, table = await book_with_table(app, owner)
    name = await column_named(app, table, "Name")
    draft = row_made(table, [change_name(name)], title="Drafted")
    app.state.writer = Scripted(json.dumps(draft))
    response = await owner.post(
        f"/api/books/{book}/automations/describe", json={"text": "Greet each new member"}
    )
    assert response.status_code == 201, response.text
    assert (response.json()["turned_on"], response.json()["title"]) == (False, "Drafted")
    [prompt] = app.state.writer.prompts
    assert table in prompt.messages[0].content
    assert "Greet each new member" in prompt.messages[0].content


async def test_describe_drafts_a_board_automation_too(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    team = await make_team(owner)
    board = await make_board(owner, team)
    draft = {
        "title": "Cards",
        "trigger": {"kind": "card_made"},
        "steps": [
            {"kind": "notify", "user_id": await owner_id(app, "owner"), "text": "New {Title}"}
        ],
    }
    app.state.writer = Scripted(json.dumps(draft))
    response = await owner.post(
        f"/api/boards/{board}/automations/describe", json={"text": "Tell me of cards"}
    )
    assert response.status_code == 201, response.text
    assert response.json()["board_id"] == board
    [prompt] = app.state.writer.prompts
    assert board not in prompt.system


async def test_describe_refuses_a_draft_with_an_id_it_was_not_given(
    app: FastAPI, join: Join
) -> None:
    owner = await join("owner")
    _, book, _ = await book_with_table(app, owner)
    draft = row_made(
        str(uuid4()), [{"kind": "notify", "user_id": await owner_id(app, "owner"), "text": "x"}]
    )
    app.state.writer = Scripted(json.dumps(draft))
    response = await owner.post(f"/api/books/{book}/automations/describe", json={"text": "x"})
    assert response.status_code == 422


async def test_describe_needs_the_ai_to_be_set_up(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, _ = await book_with_table(app, owner)
    app.state.writer = None
    response = await owner.post(f"/api/books/{book}/automations/describe", json={"text": "x"})
    assert response.status_code == 404


async def test_the_stop_link_stops_one_automations_emails_to_one_address(
    app: FastAPI, join: Join
) -> None:
    owner = await join("ada")
    _, book, table = await book_with_table(app, owner)
    made = await make_one(
        owner,
        book,
        row_made(table, [{"kind": "notify", "user_id": await owner_id(app, "ada"), "text": "x"}]),
    )
    token = "a token that is long enough 1234"
    async with app.state.sessions.begin() as session:
        session.add(
            AutomationStop(
                automation_id=UUID(made["id"]),
                address_hash="hash",
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
            )
        )
    assert (await owner.post("/api/automation-stops", json={"token": token})).status_code == 204
    async with app.state.sessions() as session:
        stop = await session.scalar(
            select(AutomationStop).where(AutomationStop.address_hash == "hash")
        )
    assert stop is not None and stop.stopped_at is not None
    gone = await owner.post("/api/automation-stops", json={"token": "another token of 20 chars"})
    assert gone.status_code == 404


async def test_notes_in_the_app_are_read_and_marked_read_by_their_person(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    person = await owner_id(app, "ada")
    note = uuid4()
    async with app.state.sessions.begin() as session:
        session.add(Notice(id=note, user_id=UUID(person), team_id=None, text="Hello"))
    listed = await ok(ada.get("/api/notices"))
    assert [row["text"] for row in listed.json()] == ["Hello"]
    assert (await bob.post(f"/api/notices/{note}/read")).status_code == 404
    assert (await ada.post(f"/api/notices/{note}/read")).status_code == 204
    again = await ada.post(f"/api/notices/{note}/read")
    assert again.status_code == 204
    async with app.state.sessions() as session:
        found = await session.scalar(select(Notice).where(Notice.id == note))
    assert found is not None and found.read_at is not None


def change_url(automation: dict[str, Any]) -> str:
    return f"/api/automations/{automation['id']}"


async def test_a_change_of_title_keeps_a_switched_on_automation_live(
    app: FastAPI, join: Join
) -> None:
    owner = await join("ada")
    _, book, table = await book_with_table(app, owner)
    name = await column_named(app, table, "Name")
    made = await make_one(owner, book, row_made(table, [change_name(name)]))
    on = {"turned_on": True, "test": False}
    await ok(owner.post(f"/api/automations/{made['id']}/switch", json=on))
    body = row_made(table, [change_name(name)], title="Hello")
    changed = await ok(owner.post(change_url(made), json=body))
    assert changed.json()["title"] == "Hello"
    assert (changed.json()["turned_on"], changed.json()["test"]) == (True, False)
    assert changed.json()["secret"] is None


async def test_a_new_step_sends_a_switched_on_automation_back_to_test_mode(
    app: FastAPI, join: Join
) -> None:
    owner = await join("ada")
    _, book, table = await book_with_table(app, owner)
    name = await column_named(app, table, "Name")
    made = await make_one(owner, book, row_made(table, [change_name(name)]))
    on = {"turned_on": True, "test": False}
    await ok(owner.post(f"/api/automations/{made['id']}/switch", json=on))
    notify = {"kind": "notify", "user_id": await owner_id(app, "ada"), "text": "x"}
    body = row_made(table, [change_name(name), notify])
    changed = await ok(owner.post(change_url(made), json=body))
    assert (changed.json()["turned_on"], changed.json()["test"]) == (True, True)
    assert len(changed.json()["steps"]) == 2


async def test_a_change_of_trigger_or_conditions_drops_the_queued_runs_only(
    app: FastAPI, join: Join
) -> None:
    owner = await join("ada")
    _, book, table = await book_with_table(app, owner)
    name = await column_named(app, table, "Name")
    made = await make_one(owner, book, row_made(table, [change_name(name)]))
    await ok(
        owner.post(f"/api/automations/{made['id']}/switch", json={"turned_on": True, "test": False})
    )
    async with app.state.sessions.begin() as session:
        for state in ("queued", "running", "done"):
            session.add(
                AutomationRun(
                    id=uuid4(),
                    automation_id=UUID(made["id"]),
                    key=f"{made['id']}:{state}",
                    state=state,
                    depth=0,
                    target_id=None,
                    what="",
                    created_at=datetime.now(UTC),
                )
            )
    changed_trigger = {
        "title": "Welcome",
        "trigger": {"kind": "row_changed", "table_id": table, "columns": [name]},
        "steps": [change_name(name)],
    }
    await ok(owner.post(change_url(made), json=changed_trigger))
    async with app.state.sessions() as session:
        left = list(
            await session.scalars(
                select(AutomationRun.state).where(AutomationRun.automation_id == UUID(made["id"]))
            )
        )
    assert sorted(left) == ["done", "running"]
    conditioned = {**changed_trigger, "conditions": {"column": name, "op": "is", "value": "x"}}
    again = await ok(owner.post(change_url(made), json=conditioned))
    assert again.json()["test"] is True


async def test_a_web_step_added_later_gets_a_secret_once_and_the_old_one_stays(
    app: FastAPI, join: Join
) -> None:
    owner = await join("ada")
    _, book, table = await book_with_table(app, owner)
    name = await column_named(app, table, "Name")
    made = await make_one(owner, book, row_made(table, [change_name(name)]))
    web = {"kind": "web", "url": "https://example.com/hook", "columns": []}
    first = await ok(owner.post(change_url(made), json=row_made(table, [change_name(name), web])))
    secret = first.json()["secret"]
    assert isinstance(secret, str) and len(secret) > 20
    sealed = await stored_secret(app, made["id"])
    again = await ok(owner.post(change_url(made), json=row_made(table, [web])))
    assert again.json()["secret"] is None
    assert await stored_secret(app, made["id"]) == sealed


async def stored_secret(app: FastAPI, automation: str) -> str | None:
    async with app.state.sessions() as session:
        found = await session.get(Automation, UUID(automation))
    assert found is not None
    return found.secret


async def test_a_change_needs_a_member_and_an_owner_for_email_steps(
    app: FastAPI, join: Join
) -> None:
    owner = await join("ada")
    team, book, table = await book_with_table(app, owner)
    name = await column_named(app, table, "Name")
    made = await make_one(owner, book, row_made(table, [change_name(name)]))
    mia = await join("mia")
    await add(app, team, "mia", "member")
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    oli = await join("oli")
    body = row_made(table, [change_name(name)], title="Renamed")
    assert (await vic.post(change_url(made), json=body)).status_code == 403
    assert (await oli.post(change_url(made), json=body)).status_code == 404
    unknown = await owner.post(f"/api/automations/{uuid4()}", json=body)
    assert unknown.status_code == 404
    email = {"kind": "email", "user_id": await owner_id(app, "ada"), "subject": "s", "text": "t"}
    refused = await mia.post(change_url(made), json=row_made(table, [email]))
    assert refused.status_code == 403
    renamed = await ok(mia.post(change_url(made), json=body))
    assert renamed.json()["title"] == "Renamed"


async def test_a_step_that_does_not_fit_its_trigger_says_why(app: FastAPI, join: Join) -> None:
    owner = await join("ada")
    _, book, table = await book_with_table(app, owner)
    me = await owner_id(app, "ada")
    bea = await join("bea")
    other_team = await make_team(bea)
    other_table = await first_table(app, await make_book(bea, other_team))
    every = {"kind": "every", "time": "09:00", "zone": "Europe/London"}
    cases = [
        (
            {
                "title": "t",
                "trigger": every,
                "steps": [{"kind": "notify", "user_id": me, "text": "Hi {Name}"}],
            },
            NO_ROW_VALUES,
        ),
        (
            row_made(table, [{"kind": "make_row", "table_id": other_table, "cells": {}}]),
            PICK_TABLE,
        ),
    ]
    for body, sentence in cases:
        response = await owner.post(f"/api/books/{book}/automations", json=body)
        assert (response.status_code, response.json()) == (422, {"detail": sentence})


async def test_describe_shows_the_model_the_forms_of_each_table(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, table = await book_with_table(app, owner)
    name = await column_named(app, table, "Name")
    form = (
        await ok(
            owner.post(
                f"/api/tables/{table}/forms",
                json={"title": "Join us", "fields": [{"column": name, "label": "Name"}]},
            )
        )
    ).json()
    app.state.writer = Scripted(json.dumps(row_made(table, [change_name(name)])))
    response = await owner.post(f"/api/books/{book}/automations/describe", json={"text": "Greet"})
    assert response.status_code == 201, response.text
    [prompt] = app.state.writer.prompts
    assert f"Form {form['id']}: Join us" in prompt.messages[0].content
