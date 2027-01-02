"""Runs the background jobs: `uv run python -m app.worker`. See docs/jobs.md.

It sends what requests queued to the job queue, then takes jobs from the queue one at a time.
Start more workers to run more at once.
"""

import asyncio
import json
import logging
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import alerts, live, logs, metrics
from app.alerts import describe
from app.automations.run import TICK
from app.cleanup import CLEAN
from app.config import Settings
from app.errors.read import forget_old
from app.jobs import JOBS, Services, message
from app.meetings.jobs import CLEAN_AUDIO
from app.models import JobOutbox
from app.money.repeats import REPEAT
from app.platforms import PlatformError, connect
from app.platforms.alerts import Alert
from app.platforms.queue import Queue, Received
from app.platforms.schedule import Scheduler
from app.uptime_check import CHECK

log = logging.getLogger("app.worker")

# Seconds. A long poll ends at once when a job comes, so this only bounds how long a stop takes.
WAIT = 10
# Between two looks at the outbox, and after an empty answer from a queue that cannot wait.
PAUSE = 1.0
# Jobs sent to the queue at once, small enough for every platform, see MAX_BODY in app/jobs.py.
BATCH = 10
# A job that failed this often is reported. A queue that does not count attempts reports none.
REPORT_AFTER = 5
# Seconds between two removals of old error events, see ERRORS_RETENTION_DAYS.
FORGET_SECONDS = 60 * 60


def later(attempts: int) -> int:
    """Seconds before a failed job is tried again: 10, 20, 40 and so on, up to 15 minutes."""
    return min(10 * 2 ** min(max(attempts - 1, 0), 10), 900)


async def relay(sessions: async_sessionmaker[AsyncSession], queue: Queue) -> int:
    """Send the oldest queued jobs to the queue. A row goes only once the queue has it."""
    async with sessions.begin() as session:
        rows = list(
            await session.scalars(
                select(JobOutbox)
                .order_by(JobOutbox.id)
                .limit(BATCH)
                .with_for_update(skip_locked=True)
            )
        )
        if rows:
            await queue.send_many([row.body for row in rows])
            await session.execute(delete(JobOutbox).where(JobOutbox.id.in_([r.id for r in rows])))
    return len(rows)


async def perform(services: Services, queue: Queue, taken: Received) -> None:
    """Run one job. A failed one goes back to the queue, whose own rule ends the retries."""
    name = "unreadable"
    result = "failed"
    began = time.perf_counter()
    try:
        found = json.loads(taken.body)
        name = str(found["job"])
        async with asyncio.timeout(services.settings.jobs_timeout_seconds):
            await JOBS[name](services, found["data"])
    except Exception as error:
        log.error("job %s failed: %s", name, describe(error))
        step = queue.retry_later(taken, later(taken.attempts))
        if services.alerts and taken.attempts >= REPORT_AFTER:
            services.alerts.report(_failing(name, taken.attempts, error))
    else:
        result = "success"
        step = queue.finish(taken)
    if services.metrics:
        # The name comes from the message, so only a job we have is a label.
        known = name if name in JOBS else "unknown"
        seconds = time.perf_counter() - began
        services.metrics.timing("job_seconds", seconds, job=known, result=result)
    try:
        await step
    except PlatformError as error:
        # The message comes back by itself once its hiding time ends.
        log.error("job %s could not be settled: %s", name, describe(error))


def _failing(name: str, attempts: int, error: Exception) -> Alert:
    # The name comes from the message, so only a job we have is named.
    known = name if name in JOBS else "unknown"
    return Alert(
        key=f"job:{known}",
        title="A background job keeps failing",
        text=f"The job {known} has failed {attempts} times. Last error: {describe(error)}.",
    )


async def pause(stop: asyncio.Event) -> None:
    try:
        await asyncio.wait_for(stop.wait(), PAUSE)
    except TimeoutError:
        pass


async def repeat(stop: asyncio.Event, what: str, step: Callable[[], Awaitable[bool]]) -> None:
    """Run `step` until stopped. It returns False when there was nothing to do."""
    while not stop.is_set():
        try:
            busy = await step()
        except Exception as error:  # The database or the queue is away. Try again.
            log.error("%s failed: %s", what, describe(error))
            busy = False
        if not busy:
            await pause(stop)


async def work(services: Services, queue: Queue, stop: asyncio.Event) -> None:
    """Relay and run jobs until stopped. A job that has started is finished first."""
    hold = services.settings.jobs_timeout_seconds + 60

    async def send() -> bool:
        return await relay(services.sessions, queue) > 0

    async def run() -> bool:
        taken = await queue.receive(1, wait=WAIT, hold=hold)
        for found in taken:
            if stop.is_set():
                await queue.retry_later(found, 0)
            else:
                await perform(services, queue, found)
        return bool(taken)

    loops = [repeat(stop, "relay", send), repeat(stop, "receive", run)]
    if services.settings.errors_enabled:
        loops.append(forget_errors(services, stop))
    await asyncio.gather(*loops)


async def forget_errors(services: Services, stop: asyncio.Event) -> None:
    """Remove the error events past their retention, once an hour. Off unless ERRORS_ENABLED."""
    while not stop.is_set():
        try:
            async with services.sessions() as session:
                await forget_old(session, services.settings, datetime.now(UTC))
                await session.commit()
        except Exception as error:  # The database is away. Try again next hour.
            log.error("error cleanup failed: %s", describe(error))
        try:
            await asyncio.wait_for(stop.wait(), FORGET_SECONDS)
        except TimeoutError:
            pass


async def schedule(services: Services) -> None:
    """Make the schedules of the app's own repeating jobs, when a schedule platform is set."""
    settings = services.settings
    wanted: list[tuple[str, str]] = []
    if settings.storage_provider:
        wanted.append((CLEAN, "17 * * * *"))
    if settings.storage_provider and settings.meetings_enabled:
        wanted.append((CLEAN_AUDIO, "23 3 * * *"))
    if settings.uptime_provider == "database":
        wanted.append((CHECK, "*/5 * * * *"))
    if settings.automations_enabled:
        wanted.append((TICK, "*/5 * * * *"))
    if settings.money_enabled:
        wanted.append((REPEAT, "7 0 * * *"))
    if not (settings.schedule_provider and wanted):
        return
    scheduler = connect("schedule", settings.schedule_provider, services.http, Scheduler)
    for name, cron in wanted:
        await scheduler.put(name, cron, "UTC", message(name, {}))


async def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings()  # pyright: ignore[reportCallIssue]  (values come from the environment)
    if not settings.queue_provider:
        raise SystemExit("Set QUEUE_PROVIDER first.")
    shipping = logs.install(settings)
    meters = metrics.install(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop.set)
    engine = create_async_engine(settings.database_url, hide_parameters=True, pool_pre_ping=True)
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            queue = connect("queue", settings.queue_provider, http, Queue)
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            reports = alerts.configured(settings, http, sessions)
            pages = live.configured(settings.realtime_provider, http)
            services = Services(sessions, http, settings, reports, meters, pages)
            await schedule(services)
            await work(services, queue, stop)
            if reports:
                await reports.drain()
    finally:
        await engine.dispose()
        if shipping:
            logs.remove(shipping)
        if meters:
            meters.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
