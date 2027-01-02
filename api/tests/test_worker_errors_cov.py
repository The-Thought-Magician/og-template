"""The worker's cleanup of old error events. It runs inside work() only when ERRORS_ENABLED is on;
a failed cleanup is logged by the kind of its error and the next run still happens; the wait
between runs is an hour in the app and is shortened here."""

import asyncio
import logging
from datetime import datetime
from typing import cast

import httpx
import pytest
from fastapi import FastAPI

from app import worker
from app.config import Settings
from app.jobs import Services
from app.platforms.queue import Queue, Received


class IdleQueue:
    """A queue with nothing in it: the relay and the receive step find no work."""

    async def receive(self, count: int, *, wait: int, hold: int) -> list[Received]:
        return []


def _services(app: FastAPI, settings: Settings, errors: bool) -> Services:
    settings.errors_enabled = errors
    return Services(app.state.sessions, httpx.AsyncClient(), settings)


async def test_work_cleans_old_error_events_only_when_errors_are_on(
    app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    cleaned: list[datetime] = []
    stop = asyncio.Event()

    async def forget(session: object, conf: object, now: datetime) -> None:
        cleaned.append(now)
        stop.set()

    monkeypatch.setattr(worker, "forget_old", forget)
    services = _services(app, settings, errors=True)
    await asyncio.wait_for(worker.work(services, cast(Queue, IdleQueue()), stop), 5)
    assert len(cleaned) == 1


async def test_work_does_not_clean_error_events_when_errors_are_off(
    app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    cleaned: list[datetime] = []
    stop = asyncio.Event()

    async def forget(session: object, conf: object, now: datetime) -> None:
        cleaned.append(now)

    monkeypatch.setattr(worker, "forget_old", forget)
    services = _services(app, settings, errors=False)

    async def stop_soon() -> None:
        await asyncio.sleep(0.05)
        stop.set()

    await asyncio.gather(worker.work(services, cast(Queue, IdleQueue()), stop), stop_soon())
    assert cleaned == []


async def test_failed_cleanup_is_logged_by_kind_and_tried_again(
    app: FastAPI,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[int] = []
    stop = asyncio.Event()

    async def forget(session: object, conf: object, now: datetime) -> None:
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            raise RuntimeError("the database is away")
        stop.set()

    monkeypatch.setattr(worker, "forget_old", forget)
    monkeypatch.setattr(worker, "FORGET_SECONDS", 0.01)
    caplog.set_level(logging.ERROR, logger=worker.log.name)
    services = _services(app, settings, errors=True)
    await asyncio.wait_for(worker.forget_errors(services, stop), 5)
    assert calls == [1, 2]
    assert "error cleanup failed: RuntimeError" in caplog.text
    assert "database is away" not in caplog.text
