import asyncio
import json
import logging
import runpy
import signal
import sys
from collections.abc import Iterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app import jobs, worker
from app.config import Settings
from app.jobs import Services, enqueue, job
from app.models import JobOutbox
from app.platforms import PlatformError
from app.platforms.queue import Received

DONE: list[object] = []


@job("test-note")
async def note(services: Services, data: dict[str, object]) -> None:
    DONE.append(data["text"])


@job("test-break")
async def broken(services: Services, data: dict[str, object]) -> None:
    raise RuntimeError("private")


@job("test-slow")
async def slow(services: Services, data: dict[str, object]) -> None:
    await asyncio.sleep(60)


class FakeQueue:
    def __init__(self) -> None:
        self.waiting: list[Received] = []
        self.finished: list[str] = []
        self.retried: list[tuple[str, int]] = []
        self.away = False
        self.stop: asyncio.Event | None = None
        self.stop_while_receiving = False

    def check(self) -> None:
        if self.away:
            raise PlatformError("Fake", 503)

    async def send_many(self, bodies: list[str]) -> None:
        self.check()
        for body in bodies:
            self.waiting.append(Received(body, str(len(self.waiting)), 1))

    async def send(self, body: str) -> None:
        await self.send_many([body])

    async def receive(self, count: int, *, wait: int, hold: int) -> list[Received]:
        self.check()
        if self.stop and self.stop_while_receiving:
            self.stop.set()
        taken, self.waiting = self.waiting[:count], self.waiting[count:]
        if not taken:
            await asyncio.sleep(0.01)
        return taken

    async def finish(self, message: Received) -> None:
        self.check()
        self.finished.append(message.receipt)

    async def retry_later(self, message: Received, seconds: int) -> None:
        self.retried.append((message.body, seconds))


@pytest.fixture
def done() -> Iterator[list[object]]:
    DONE.clear()
    yield DONE


@pytest.fixture
def services(app: FastAPI, settings: Settings) -> Services:
    return Services(app.state.sessions, httpx.AsyncClient(), settings)


async def outbox(services: Services) -> int:
    async with services.sessions() as session:
        return await session.scalar(select(func.count()).select_from(JobOutbox)) or 0


async def queue_job(services: Services, name: str, **data: object) -> None:
    async with services.sessions.begin() as session:
        enqueue(session, name, data)


async def test_a_job_is_queued_only_when_the_change_is_saved(services: Services) -> None:
    async with services.sessions() as session:
        enqueue(session, "test-note", {"text": "no"})
        await session.flush()
        await session.rollback()
    assert await outbox(services) == 0
    await queue_job(services, "test-note", text="yes")
    assert await outbox(services) == 1


def test_a_name_that_is_no_job_is_refused_at_once(services: Services) -> None:
    with pytest.raises(ValueError, match="no job"):
        enqueue(services.sessions(), "test-absent", {})


def test_two_jobs_cannot_share_a_name() -> None:
    with pytest.raises(ValueError, match="already"):
        job("test-note")(note)


async def test_the_outbox_is_emptied_into_the_queue(services: Services) -> None:
    for text in ("a", "b"):
        await queue_job(services, "test-note", text=text)
    queue = FakeQueue()
    queue.away = True
    with pytest.raises(PlatformError):
        await worker.relay(services.sessions, queue)
    assert await outbox(services) == 2
    queue.away = False
    assert await worker.relay(services.sessions, queue) == 2
    assert await worker.relay(services.sessions, queue) == 0
    assert await outbox(services) == 0
    assert [json.loads(m.body)["data"]["text"] for m in queue.waiting] == ["a", "b"]


async def test_a_job_that_worked_is_finished(services: Services, done: list[object]) -> None:
    queue = FakeQueue()
    await queue.send(jobs.message("test-note", {"text": "hello"}))
    await worker.perform(services, queue, queue.waiting[0])
    assert done == ["hello"] and queue.finished == ["0"] and queue.retried == []


