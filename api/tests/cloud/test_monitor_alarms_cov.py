"""Alarm paths of the shared monitor code that no other test reaches: an evaluation period outside
10 to 86400 seconds is refused when the alarm is made; an action that sends an email or calls a web
address goes through the push queue with that address, and a push the queue refuses is logged
without losing the change; an alarm that is gone before its turn is left alone; and the history
window keeps only the rows between its start and end, newest first up to the limit."""

import logging
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Never, cast

import pytest
from fastapi import FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor import alarms
from app.cloud.monitor.alarms import Action
from app.cloud.monitor.common import Problem
from app.cloud.topics import push as topic_push
from app.config import Settings
from app.models import CloudAlarm, CloudAlarmHistory

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


def _alarm() -> CloudAlarm:
    return CloudAlarm(
        cloud="google",
        scope="projects/p",
        name="cpu",
        settings={"period": 60},
        state="ok",
        reason="",
        changed_at=NOW,
        evaluate_at=NOW,
    )


async def test_evaluation_period_outside_ten_to_a_day_is_refused(
    app: FastAPI, settings: Settings
) -> None:
    async with app.state.sessions() as session:
        with pytest.raises(Problem, match="10 to 86400 seconds"):
            await alarms.make(
                session,
                "google",
                "projects/p",
                "cpu",
                settings_json={"period": 5},
                actions=[],
                server=settings,
                now=NOW,
            )


async def test_email_action_is_sent_through_the_push_queue(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    sent: list[dict[str, object]] = []

    async def enqueue(session: object, **kwargs: object) -> None:
        sent.append(kwargs)

    monkeypatch.setattr(topic_push, "enqueue", enqueue)
    session = cast(AsyncSession, object())
    await alarms._dispatch(
        session, _alarm(), Action("email", "ops@example.com"), b"{}", NOW, settings
    )
    assert sent[0]["request"] == {"email": "ops@example.com"}
    assert sent[0]["cloud"] == "google"


async def test_push_action_is_called_through_the_push_queue(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    sent: list[dict[str, object]] = []

    async def enqueue(session: object, **kwargs: object) -> None:
        sent.append(kwargs)

    monkeypatch.setattr(topic_push, "enqueue", enqueue)
    session = cast(AsyncSession, object())
    await alarms._dispatch(
        session, _alarm(), Action("push", "https://hooks.example.com/x"), b"{}", NOW, settings
    )
    assert sent[0]["request"] == {"url": "https://hooks.example.com/x"}


async def test_push_the_queue_refuses_is_logged_and_the_change_is_kept(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    async def enqueue(session: object, **kwargs: object) -> None:
        raise topic_push.PushRefused("the address is not allowed")

    monkeypatch.setattr(topic_push, "enqueue", enqueue)
    caplog.set_level(logging.ERROR, logger=alarms.log.name)
    session = cast(AsyncSession, object())
    await alarms._dispatch(
        session, _alarm(), Action("email", "ops@example.com"), b"{}", NOW, settings
    )
    assert "alarm action refused: the address is not allowed" in caplog.text


async def test_alarm_that_is_gone_before_its_turn_is_left_alone(
    app: FastAPI, settings: Settings
) -> None:
    await alarms._evaluate_one(app.state.sessions, 987_654_321, NOW, settings)


async def test_failed_look_at_an_alarm_deleted_meanwhile_logs_the_error_and_writes_nothing(
    app: FastAPI,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    real: alarms.Sessions = app.state.sessions
    async with real() as session:
        alarm = await alarms.make(
            session,
            "google",
            "projects/gone",
            "cpu",
            settings_json={"period": 60},
            actions=[],
            server=settings,
            now=NOW,
        )
        alarm_id = alarm.id
        await session.commit()

    async def broken(session: AsyncSession, alarm: CloudAlarm, now: datetime) -> Never:
        raise RuntimeError("boom")

    monkeypatch.setitem(alarms.EVALUATORS, "google", broken)

    @asynccontextmanager
    async def deleted_then_begin() -> AsyncIterator[AsyncSession]:
        async with real.begin() as session:
            await session.execute(delete(CloudAlarm).where(CloudAlarm.id == alarm_id))
        async with real.begin() as session:
            yield session

    class DeletedMeanwhile:
        """The first transaction is the real one; by the time the failure is recorded, the
        alarm has been deleted by another transaction."""

        def __init__(self) -> None:
            self.opened = 0

        def begin(self) -> AbstractAsyncContextManager[AsyncSession]:
            self.opened += 1
            return real.begin() if self.opened == 1 else deleted_then_begin()

    caplog.set_level(logging.ERROR)
    await alarms._evaluate_one(cast(alarms.Sessions, DeletedMeanwhile()), alarm_id, NOW, settings)

    assert "alarm evaluation failed: RuntimeError" in caplog.text
    async with real() as session:
        assert await session.get(CloudAlarm, alarm_id) is None


async def test_history_window_keeps_rows_between_start_and_end(
    app: FastAPI, settings: Settings
) -> None:
    async with app.state.sessions() as session:
        alarm = await alarms.make(
            session,
            "google",
            "projects/history",
            "cpu",
            settings_json={"period": 60},
            actions=[],
            server=settings,
            now=NOW,
        )
        for hours in (1, 2, 3):
            session.add(
                CloudAlarmHistory(
                    alarm_id=alarm.id,
                    at=NOW + timedelta(hours=hours),
                    from_state="ok",
                    to_state="alarm",
                )
            )
        await session.commit()
        window = await alarms.history(
            session,
            alarm,
            start=NOW + timedelta(hours=2),
            end=NOW + timedelta(hours=3),
            limit=10,
        )
        everything = await alarms.history(session, alarm, start=None, end=None, limit=2)
    assert [row.at for row in window] == [NOW + timedelta(hours=2)]
    assert [row.at for row in everything] == [NOW + timedelta(hours=2), NOW + timedelta(hours=3)]
