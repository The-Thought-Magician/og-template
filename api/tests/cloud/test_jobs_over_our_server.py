"""The app's jobs through the SQS and Scheduler platforms, against our own server."""

import asyncio

import httpx
import pytest
from fastapi import FastAPI

from app import worker
from app.config import Settings
from app.jobs import Services, enqueue, job
from app.platforms import connect
from app.platforms.queue import Queue
from app.platforms.schedule import Scheduler

from .conftest import Aws, arn

SEEN: list[object] = []


@job("test-over-ours")
async def seen(services: Services, data: dict[str, object]) -> None:
    SEEN.append(data["text"])


async def test_a_job_and_a_schedule(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
) -> None:
    url = await aws.queue("jobs")
    for name, value in {
        "SQS_QUEUE_URL": url,
        "SQS_REGION": "us-east-1",
        "SQS_ACCESS_KEY_ID": "test-key",
        "SQS_SECRET_ACCESS_KEY": "test-key-secret",
        "SCHEDULER_ENDPOINT": "http://test",
        "SCHEDULER_REGION": "us-east-1",
        "SCHEDULER_ACCESS_KEY_ID": "test-key",
        "SCHEDULER_SECRET_ACCESS_KEY": "test-key-secret",
        "SCHEDULER_QUEUE_ARN": arn("jobs"),
        "SCHEDULER_ROLE_ARN": "arn:aws:iam::000000000000:role/scheduler",
    }.items():
        monkeypatch.setenv(name, value)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(cloud)) as http:
        queue: Queue = connect("queue", "sqs", http, Queue)
        schedules: Scheduler = connect("schedule", "eventbridge", http, Scheduler)
        services = Services(cloud.state.sessions, http, cloud_settings)
        async with services.sessions.begin() as session:
            enqueue(session, "test-over-ours", {"text": "hello"})
        stop = asyncio.Event()
        running = asyncio.create_task(worker.work(services, queue, stop))
        for _ in range(500):
            if SEEN:
                break
            await asyncio.sleep(0.02)
        stop.set()
        await queue.send("wakes the long poll")
        await asyncio.wait_for(running, 30)
        assert SEEN == ["hello"]

        await schedules.put("nightly", "30 3 * * 1-5", "Europe/London", "body")
        await schedules.put("nightly", "0 4 * * *", "UTC", "body")
        found = await aws.scheduler("GET", "/schedules/nightly")
        assert found["ScheduleExpression"] == "cron(0 4 * * ? *)"
        await schedules.delete("nightly")
        await schedules.delete("nightly")