@pytest.mark.parametrize(
    "body",
    [
        jobs.message("test-break", {}),
        jobs.message("test-slow", {}),
        jobs.message("test-gone", {}),
        "not json",
        "[]",
    ],
)
async def test_a_job_that_failed_comes_back(
    services: Services, body: str, caplog: pytest.LogCaptureFixture
) -> None:
    services.settings.jobs_timeout_seconds = 0
    queue = FakeQueue()
    await worker.perform(services, queue, Received(body, "r", 1))
    assert queue.finished == [] and queue.retried == [(body, 10)]
    assert "private" not in caplog.text


@pytest.mark.parametrize(("attempts", "wait"), [(0, 10), (2, 20), (5, 160), (40, 900)])
async def test_each_retry_waits_longer(services: Services, attempts: int, wait: int) -> None:
    queue = FakeQueue()
    await worker.perform(services, queue, Received("not json", "r", attempts))
    assert queue.retried == [("not json", wait)]


async def test_a_queue_that_is_away_loses_nothing(
    services: Services, done: list[object], caplog: pytest.LogCaptureFixture
) -> None:
    queue = FakeQueue()
    queue.away = True
    await worker.perform(services, queue, Received(jobs.message("test-note", {"text": 1}), "r", 1))
    assert done == [1] and queue.finished == []
    assert "Fake 503" in caplog.text


async def test_the_worker_runs_until_stopped(services: Services, done: list[object]) -> None:
    queue, stop = FakeQueue(), asyncio.Event()
    running = asyncio.create_task(worker.work(services, queue, stop))
    await queue_job(services, "test-note", text="later")
    for _ in range(300):
        if queue.finished:
            break
        await asyncio.sleep(0.02)
    stop.set()
    await asyncio.wait_for(running, 5)
    assert done == ["later"]


async def test_the_worker_tries_again_when_a_step_fails(
    services: Services, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(worker, "PAUSE", 0.01)
    queue, stop = FakeQueue(), asyncio.Event()
    queue.away = True
    await queue_job(services, "test-note", text="x")
    running = asyncio.create_task(worker.work(services, queue, stop))
    await asyncio.sleep(0.2)
    stop.set()
    await asyncio.wait_for(running, 5)
    assert "relay failed: Fake 503" in caplog.text
    assert "receive failed: Fake 503" in caplog.text
    assert await outbox(services) == 1


async def test_a_message_that_arrives_while_stopping_is_given_back(
    services: Services, done: list[object]
) -> None:
    queue, stop = FakeQueue(), asyncio.Event()
    body = jobs.message("test-note", {"text": "x"})
    await queue.send(body)
    queue.stop, queue.stop_while_receiving = stop, True
    await asyncio.wait_for(worker.work(services, queue, stop), 5)
    assert done == [] and queue.retried == [(body, 0)]


class FakeScheduler:
    def __init__(self) -> None:
        self.made: list[tuple[str, str, str, str]] = []

    async def put(self, name: str, cron: str, timezone: str, body: str) -> None:
        self.made.append((name, cron, timezone, body))

    async def delete(self, name: str) -> None:
        raise AssertionError(name)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"storage_provider": "s3", "schedule_provider": "eventbridge"}, ["clean-files"]),
        ({"storage_provider": "s3"}, []),
        ({"schedule_provider": "eventbridge"}, []),
    ],
)
async def test_the_file_cleanup_is_scheduled(
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, str],
    expected: list[str],
) -> None:
    for name, value in changes.items():
        setattr(services.settings, name, value)
    made = FakeScheduler()
    monkeypatch.setattr(worker, "connect", lambda *_: made)
    await worker.schedule(services)
    assert [entry[0] for entry in made.made] == expected
    for _, cron, zone, body in made.made:
        assert (cron, zone) == ("17 * * * *", "UTC")
        assert json.loads(body) == {"job": "clean-files", "data": {}}


@pytest.mark.parametrize(("money", "expected"), [(True, ["money-repeat"]), (False, [])])
async def test_the_repeat_job_is_scheduled_daily_only_when_money_is_on(
    services: Services, monkeypatch: pytest.MonkeyPatch, money: bool, expected: list[str]
) -> None:
    services.settings.money_enabled = money
    services.settings.schedule_provider = "eventbridge"
    made = FakeScheduler()
    monkeypatch.setattr(worker, "connect", lambda *_: made)
    await worker.schedule(services)
    assert [entry[0] for entry in made.made] == expected
    for _, cron, zone, _ in made.made:
        assert (cron, zone) == ("7 0 * * *", "UTC")


