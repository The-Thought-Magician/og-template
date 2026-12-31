"""Automations running: a change sets off a run, the job does its steps, test mode changes
nothing, a chain stops after five, failures turn an automation off, and the timed triggers, the
email and the web steps do what the brief says. Runs are done here by calling the job."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, select, update
from test_boards import lists_of, make_board
from test_tables_books import column_named, first_table, make_book, ok
from test_teams import Join, add, make_pro, make_team

from app import worker
from app.automations import mail, run, steps, values, web
from app.automations.mail import EMAIL_OFF
from app.automations.run import perform, run_one, settle, tick
from app.automations.steps import NO_MAKER
from app.automations.values import Ctx, texts_of
from app.config import Settings
from app.jobs import Services
from app.models import (
    Automation,
    AutomationRun,
    Card,
    CardPerson,
    Notice,
    TableColumn,
    TableRow,
    TeamMember,
    User,
)
from app.platforms import PlatformError
from app.platforms.email import Email
from app.teams import NO_PERSON


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[Email] = []

    async def send(self, email: Email) -> None:
        self.sent.append(email)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.boards_enabled = True
    settings.automations_enabled = True
    return settings


def services_of(app: FastAPI) -> Services:
    return Services(app.state.sessions, app.state.http, app.state.settings)


async def id_of(app: FastAPI, name: str) -> str:
    async with app.state.sessions() as session:
        found = await session.scalar(select(User.id).where(User.email == f"{name}@example.com"))
    assert found is not None
    return str(found)


async def setup_book(app: FastAPI, join: Join) -> tuple[AsyncClient, str, str, str, str]:
    """Ada's team, her book, its first table and the table's Name column."""
    ada = await join("ada")
    team = await make_team(ada)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    return ada, team, book, table, await column_named(app, table, "Name")


async def add_column(app: FastAPI, table: str, title: str, kind: str) -> str:
    options = {"time": False} if kind == "date" else {}
    column = TableColumn(
        id=uuid4(), table_id=UUID(table), title=title, kind=kind, options=options, position=20
    )
    async with app.state.sessions.begin() as session:
        session.add(column)
    return str(column.id)


async def automation(
    client: AsyncClient,
    book: str,
    trigger: dict[str, Any],
    steps_: list[dict[str, Any]],
    *,
    test: bool = False,
    conditions: dict[str, Any] | None = None,
) -> str:
    """Makes an automation and turns it on, in test mode or live."""
    body: dict[str, Any] = {"title": "Auto", "trigger": trigger, "steps": steps_}
    if conditions is not None:
        body["conditions"] = conditions
    made = await ok(client.post(f"/api/books/{book}/automations", json=body))
    auto = str(made.json()["id"])
    await ok(client.post(f"/api/automations/{auto}/switch", json={"turned_on": True, "test": test}))
    return auto


async def turned_on_at(app: FastAPI, auto: str, moment: datetime) -> None:
    """Says when an automation was turned on, so that a timed trigger after it may fire."""
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(Automation).where(Automation.id == UUID(auto)).values(turned_on_at=moment)
        )


async def add_row(client: AsyncClient, table: str, cells: dict[str, Any]) -> str:
    made = await ok(client.post(f"/api/tables/{table}/rows", json={"rows": [{"cells": cells}]}))
    return str(made.json()[0]["id"])


async def run_queued(app: FastAPI) -> None:
    """Runs the queued runs, and the runs they queue, until none is left."""
    services = services_of(app)
    while True:
        async with app.state.sessions() as session:
            queued = list(
                await session.scalars(
                    select(AutomationRun.id).where(AutomationRun.state == "queued")
                )
            )
        if not queued:
            return
        for run_id in queued:
            await run_one(services, {"run": str(run_id)})


async def runs_of(app: FastAPI, auto: str) -> list[AutomationRun]:
    async with app.state.sessions() as session:
        found = await session.scalars(
            select(AutomationRun).where(AutomationRun.automation_id == UUID(auto))
        )
        return list(found)


async def cells_of(app: FastAPI, row: str) -> dict[str, Any]:
    async with app.state.sessions() as session:
        found = await session.get(TableRow, UUID(row))
    assert found is not None
    return dict(found.cells)


async def test_a_live_run_changes_the_row_that_set_it_off(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "change", "cells": {notes: "Hi {Name}"}}],
    )
    row = await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert (found.state, found.what) == ("done", "Changed 1 cells.")
    assert (await cells_of(app, row))[notes] == "Hi Ana"


async def test_test_mode_says_what_it_would_do_and_changes_nothing(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "change", "cells": {notes: "x"}}],
        test=True,
    )
    row = await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert (found.state, found.what) == ("tested", "Would change 1 cells.")
    assert notes not in await cells_of(app, row)


async def test_a_row_that_does_not_match_the_conditions_is_skipped(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "change", "cells": {notes: "x"}}],
        conditions={"column": name, "op": "is", "value": "Zed"},
    )
    row = await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert (found.state, found.what) == (
        "skipped",
        "The row does not match the conditions, so nothing was done.",
    )
    assert notes not in await cells_of(app, row)


async def test_an_automation_does_not_set_itself_off(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    solo = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "make_row", "table_id": table, "cells": {name: "One"}}],
    )
    await add_row(ada, table, {name: "Start"})
    await run_queued(app)
    # Its own row is made in its run and is not what sets it off again: one run in all.
    assert [(r.depth, r.state) for r in await runs_of(app, solo)] == [(1, "done")]


async def test_a_chain_of_two_stops_after_five(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    first = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "make_row", "table_id": table, "cells": {name: "One"}}],
    )
    second = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "make_row", "table_id": table, "cells": {name: "Two"}}],
    )
    await add_row(ada, table, {name: "Start"})
    await run_queued(app)
    everything = await runs_of(app, first) + await runs_of(app, second)
    assert max(r.depth for r in everything if r.state == "done") == 5
    stopped = [r for r in everything if r.state == "skipped"]
    assert stopped and all(r.depth == 6 for r in stopped)
    assert all(r.what.startswith("The chain stopped after 5 automations") for r in stopped)


async def test_a_run_whose_maker_has_gone_fails_and_says_so(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "change", "cells": {notes: "x"}}],
    )
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(Automation).where(Automation.id == UUID(auto)).values(made_by=None)
        )
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.state == "failed"
    assert found.what == f"Step 1 did not work: {NO_MAKER}"


async def test_ten_failures_in_a_row_turn_an_automation_off_and_tell_its_maker(
    app: FastAPI, join: Join
) -> None:
    ada, team, book, table, name = await setup_book(app, join)
    await join("mia")
    await add(app, team, "mia", "member")
    mia = await id_of(app, "mia")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": mia, "text": "Hi"}],
    )
    async with app.state.sessions.begin() as session:
        await session.execute(delete(TeamMember).where(TeamMember.user_id == UUID(mia)))
    for _ in range(10):
        await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    async with app.state.sessions() as session:
        found = await session.get(Automation, UUID(auto))
        notes = list(
            await session.scalars(
                select(Notice).where(Notice.user_id == UUID(await id_of(app, "ada")))
            )
        )
    assert found is not None
    assert (found.turned_on, found.failures) == (False, 0)
    assert [note.text for note in notes] == [
        'The automation "Auto" was turned off after 10 failed runs in a row.'
    ]


async def test_a_notify_step_keeps_a_note_for_its_person(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    me = await id_of(app, "ada")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": me, "text": "Hi {Name}"}],
    )
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert (found.state, found.what) == ("done", "Told a person in the app.")
    async with app.state.sessions() as session:
        note = await session.scalar(select(Notice).where(Notice.user_id == UUID(me)))
    assert note is not None and note.text == "Hi Ana"


async def test_a_run_switched_off_before_it_runs_is_skipped(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "change", "cells": {notes: "x"}}],
    )
    await add_row(ada, table, {name: "Ana"})
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(Automation).where(Automation.id == UUID(auto)).values(turned_on=False)
        )
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert (found.state, found.what) == ("skipped", "The automation is off.")


async def test_a_run_over_the_teams_daily_limit_is_skipped_with_a_sentence(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "change", "cells": {notes: "x"}}],
    )
    app.state.settings.automation_runs_a_day = 0
    await add_row(ada, table, {name: "Ana"})
    [found] = await runs_of(app, auto)
    assert (found.state, found.what) == (
        "skipped",
        "The team's automation runs for today are used up.",
    )


async def test_a_repeated_change_to_the_same_matching_row_sets_off_no_second_run(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    filter_ = {"column": name, "op": "is", "value": "Ana"}
    auto = await automation(
        ada,
        book,
        {"kind": "row_matches", "table_id": table, "filter": filter_},
        [{"kind": "change", "cells": {notes: "x"}}],
    )
    row = await add_row(ada, table, {name: "Bo"})
    assert await runs_of(app, auto) == []
    await ok(ada.post(f"/api/rows/{row}/move", json={"before": None}))
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change", json={"rows": [{"id": row, "cells": {name: "Ana"}}]}
        )
    )
    assert len(await runs_of(app, auto)) == 1
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change", json={"rows": [{"id": row, "cells": {name: "Ana"}}]}
        )
    )
    assert len(await runs_of(app, auto)) == 1


async def test_a_change_to_a_chosen_column_sets_off_the_run_and_another_does_not(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    auto = await automation(
        ada,
        book,
        {"kind": "row_changed", "table_id": table, "columns": [notes]},
        [{"kind": "change", "cells": {notes: "x"}}],
    )
    row = await add_row(ada, table, {name: "Ana"})
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change", json={"rows": [{"id": row, "cells": {name: "Bo"}}]}
        )
    )
    assert await runs_of(app, auto) == []
    await ok(
        ada.post(
            f"/api/tables/{table}/rows/change", json={"rows": [{"id": row, "cells": {notes: "Hi"}}]}
        )
    )
    assert len(await runs_of(app, auto)) == 1


async def test_a_form_answer_sets_off_its_automation(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    form = await ok(
        ada.post(
            f"/api/tables/{table}/forms",
            json={"title": "Join", "fields": [{"column": name, "label": "Name"}]},
        )
    )
    form_id = form.json()["id"]
    link = (await ok(ada.post(f"/api/forms/{form_id}/share"))).json()["link"]
    token = link.split("#token=")[1]
    auto = await automation(
        ada,
        book,
        {"kind": "form_answer", "table_id": table, "form_id": form_id},
        [{"kind": "change", "cells": {notes: "Thanks"}}],
    )
    answer = await ada.post("/api/forms/send", json={"token": token, "cells": {name: "Cy"}})
    assert answer.status_code == 201, answer.text
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.state == "done"


async def test_a_card_made_sets_off_a_card_automation_and_a_move_to_its_list_does_too(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board = await make_board(ada, team)
    first, second, _ = await lists_of(ada, board)
    me = await id_of(app, "ada")
    made = await ok(
        ada.post(
            f"/api/boards/{board}/automations",
            json={
                "title": "Cards",
                "trigger": {"kind": "card_made"},
                "steps": [{"kind": "notify", "user_id": me, "text": "New {Title}"}],
            },
        )
    )
    moved = await ok(
        ada.post(
            f"/api/boards/{board}/automations",
            json={
                "title": "Moves",
                "trigger": {"kind": "card_moved", "list_id": second},
                "steps": [{"kind": "make_card", "list_id": first, "title": "Copy {Title}"}],
            },
        )
    )
    for auto in (made.json()["id"], moved.json()["id"]):
        await ok(
            ada.post(f"/api/automations/{auto}/switch", json={"turned_on": True, "test": False})
        )
    card = (await ok(ada.post(f"/api/lists/{first}/cards", json={"title": "Pen"}))).json()["id"]
    await run_queued(app)
    assert len(await runs_of(app, made.json()["id"])) == 1
    assert await runs_of(app, moved.json()["id"]) == []
    await ok(ada.post(f"/api/cards/{card}/move", json={"list_id": second, "before": None}))
    await run_queued(app)
    [copy] = await runs_of(app, moved.json()["id"])
    assert copy.state == "done"
    async with app.state.sessions() as session:
        made_cards = list(await session.scalars(select(Card.id).where(Card.list_id == UUID(first))))
    assert len(made_cards) == 1


async def test_a_give_step_gives_a_card_to_a_person(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board = await make_board(ada, team)
    [first, *_] = await lists_of(ada, board)
    me = await id_of(app, "ada")
    made = await ok(
        ada.post(
            f"/api/boards/{board}/automations",
            json={
                "title": "Give",
                "trigger": {"kind": "card_made"},
                "steps": [{"kind": "give", "user_id": me}, {"kind": "give", "user_id": me}],
            },
        )
    )
    await ok(
        ada.post(
            f"/api/automations/{made.json()['id']}/switch", json={"turned_on": True, "test": False}
        )
    )
    card = (await ok(ada.post(f"/api/lists/{first}/cards", json={"title": "Pen"}))).json()["id"]
    await run_queued(app)
    async with app.state.sessions() as session:
        person = await session.scalar(
            select(CardPerson.user_id).where(CardPerson.card_id == UUID(card))
        )
    assert person == UUID(me)


async def test_a_give_step_on_a_row_sets_its_person_column(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    owner_column = await add_column(app, table, "Owner", "person")
    me = await id_of(app, "ada")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "give", "user_id": me, "column": owner_column}],
    )
    row = await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.state == "done"
    assert (await cells_of(app, row))[owner_column] == me


async def test_a_make_card_step_on_a_row_makes_a_card(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board = await make_board(ada, team)
    [first, *_] = await lists_of(ada, board)
    book = await make_book(ada, team)
    table = await first_table(app, book)
    name = await column_named(app, table, "Name")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "make_card", "list_id": first, "title": "For {Name}"}],
    )
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.state == "done"
    async with app.state.sessions() as session:
        titles = list(await session.scalars(select(Card.title).where(Card.list_id == UUID(first))))
    assert titles == ["For Ana"]


async def test_the_timed_trigger_queues_one_run_per_day_and_a_date_one_per_row(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    due = await add_column(app, table, "Due", "date")
    me = await id_of(app, "ada")
    daily = await automation(
        ada,
        book,
        {"kind": "every", "time": "00:00", "zone": "UTC"},
        [{"kind": "notify", "user_id": me, "text": "Morning"}],
    )
    dated = await automation(
        ada,
        book,
        {"kind": "date_arrives", "table_id": table, "column": due, "zone": "UTC"},
        [{"kind": "change", "cells": {due: "2099-01-01"}}],
    )
    yesterday = datetime.now(UTC) - timedelta(days=1)
    await turned_on_at(app, daily, yesterday)
    await turned_on_at(app, dated, yesterday)
    today = datetime.now(UTC).date().isoformat()
    row = await add_row(ada, table, {name: "Ana", due: today})
    services = services_of(app)
    await tick(services, {})
    await tick(services, {})
    assert len(await runs_of(app, daily)) == 1
    [found] = await runs_of(app, dated)
    assert found.target_id == UUID(row)
    await run_queued(app)
    assert (await cells_of(app, row))[due] == "2099-01-01"


async def test_the_clean_up_removes_runs_older_than_thirty_days_even_when_automations_are_off(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "change", "cells": {name: "y"}}],
    )
    async with app.state.sessions.begin() as session:
        session.add(
            AutomationRun(
                id=uuid4(),
                automation_id=UUID(auto),
                key=f"{auto}:old",
                state="done",
                depth=1,
                target_id=None,
                what="",
                created_at=datetime.now(UTC) - timedelta(days=40),
            )
        )
    app.state.settings.automations_enabled = False
    await tick(services_of(app), {})
    assert [r.key for r in await runs_of(app, auto) if r.key.endswith(":old")] == []


async def test_a_run_left_running_for_fifteen_minutes_is_done_again(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "change", "cells": {notes: "x"}}],
    )
    await add_row(ada, table, {name: "Ana"})
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(AutomationRun)
            .where(AutomationRun.automation_id == UUID(auto))
            .values(state="running", started_at=datetime.now(UTC) - timedelta(minutes=20))
        )
    await perform(services_of(app), UUID(str((await runs_of(app, auto))[0].id)))
    [found] = await runs_of(app, auto)
    assert found.state == "done"


async def test_a_run_that_is_gone_or_already_done_does_nothing(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    notes = await column_named(app, table, "Notes")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "change", "cells": {notes: "x"}}],
    )
    await add_row(ada, table, {name: "Ana"})
    [queued] = await runs_of(app, auto)
    await perform(services_of(app), uuid4())
    await perform(services_of(app), queued.id)
    await perform(services_of(app), queued.id)
    [found] = await runs_of(app, auto)
    assert found.state == "done"


async def test_a_settle_for_an_automation_that_is_gone_writes_nothing(app: FastAPI) -> None:
    async with app.state.sessions.begin() as session:
        await settle(session, uuid4(), uuid4(), run.Outcome("failed", ("Step 1 did not work: x",)))


async def test_a_failed_run_with_no_maker_turns_off_without_a_note(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": await id_of(app, "ada"), "text": "x"}],
    )
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(Automation).where(Automation.id == UUID(auto)).values(made_by=None, failures=9)
        )
    async with app.state.sessions.begin() as session:
        await settle(session, uuid4(), UUID(auto), run.Outcome("failed", ("x",)))
    async with app.state.sessions() as session:
        found = await session.get(Automation, UUID(auto))
        notes = list(await session.scalars(select(Notice)))
    assert found is not None and found.turned_on is False
    assert notes == []


async def test_email_is_off_unless_the_setting_is_on(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    me = await id_of(app, "ada")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "email", "user_id": me, "subject": "Hi", "text": "Body"}],
    )
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert (found.state, found.what) == ("done", EMAIL_OFF)


async def test_an_email_carries_its_team_and_a_stop_link_and_a_stopped_address_gets_none(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.state.settings.automation_email = True
    sender = FakeSender()
    monkeypatch.setattr(mail, "connect", lambda kind, name, http, protocol: sender)
    ada, _, book, table, name = await setup_book(app, join)
    email_column = await add_column(app, table, "Mail", "email")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [
            {
                "kind": "email",
                "column": email_column,
                "subject": "Hello {Name}",
                "text": "Welcome {Name}",
            }
        ],
    )
    await add_row(ada, table, {name: "Ana", email_column: "ana@example.com"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert (found.state, found.what) == ("done", "Sent an email.")
    [sent] = sender.sent
    assert sent.to == "ana@example.com"
    assert sent.subject.endswith(": Hello Ana")
    assert "Welcome Ana" in sent.text and 'automation "Auto"' in sent.text
    token = sent.text.split("#token=")[1].split()[0]
    stop = await ok(ada.post("/api/automation-stops", json={"token": token}))
    assert stop.status_code == 204
    await add_row(ada, table, {name: "Bo", email_column: "ana@example.com"})
    await run_queued(app)
    second = [
        r
        for r in await runs_of(app, auto)
        if r.what == "That address asked not to get these emails."
    ]
    assert len(second) == 1 and len(sender.sent) == 1


async def test_an_email_with_no_address_fails_and_the_limit_says_so(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.state.settings.automation_email = True
    sender = FakeSender()
    monkeypatch.setattr(mail, "connect", lambda kind, name, http, protocol: sender)
    ada, _, book, table, name = await setup_book(app, join)
    email_column = await add_column(app, table, "Mail", "email")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "email", "column": email_column, "subject": "Hi", "text": "Hi"}],
    )
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.state == "failed" and found.what.endswith(mail.NO_ADDRESS)
    app.state.settings.free_team_automation_emails = 0
    await add_row(ada, table, {name: "Bo", email_column: "bo@example.com"})
    await run_queued(app)
    assert sender.sent == []
    assert any(r.what == mail.USED_UP for r in await runs_of(app, auto))


async def test_email_needs_a_platform_when_the_app_has_none(app: FastAPI, join: Join) -> None:
    app.state.settings.automation_email = True
    ada, _, book, table, name = await setup_book(app, join)
    # Set after signing in: an https origin makes the session cookie secure, which the client keeps.
    app.state.settings.web_origin = "https://app.example.com"
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "email", "user_id": await id_of(app, "ada"), "subject": "Hi", "text": "Hi"}],
    )
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.what.endswith(mail.NOT_SET_UP)


async def test_a_web_step_sends_the_chosen_columns_and_keeps_only_the_status(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, str, bytes]] = []

    async def fake_send(url: str, secret: str, body: bytes) -> int:
        sent.append((url, secret, body))
        return 204

    monkeypatch.setattr(web, "send", fake_send)
    ada, _, book, table, name = await setup_book(app, join)
    made = await ok(
        ada.post(
            f"/api/books/{book}/automations",
            json={
                "title": "Hook",
                "trigger": {"kind": "row_made", "table_id": table},
                "steps": [{"kind": "web", "url": "https://example.com/hook", "columns": [name]}],
            },
        )
    )
    auto = made.json()["id"]
    await ok(ada.post(f"/api/automations/{auto}/switch", json={"turned_on": True, "test": False}))
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.what == "Sent the data to a web address, which answered 204."
    [(url, secret, body)] = sent
    assert url == "https://example.com/hook"
    assert json.loads(body)["values"] == {name: "Ana"}
    assert len(secret) > 20


@pytest.mark.parametrize(
    ("failure", "sentence"),
    [
        (
            ValueError("That address is not a public one, so nothing was sent."),
            "That address is not a public one",
        ),
        (httpx.ConnectError("refused"), "The web address could not be reached."),
    ],
)
async def test_a_web_step_that_cannot_send_fails_with_a_sentence(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch, failure: Exception, sentence: str
) -> None:
    async def failing(url: str, secret: str, body: bytes) -> int:
        raise failure

    monkeypatch.setattr(web, "send", failing)
    ada, _, book, table, name = await setup_book(app, join)
    made = await ok(
        ada.post(
            f"/api/books/{book}/automations",
            json={
                "title": "Hook",
                "trigger": {"kind": "row_made", "table_id": table},
                "steps": [{"kind": "web", "url": "https://example.com/hook"}],
            },
        )
    )
    auto = made.json()["id"]
    await ok(ada.post(f"/api/automations/{auto}/switch", json={"turned_on": True, "test": False}))
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.state == "failed" and sentence in found.what


async def test_texts_read_a_row_or_nothing(app: FastAPI, join: Join) -> None:
    ada, team, _, table, name = await setup_book(app, join)
    row = await add_row(ada, table, {name: "Ana"})
    async with app.state.sessions() as session:
        none = await texts_of(
            session, Ctx(uuid4(), UUID(team), "t", None, None, None, 0, None, False)
        )
        gone_row = await texts_of(
            session, Ctx(uuid4(), UUID(team), "t", None, UUID(table), uuid4(), 0, None, False)
        )
        found = await texts_of(
            session, Ctx(uuid4(), UUID(team), "t", None, UUID(table), UUID(row), 0, None, False)
        )
        gone_card = await texts_of(
            session, Ctx(uuid4(), UUID(team), "t", None, None, uuid4(), 0, None, False)
        )
    assert none == values.NO_TEXTS and gone_row == values.NO_TEXTS and gone_card == values.NO_TEXTS
    assert found.by_title["name"] == "Ana"


async def test_the_worker_schedules_the_tick_only_when_automations_are_on(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    puts: list[tuple[str, str]] = []

    class Recorder:
        async def put(self, name: str, cron: str, zone: str, body: str) -> None:
            puts.append((name, cron))

    monkeypatch.setattr(worker, "connect", lambda kind, name, http, protocol: Recorder())
    app.state.settings.schedule_provider = "recorder"
    await worker.schedule(services_of(app))
    assert (run.TICK, "*/5 * * * *") in puts
    puts.clear()
    app.state.settings.automations_enabled = False
    await worker.schedule(services_of(app))
    assert run.TICK not in [name for name, _ in puts]


async def test_a_change_that_does_not_fit_its_column_fails_with_the_sentence(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    due = await add_column(app, table, "Due", "date")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "change", "cells": {due: "soon"}}],
    )
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.state == "failed"
    assert found.what.startswith("Step 1 did not work: Row 1, Due: ")


# (3) an email to a person of the team goes to their address; one who left gets a sentence
async def test_an_email_to_a_person_goes_to_their_address_and_one_who_left_gets_none(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.state.settings.automation_email = True
    sender = FakeSender()
    monkeypatch.setattr(mail, "connect", lambda kind, name, http, protocol: sender)
    ada, team, book, table, name = await setup_book(app, join)
    await join("mia")
    await add(app, team, "mia", "member")
    mia = await id_of(app, "mia")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "email", "user_id": mia, "subject": "Hi", "text": "Hello"}],
    )
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [sent] = sender.sent
    assert sent.to == "mia@example.com"
    async with app.state.sessions.begin() as session:
        await session.execute(delete(TeamMember).where(TeamMember.user_id == UUID(mia)))
    await add_row(ada, table, {name: "Bo"})
    await run_queued(app)
    [failed] = [r for r in await runs_of(app, auto) if r.state == "failed"]
    assert failed.what.endswith(NO_PERSON)


# (4) a platform that refuses the email fails the run with a sentence
async def test_an_email_the_platform_refuses_fails_the_run(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Refusing:
        async def send(self, email: Email) -> None:
            raise PlatformError("email", 500)

    app.state.settings.automation_email = True
    monkeypatch.setattr(mail, "connect", lambda kind, name, http, protocol: Refusing())
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "email", "user_id": await id_of(app, "ada"), "subject": "Hi", "text": "Hi"}],
    )
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.state == "failed" and found.what.endswith(mail.NOT_SENT)


# (5) a timed automation fires only on its weekday, and only once its time has come
async def test_a_timed_run_waits_for_its_weekday_and_its_time(app: FastAPI, join: Join) -> None:
    ada, _, book, _, _ = await setup_book(app, join)
    me = await id_of(app, "ada")
    weekly = await automation(
        ada,
        book,
        {"kind": "every", "time": "09:00", "weekday": 0, "zone": "UTC"},
        [{"kind": "notify", "user_id": me, "text": "Monday"}],
    )
    await turned_on_at(app, weekly, datetime(2026, 1, 1, tzinfo=UTC))
    services = services_of(app)
    monday_early = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
    monday_late = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
    tuesday = datetime(2026, 1, 6, 10, 0, tzinfo=UTC)
    for moment in (monday_early, tuesday):
        async with app.state.sessions.begin() as session:
            found = await session.get(Automation, UUID(weekly))
            assert found is not None
            await run.fire_timed(session, services, found, moment)
    assert await runs_of(app, weekly) == []
    async with app.state.sessions.begin() as session:
        found = await session.get(Automation, UUID(weekly))
        assert found is not None
        await run.fire_timed(session, services, found, monday_late)
    assert len(await runs_of(app, weekly)) == 1


async def test_an_email_or_web_step_stops_when_its_maker_is_no_longer_an_owner(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    async def fake_send(url: str, secret: str, body: bytes) -> int:
        sent.append(url)
        return 200

    monkeypatch.setattr(web, "send", fake_send)
    ada, team, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "web", "url": "https://example.com/hook"}],
    )
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(TeamMember)
            .where(TeamMember.user_id == UUID(await id_of(app, "ada")))
            .values(role="member")
        )
    await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert found.state == "failed" and found.what.endswith(steps.NOT_OWNER)
    assert sent == []


async def test_a_pro_team_has_its_own_email_limit(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.state.settings.automation_email = True
    sender = FakeSender()
    monkeypatch.setattr(mail, "connect", lambda kind, name, http, protocol: sender)
    ada, _, book, table, name = await setup_book(app, join)
    await make_pro(app, "ada")
    email_column = await add_column(app, table, "Mail", "email")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "email", "column": email_column, "subject": "Hi", "text": "Hi"}],
    )
    app.state.settings.free_team_automation_emails = 0
    app.state.settings.pro_team_automation_emails = 1
    await add_row(ada, table, {name: "Ana", email_column: "ana@example.com"})
    await run_queued(app)
    assert len(sender.sent) == 1
    await add_row(ada, table, {name: "Bo", email_column: "bo@example.com"})
    await run_queued(app)
    assert len(sender.sent) == 1
    assert any(r.what == mail.USED_UP for r in await runs_of(app, auto))


async def test_a_give_to_someone_who_has_left_fails_the_run_with_the_sentence(
    app: FastAPI, join: Join
) -> None:
    ada, team, book, table, name = await setup_book(app, join)
    owner_column = await add_column(app, table, "Owner", "person")
    await join("bea")
    await add(app, team, "bea", "member")
    bea = await id_of(app, "bea")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "give", "user_id": bea, "column": owner_column}],
    )
    async with app.state.sessions.begin() as session:
        await session.execute(delete(TeamMember).where(TeamMember.user_id == UUID(bea)))
    row = await add_row(ada, table, {name: "Ana"})
    await run_queued(app)
    [found] = await runs_of(app, auto)
    assert (found.state, found.what) == ("failed", f"Step 1 did not work: {NO_PERSON}")
    assert owner_column not in await cells_of(app, row)
