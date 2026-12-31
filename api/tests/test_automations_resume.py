"""Runs that are tried again: a done step is never done twice, a step that sends is marked
before it goes, a stuck run is queued again by the tick, and an unexpected error ends the run
with a sentence that holds none of its text."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_automations_runs import (
    add_column,
    add_row,
    automation,
    id_of,
    runs_of,
    services_of,
    setup_book,
)
from test_teams import Join

from app.automations import run, web
from app.automations.hooks import RUN_JOB
from app.automations.run import Started, perform, tick
from app.automations.steps import NO_MAKER, NOT_MEMBER, NOT_OWNER
from app.config import Settings
from app.models import AutomationRun, JobOutbox, Notice, TeamMember


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.automations_enabled = True
    return settings


async def stuck(app: FastAPI, auto: str, minutes: int) -> None:
    """Makes the automation's run look as if it was left running for this many minutes."""
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(AutomationRun)
            .where(AutomationRun.automation_id == UUID(auto))
            .values(state="running", started_at=datetime.now(UTC) - timedelta(minutes=minutes))
        )


async def outbox_bodies(app: FastAPI) -> list[str]:
    """The jobs waiting to be sent, emptied first so that only what the tick adds is seen."""
    async with app.state.sessions.begin() as session:
        bodies = list(await session.scalars(select(JobOutbox.body)))
        await session.execute(delete(JobOutbox))
    return bodies


async def notes_of(app: FastAPI) -> list[str]:
    async with app.state.sessions() as session:
        return list(await session.scalars(select(Notice.text)))


async def test_each_step_that_writes_saves_its_progress_with_its_change(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    me = str(await id_of(app, "ada"))
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [
            {"kind": "notify", "user_id": me, "text": "one"},
            {"kind": "notify", "user_id": me, "text": "two"},
        ],
    )
    await add_row(ada, table, {name: "Ana"})
    [queued] = await runs_of(app, auto)
    await perform(services_of(app), queued.id)
    [found] = await runs_of(app, auto)
    assert found.state == "done"
    assert found.steps_done == 2
    assert found.what == "Told a person in the app. Told a person in the app."


async def test_a_run_goes_on_after_the_steps_already_done(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    me = str(await id_of(app, "ada"))
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [
            {"kind": "notify", "user_id": me, "text": "first"},
            {"kind": "notify", "user_id": me, "text": "second"},
        ],
    )
    await add_row(ada, table, {name: "Ana"})
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(AutomationRun)
            .where(AutomationRun.automation_id == UUID(auto))
            .values(steps_done=1, what="Told a person in the app.")
        )
    await stuck(app, auto, 20)
    await perform(services_of(app), UUID(str((await runs_of(app, auto))[0].id)))
    [found] = await runs_of(app, auto)
    assert found.state == "done"
    assert await notes_of(app) == ["second"]
    assert found.what == "Told a person in the app. Told a person in the app."


async def test_a_stuck_running_run_is_queued_again_by_the_tick(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": await id_of(app, "ada"), "text": "x"}],
    )
    await add_row(ada, table, {name: "Ana"})
    [queued] = await runs_of(app, auto)
    await stuck(app, auto, 20)
    await outbox_bodies(app)
    await tick(services_of(app), {})
    bodies = await outbox_bodies(app)
    assert any(str(queued.id) in body and RUN_JOB in body for body in bodies)


async def test_a_stuck_queued_run_is_queued_again_by_the_tick(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": await id_of(app, "ada"), "text": "x"}],
    )
    await add_row(ada, table, {name: "Ana"})
    [queued] = await runs_of(app, auto)
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(AutomationRun)
            .where(AutomationRun.id == queued.id)
            .values(created_at=datetime.now(UTC) - timedelta(minutes=20))
        )
    await outbox_bodies(app)
    await tick(services_of(app), {})
    bodies = await outbox_bodies(app)
    assert any(str(queued.id) in body and RUN_JOB in body for body in bodies)


async def test_a_run_that_is_new_or_running_for_less_than_fifteen_minutes_is_not_queued_again(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": await id_of(app, "ada"), "text": "x"}],
    )
    await add_row(ada, table, {name: "Ana"})
    [queued] = await runs_of(app, auto)
    await stuck(app, auto, 5)
    await outbox_bodies(app)
    await tick(services_of(app), {})
    bodies = await outbox_bodies(app)
    assert not any(str(queued.id) in body for body in bodies)


async def test_an_unexpected_error_ends_the_run_with_a_sentence_and_no_text_of_the_error(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": await id_of(app, "ada"), "text": "x"}],
    )
    await add_row(ada, table, {name: "Ana"})

    async def broken(*args: object, **kwargs: object) -> str:
        raise RuntimeError("the secret of Ana")

    monkeypatch.setattr(run, "run_step", broken)
    await perform(services_of(app), UUID(str((await runs_of(app, auto))[0].id)))
    [found] = await runs_of(app, auto)
    assert found.state == "failed"
    assert found.what == run.UNEXPECTED
    assert "secret" not in found.what