async def test_our_own_checker_is_scheduled_when_chosen(
    services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.settings.uptime_provider = "database"
    services.settings.schedule_provider = "eventbridge"
    made = FakeScheduler()
    monkeypatch.setattr(worker, "connect", lambda *_: made)
    await worker.schedule(services)
    assert [(name, cron) for name, cron, _, _ in made.made] == [("check-addresses", "*/5 * * * *")]


@pytest.mark.parametrize("failed", [0, 2])
async def test_the_cleanup_job_is_retried_when_a_file_stayed(
    services: Services, monkeypatch: pytest.MonkeyPatch, failed: int
) -> None:
    async def clean(*_: object) -> int:
        return failed

    monkeypatch.setattr("app.cleanup.clean", clean)
    monkeypatch.setattr("app.cleanup.connect", lambda *_: None)
    services.settings.storage_provider = "s3"
    queue = FakeQueue()
    body = jobs.message("clean-files", {})
    await worker.perform(services, queue, Received(body, "r", 1))
    assert bool(queue.retried) == bool(failed)


async def test_the_command_needs_a_queue(monkeypatch: pytest.MonkeyPatch, tables: None) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused")
    with pytest.raises(SystemExit, match="QUEUE_PROVIDER"):
        await worker.main()


async def test_the_command_runs_until_a_signal(
    monkeypatch: pytest.MonkeyPatch, services: Services
) -> None:
    queue = FakeQueue()
    monkeypatch.setenv("DATABASE_URL", services.settings.database_url)
    monkeypatch.setenv("QUEUE_PROVIDER", "sqs")
    monkeypatch.setattr(worker, "connect", lambda *_: queue)
    running = asyncio.create_task(worker.main())
    await asyncio.sleep(0.2)
    signal.raise_signal(signal.SIGTERM)
    assert await asyncio.wait_for(running, 5) == 0


def test_the_module_runs_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused")
    monkeypatch.delitem(sys.modules, "app.worker")
    with pytest.raises(SystemExit, match="QUEUE_PROVIDER"):
        runpy.run_module("app.worker", run_name="__main__")


async def test_a_job_too_large_for_a_queue_fails_the_request(services: Services) -> None:
    async with services.sessions() as session:
        with pytest.raises(ValueError, match="10 KB"):
            enqueue(session, "test-note", {"text": "é" * 2000})
    assert await outbox(services) == 0


async def test_the_outbox_goes_in_batches_every_queue_accepts(services: Services) -> None:
    for _ in range(12):
        await queue_job(services, "test-note", text="x")
    queue = FakeQueue()
    assert await worker.relay(services.sessions, queue) == 10
    assert await worker.relay(services.sessions, queue) == 2


async def test_the_command_runs_with_alerts_logs_and_metrics_on(
    monkeypatch: pytest.MonkeyPatch, services: Services
) -> None:
    queue = FakeQueue()
    monkeypatch.setenv("DATABASE_URL", services.settings.database_url)
    monkeypatch.setenv("QUEUE_PROVIDER", "sqs")
    monkeypatch.setenv("ALERTS_PROVIDER", "ntfy")
    monkeypatch.setenv("NTFY_TOPIC", "test-topic")
    monkeypatch.setenv("LOGS_PROVIDER", "victorialogs")
    monkeypatch.setenv("VICTORIALOGS_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("METRICS_PROVIDER", "victoriametrics")
    monkeypatch.setenv("VICTORIAMETRICS_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(worker, "connect", lambda *_: queue)
    handlers = list(logging.getLogger().handlers)
    running = asyncio.create_task(worker.main())
    await asyncio.sleep(0.2)
    signal.raise_signal(signal.SIGTERM)
    assert await asyncio.wait_for(running, 5) == 0
    assert logging.getLogger().handlers == handlers
