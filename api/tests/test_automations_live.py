"""An automated change tells the open pages of its book, as a person's change does, and the
notices that are 30 days old are removed by the clean-up."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from live_fake import Silent
from sqlalchemy import select
from test_automations_runs import add_row, automation, id_of, runs_of, setup_book
from test_boards import lists_of, make_board
from test_tables_books import column_named
from test_teams import Join

from app.automations.run import perform, tick
from app.config import Settings
from app.jobs import Services
from app.live import Live
from app.models import Notice


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.boards_enabled = True
    settings.automations_enabled = True
    return settings


async def test_an_automated_change_tells_the_open_pages_of_its_book(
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
    silent = Silent()
    services = Services(app.state.sessions, app.state.http, app.state.settings, live=Live(silent))
    [queued] = await runs_of(app, auto)
    await perform(services, queued.id)
    channel = silent.user_channel(await id_of(app, "ada"))
    assert silent.sent == [(channel, "changed", {"kind": "book", "id": book})]


async def test_an_automated_card_tells_the_open_pages_of_its_board(
    app: FastAPI, join: Join
) -> None:
    ada, team, book, table, name = await setup_book(app, join)
    board = await make_board(ada, team)
    first = (await lists_of(ada, board))[0]
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "make_card", "list_id": first, "title": "Follow up"}],
    )
    await add_row(ada, table, {name: "Ana"})
    silent = Silent()
    services = Services(app.state.sessions, app.state.http, app.state.settings, live=Live(silent))
    [queued] = await runs_of(app, auto)
    await perform(services, queued.id)
    channel = silent.user_channel(await id_of(app, "ada"))
    assert silent.sent == [(channel, "changed", {"kind": "board", "id": board})]


async def test_a_step_that_tells_nobody_sends_no_live_update(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": await id_of(app, "ada"), "text": "x"}],
    )
    await add_row(ada, table, {name: "Ana"})
    silent = Silent()
    services = Services(app.state.sessions, app.state.http, app.state.settings, live=Live(silent))
    [queued] = await runs_of(app, auto)
    await perform(services, queued.id)
    assert silent.sent == []


async def test_the_clean_up_removes_notices_older_than_thirty_days(
    app: FastAPI, join: Join
) -> None:
    ada, team, _, _, _ = await setup_book(app, join)
    me = UUID(await id_of(app, "ada"))
    async with app.state.sessions.begin() as session:
        session.add(
            Notice(
                user_id=me,
                team_id=UUID(team),
                text="old",
                created_at=datetime.now(UTC) - timedelta(days=40),
            )
        )
        session.add(Notice(user_id=me, team_id=UUID(team), text="new"))
    await tick(Services(app.state.sessions, app.state.http, app.state.settings), {})
    async with app.state.sessions() as session:
        texts = list(await session.scalars(select(Notice.text)))
    assert texts == ["new"]
