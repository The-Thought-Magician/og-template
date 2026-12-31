"""Timed triggers and the moment an automation was turned on: one turned on after its time today
waits for the next time, a date one turned on today waits for tomorrow, and turning it on again
keeps the first moment."""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from test_automations_runs import (
    add_column,
    add_row,
    automation,
    id_of,
    runs_of,
    services_of,
    setup_book,
    turned_on_at,
)
from test_tables_books import ok
from test_teams import Join

from app import models
from app.automations import run
from app.config import Settings
from app.models import Automation


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.boards_enabled = True
    settings.automations_enabled = True
    return settings


async def fire(app: FastAPI, auto: str, moment: datetime) -> None:
    async with app.state.sessions.begin() as session:
        found = await session.get(Automation, UUID(auto))
        assert found is not None
        await run.fire_timed(session, services_of(app), found, moment)


async def test_a_daily_automation_turned_on_after_its_time_waits_for_the_next_day(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, _, _ = await setup_book(app, join)
    me = await id_of(app, "ada")
    daily = await automation(
        ada,
        book,
        {"kind": "every", "time": "09:00", "zone": "UTC"},
        [{"kind": "notify", "user_id": me, "text": "Morning"}],
    )
    await turned_on_at(app, daily, datetime(2026, 1, 5, 9, 30, tzinfo=UTC))
    await fire(app, daily, datetime(2026, 1, 5, 10, 0, tzinfo=UTC))
    assert await runs_of(app, daily) == []
    await fire(app, daily, datetime(2026, 1, 6, 9, 30, tzinfo=UTC))
    assert len(await runs_of(app, daily)) == 1


async def test_a_daily_automation_turned_on_before_its_time_fires_at_it(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, _, _ = await setup_book(app, join)
    me = await id_of(app, "ada")
    daily = await automation(
        ada,
        book,
        {"kind": "every", "time": "09:00", "zone": "UTC"},
        [{"kind": "notify", "user_id": me, "text": "Morning"}],
    )
    await turned_on_at(app, daily, datetime(2026, 1, 5, 8, 0, tzinfo=UTC))
    await fire(app, daily, datetime(2026, 1, 5, 9, 30, tzinfo=UTC))
    assert len(await runs_of(app, daily)) == 1


async def test_a_date_automation_turned_on_today_waits_for_tomorrow(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    due = await add_column(app, table, "Due", "date")
    me = await id_of(app, "ada")
    dated = await automation(
        ada,
        book,
        {"kind": "date_arrives", "table_id": table, "column": due, "zone": "UTC"},
        [{"kind": "notify", "user_id": me, "text": "Due"}],
    )
    await add_row(ada, table, {name: "Ana", due: "2026-01-06"})
    await turned_on_at(app, dated, datetime(2026, 1, 5, 8, 0, tzinfo=UTC))
    await fire(app, dated, datetime(2026, 1, 5, 12, 0, tzinfo=UTC))
    assert await runs_of(app, dated) == []
    await fire(app, dated, datetime(2026, 1, 6, 12, 0, tzinfo=UTC))
    assert len(await runs_of(app, dated)) == 1


async def moment_of(app: FastAPI, auto: str) -> datetime | None:
    async with app.state.sessions() as session:
        found = await session.get(models.Automation, UUID(auto))
    assert found is not None
    return found.turned_on_at


async def switch(client: AsyncClient, auto: str, turned_on: bool) -> None:
    await ok(
        client.post(f"/api/automations/{auto}/switch", json={"turned_on": turned_on, "test": False})
    )


async def test_turning_on_again_keeps_the_first_moment_and_turning_on_after_off_makes_a_new_one(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, _, _ = await setup_book(app, join)
    daily = await automation(
        ada,
        book,
        {"kind": "every", "time": "09:00", "zone": "UTC"},
        [{"kind": "notify", "user_id": await id_of(app, "ada"), "text": "Morning"}],
    )
    old = datetime(2026, 1, 1, tzinfo=UTC)
    await turned_on_at(app, daily, old)
    await switch(ada, daily, True)
    assert await moment_of(app, daily) == old
    await switch(ada, daily, False)
    assert await moment_of(app, daily) == old
    await switch(ada, daily, True)
    newer = await moment_of(app, daily)
    assert newer is not None and newer > old
