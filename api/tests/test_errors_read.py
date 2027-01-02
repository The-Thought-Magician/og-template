"""The owner's error screens' reads and changes, with a real database: the release and text filters,
a refused status, and the retention that the worker runs."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.errors import read
from app.errors.tables_errors import ErrorEvent, ErrorGroup, ErrorProject

NOW = datetime(2026, 12, 30, 8, tzinfo=UTC)


def _group(project_id: uuid.UUID, title: str, seen: datetime, release: str | None) -> ErrorGroup:
    return ErrorGroup(
        project_id=project_id,
        fingerprint=uuid.uuid4().hex,
        title=title,
        kind="ValueError",
        level="error",
        first_seen=seen,
        last_seen=seen,
        last_release=release,
    )


def _event(project_id: uuid.UUID, group_id: uuid.UUID, received: datetime) -> ErrorEvent:
    return ErrorEvent(
        project_id=project_id,
        group_id=group_id,
        event_id=uuid.uuid4().hex,
        occurred_at=received,
        received_at=received,
        level="error",
    )


async def _project(app: FastAPI) -> uuid.UUID:
    async with app.state.sessions.begin() as session:
        project = ErrorProject(name="web", public_key=uuid.uuid4().hex, created_at=NOW)
        session.add(project)
        await session.flush()
        return project.id


async def test_groups_filter_by_release_and_by_words(app: FastAPI) -> None:
    project = await _project(app)
    async with app.state.sessions.begin() as session:
        session.add_all(
            [
                _group(project, "Cart total is wrong", NOW, "2.0"),
                _group(project, "Login failed", NOW - timedelta(hours=1), "1.0"),
                _group(project, "Cart is empty", NOW - timedelta(hours=2), "2.0"),
            ]
        )
    async with app.state.sessions() as session:
        by_release, _ = await read.groups(session, project, release="2.0")
        by_words, _ = await read.groups(session, project, text="cart")
    assert sorted(group.title for group in by_release) == ["Cart is empty", "Cart total is wrong"]
    assert sorted(group.title for group in by_words) == ["Cart is empty", "Cart total is wrong"]


async def test_a_status_outside_the_three_is_refused_before_any_change(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        with pytest.raises(ValueError, match="open, resolved or ignored"):
            await read.set_status(session, uuid.uuid4(), "deleted")


async def test_retention_removes_old_events_then_the_groups_left_with_none(app: FastAPI) -> None:
    project = await _project(app)
    old = NOW - timedelta(days=200)
    async with app.state.sessions.begin() as session:
        old_group = _group(project, "Old", old, None)
        fresh_group = _group(project, "Fresh", NOW, None)
        session.add_all([old_group, fresh_group])
        await session.flush()
        session.add_all(
            [
                _event(project, old_group.id, old),
                _event(project, fresh_group.id, NOW),
            ]
        )
    async with app.state.sessions() as session:
        removed = await read.forget_old(session, app.state.settings, NOW)
    assert removed == 1
    async with app.state.sessions() as session:
        titles = sorted(await session.scalars(select(ErrorGroup.title)))
        events = list(await session.scalars(select(ErrorEvent.group_id)))
    assert titles == ["Fresh"]
    assert len(events) == 1