async def test_a_viewer_who_made_a_give_step_stops_it_before_it_gives(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    owner = await add_column(app, table, "Owner", "person")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "give", "user_id": await id_of(app, "ada"), "column": owner}],
    )
    await add_row(ada, table, {name: "Ana"})
    await set_role_of(app, "ada", "viewer")
    await perform(services_of(app), UUID(str((await runs_of(app, auto))[0].id)))
    [found] = await runs_of(app, auto)
    assert found.state == "failed"
    assert found.what.endswith(NOT_MEMBER)


async def test_a_web_step_is_marked_before_it_is_sent_and_is_never_sent_twice(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "web", "url": "https://example.com/hook", "columns": []}],
    )
    await add_row(ada, table, {name: "Ana"})
    sent: list[str] = []

    async def cut_off(url: str, secret: str, body: bytes) -> int:
        sent.append(url)
        raise asyncio.CancelledError()

    monkeypatch.setattr(web, "send", cut_off)
    with pytest.raises(asyncio.CancelledError):
        await perform(services_of(app), UUID(str((await runs_of(app, auto))[0].id)))
    [found] = await runs_of(app, auto)
    assert found.state == "running"
    assert found.steps_done == 1
    assert found.what == run.MAY_NOT_BE_SENT.format(number=1)

    await stuck(app, auto, 20)

    async def counted(url: str, secret: str, body: bytes) -> int:
        sent.append(url)
        return 204

    monkeypatch.setattr(web, "send", counted)
    await perform(services_of(app), UUID(str(found.id)))
    [again] = await runs_of(app, auto)
    assert again.state == "done"
    assert len(sent) == 1
    assert again.what == run.MAY_NOT_BE_SENT.format(number=1)


async def set_role_of(app: FastAPI, name: str, role: str) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(TeamMember)
            .where(TeamMember.user_id == UUID(await id_of(app, name)))
            .values(role=role)
        )


async def test_a_viewer_who_made_an_automation_stops_it_before_its_next_step(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": await id_of(app, "ada"), "text": "x"}],
    )
    await add_row(ada, table, {name: "Ana"})
    await set_role_of(app, "ada", "viewer")
    await perform(services_of(app), UUID(str((await runs_of(app, auto))[0].id)))
    [found] = await runs_of(app, auto)
    assert found.state == "failed"
    assert found.what.endswith(NOT_MEMBER)
    assert await notes_of(app) == []


async def test_a_maker_who_left_the_team_stops_the_automation(app: FastAPI, join: Join) -> None:
    ada, team, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": await id_of(app, "ada"), "text": "x"}],
    )
    await add_row(ada, table, {name: "Ana"})
    async with app.state.sessions.begin() as session:
        await session.execute(
            delete(TeamMember).where(TeamMember.user_id == UUID(await id_of(app, "ada")))
        )
    await perform(services_of(app), UUID(str((await runs_of(app, auto))[0].id)))
    [found] = await runs_of(app, auto)
    assert found.state == "failed"
    assert found.what.endswith(NO_MAKER)


async def test_a_member_who_made_a_web_step_cannot_send_it(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "web", "url": "https://example.com/hook", "columns": []}],
    )
    await add_row(ada, table, {name: "Ana"})
    await set_role_of(app, "ada", "member")
    await perform(services_of(app), UUID(str((await runs_of(app, auto))[0].id)))
    [found] = await runs_of(app, auto)
    assert found.state == "failed"
    assert found.what.endswith(NOT_OWNER)


async def test_a_job_whose_run_has_moved_on_writes_nothing(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another job did the first step while this one was starting, so this one does nothing."""
    ada, _, book, table, name = await setup_book(app, join)
    me = await id_of(app, "ada")
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [
            {"kind": "notify", "user_id": me, "text": "first"},
            {"kind": "notify", "user_id": me, "text": "second"},
        ],
    )
    await add_row(ada, table, {name: "Ana"})
    [queued] = await runs_of(app, auto)
    started_before = run.start

    async def start_then_moved(session: AsyncSession, run_id: UUID) -> Started | None:
        started = await started_before(session, run_id)
        await session.execute(
            update(AutomationRun).where(AutomationRun.id == run_id).values(steps_done=1)
        )
        return started

    monkeypatch.setattr(run, "start", start_then_moved)
    await perform(services_of(app), queued.id)
    assert await notes_of(app) == []
    [found] = await runs_of(app, auto)
    assert found.state == "running"


async def test_saving_progress_refreshes_the_time_so_a_run_still_going_is_not_queued_again(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await setup_book(app, join)
    auto = await automation(
        ada,
        book,
        {"kind": "row_made", "table_id": table},
        [{"kind": "notify", "user_id": await id_of(app, "ada"), "text": "x"}],
    )
    await add_row(ada, table, {name: "Ana"})
    [queued] = await runs_of(app, auto)
    await stuck(app, auto, 20)
    async with app.state.sessions.begin() as session:
        await run.progress(session, queued.id, 1, ["Told a person in the app."])
    [found] = await runs_of(app, auto)
    assert found.started_at is not None
    assert datetime.now(UTC) - found.started_at < timedelta(minutes=1)
    assert (found.steps_done, found.what) == (1, "Told a person in the app.")
