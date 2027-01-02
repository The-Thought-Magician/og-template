"""The app's own crashes kept as error events: the oldest project that is not revoked gets them,
with no project nothing is kept, and a failure while keeping is logged and never raised."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.errors import capture, store
from app.errors.tables_errors import ErrorEvent, ErrorGroup, ErrorProject

NOW = datetime(2026, 12, 30, 8, tzinfo=UTC)


def _boom() -> ValueError:
    """A crash with a traceback, so that it has frames."""
    try:
        raise ValueError("the shelf is empty")
    except ValueError as error:
        return error


async def _project(app: FastAPI, name: str, created: datetime, revoked: datetime | None) -> None:
    async with app.state.sessions.begin() as session:
        session.add(
            ErrorProject(
                name=name,
                public_key=uuid4().hex,
                created_at=created,
                revoked_at=revoked,
            )
        )


async def _counts(app: FastAPI) -> tuple[int, int]:
    async with app.state.sessions() as session:
        groups = await session.scalar(select(func.count()).select_from(ErrorGroup))
        events = await session.scalar(select(func.count()).select_from(ErrorEvent))
    return groups or 0, events or 0


async def test_a_crash_with_no_project_is_dropped_and_nothing_is_raised(app: FastAPI) -> None:
    await capture.capture_crash(app.state.sessions, app.state.settings, "/x", _boom())
    assert await _counts(app) == (0, 0)


async def test_a_crash_is_kept_as_one_event_with_its_route(app: FastAPI) -> None:
    await _project(app, "web", NOW, None)
    await capture.capture_crash(app.state.sessions, app.state.settings, "/x", _boom())
    assert await _counts(app) == (1, 1)
    async with app.state.sessions() as session:
        event = await session.scalar(select(ErrorEvent))
        group = await session.scalar(select(ErrorGroup))
    assert event is not None and group is not None
    assert group.kind == "ValueError"
    assert event.data["tags"]["route"] == "/x"
    assert group.title == "ValueError: the shelf is empty"
    frames = event.data["exception"]["frames"]
    assert frames and frames[-1]["function"] == "_boom"


async def test_a_long_route_is_cut_to_200_characters(app: FastAPI) -> None:
    await _project(app, "web", NOW, None)
    await capture.capture_crash(app.state.sessions, app.state.settings, "r" * 300, _boom())
    async with app.state.sessions() as session:
        event = await session.scalar(select(ErrorEvent))
    assert event is not None
    assert event.data["tags"]["route"] == "r" * 200


async def test_the_oldest_project_that_is_not_revoked_gets_the_crash(app: FastAPI) -> None:
    await _project(app, "old and revoked", NOW - timedelta(days=3), NOW)
    await _project(app, "kept", NOW - timedelta(days=2), None)
    await _project(app, "newer", NOW - timedelta(days=1), None)
    await capture.capture_crash(app.state.sessions, app.state.settings, "/x", _boom())
    async with app.state.sessions() as session:
        project = await session.scalar(select(ErrorProject).where(ErrorProject.name == "kept"))
        newer = await session.scalar(select(ErrorProject).where(ErrorProject.name == "newer"))
        event = await session.scalar(select(ErrorEvent))
    assert project is not None and newer is not None and event is not None
    assert event.project_id == project.id
    assert event.project_id != newer.id


async def test_a_failure_while_keeping_is_logged_and_not_raised(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await _project(app, "web", NOW, None)

    async def broken_save(*_args: object) -> bool:
        raise RuntimeError("the database is down")

    monkeypatch.setattr(store, "save", broken_save)
    with caplog.at_level(logging.ERROR, logger="app.errors"):
        await capture.capture_crash(app.state.sessions, app.state.settings, "/x", _boom())
    assert "could not be kept as an error event" in caplog.text
    assert await _counts(app) == (0, 0)
