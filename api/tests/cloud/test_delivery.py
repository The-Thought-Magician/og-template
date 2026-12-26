"""Firing, called with the clock the test chooses. The server's own loop also runs, on real time,
so every time used here is far enough ahead or behind for it to leave the schedules alone."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from sqlalchemy import func, select

from app.cloud import delivery
from app.config import Settings
from app.models import CloudMessage, CloudOccurrence, CloudQueue, CloudSchedule

from .conftest import Aws, arn, refusal

ROLE = "arn:aws:iam::000000000000:role/scheduler"
START = datetime(2030, 1, 1, tzinfo=UTC)


def second(value: int) -> str:
    return f"at({START + timedelta(seconds=value):%Y-%m-%dT%H:%M:%S})"


async def create(aws: Aws, name: str, expression: str, **changes: Any) -> None:  # noqa: ANN401
    target = {"Arn": arn("jobs"), "RoleArn": ROLE, "Input": name} | changes.pop("target", {})
    body = {
        "ScheduleExpression": expression,
        "FlexibleTimeWindow": {"Mode": "OFF"},
        "Target": target,
    } | changes
    await aws.scheduler("POST", f"/schedules/{name}", body)


class Clock:
    def __init__(self, cloud: FastAPI, settings: Settings) -> None:
        self.cloud = cloud
        self.settings = settings

    async def tick(self, after: float) -> datetime | None:
        now = START + timedelta(seconds=after)
        return await delivery.tick(self.cloud.state.sessions, self.settings, now)

    async def take(self, queue: str) -> list[str]:
        """The bodies in the queue, which were sent at the test's time, not the real one."""
        async with self.cloud.state.sessions.begin() as session:
            rows = list(
                await session.scalars(
                    select(CloudMessage)
                    .join(CloudQueue, CloudQueue.id == CloudMessage.queue_id)
                    .where(CloudQueue.name == queue)
                    .order_by(CloudMessage.id)
                )
            )
            for row in rows:
                await session.delete(row)
        return [row.body for row in rows]

    async def letters(self) -> list[CloudMessage]:
        async with self.cloud.state.sessions() as session:
            return list(await session.scalars(select(CloudMessage).order_by(CloudMessage.id)))

    async def count(self, model: type) -> int:
        async with self.cloud.state.sessions() as session:
            return await session.scalar(select(func.count()).select_from(model)) or 0


async def test_one_time_fires_once_with_the_placeholders_filled_in(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    clock = Clock(cloud, cloud_settings)
    await aws.queue("jobs")
    text = (
        "<aws.scheduler.schedule-arn>|<aws.scheduler.scheduled-time>|"
        "<aws.scheduler.attempt-number>|<aws.scheduler.execution-id>"
    )
    await create(aws, "a", second(10), target={"Input": text}, ActionAfterCompletion="DELETE")
    assert await clock.tick(0) == START + timedelta(seconds=10)
    assert await clock.take("jobs") == []
    await clock.tick(10)
    await clock.tick(11)
    [body] = await clock.take("jobs")
    parts = body.split("|")
    assert parts[:3] == [
        "arn:aws:scheduler:us-east-1:000000000000:schedule/default/a",
        "2030-01-01T00:00:10Z",
        "1",
    ]
    assert len(parts[3]) == 16
    assert await clock.count(CloudSchedule) == 0


async def test_rate_repeats_until_the_end_date_and_is_then_deleted(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    clock = Clock(cloud, cloud_settings)
    await aws.queue("jobs")
    await create(
        aws,
        "r",
        "rate(1 minute)",
        StartDate=START.timestamp(),
        EndDate=START.timestamp() + 90,
        ActionAfterCompletion="DELETE",
    )
    await create(aws, "kept", "rate(1 minute)", StartDate=START.timestamp())
    await clock.tick(0)
    await clock.tick(60)
    assert len(await clock.take("jobs")) == 4
    await clock.tick(120)
    assert await clock.take("jobs") == ["kept"]
    assert await clock.count(CloudSchedule) == 1


async def test_disabled_and_updated_schedules(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    clock = Clock(cloud, cloud_settings)
    await aws.queue("jobs")
    await create(aws, "a", second(10))
    await create(aws, "d", second(10), State="DISABLED")
    body = {
        "ScheduleExpression": second(10),
        "FlexibleTimeWindow": {"Mode": "OFF"},
        "Target": {"Arn": arn("jobs"), "RoleArn": ROLE},
        "State": "DISABLED",
    }
    await aws.scheduler("PUT", "/schedules/a", body)
    await clock.tick(20)
    assert await clock.take("jobs") == []


async def test_default_input_and_the_templated_group(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    clock = Clock(cloud, cloud_settings)
    url = await aws.queue("jobs")
    await aws.queue("a.fifo", ContentBasedDeduplication="true")
    body = {
        "ScheduleExpression": second(1),
        "FlexibleTimeWindow": {"Mode": "OFF"},
        "Target": {"Arn": arn("jobs"), "RoleArn": ROLE},
    }
    await aws.scheduler("POST", "/schedules/plain", body)
    grouped = {"Arn": arn("a.fifo"), "SqsParameters": {"MessageGroupId": "g"}}
    await create(aws, "grouped", second(1), target=grouped)
    universal = {
        "Arn": "arn:aws:scheduler:::aws-sdk:sqs:sendMessage",
        "Input": json.dumps({"QueueUrl": url, "MessageBody": "universal", "MessageAttributes": {}}),
    }
    await create(aws, "universal", second(1), target=universal)
    await clock.tick(1)
    bodies = await clock.take("jobs")
    assert "universal" in bodies and await clock.take("a.fifo") == ["grouped"]
    [event] = [json.loads(b) for b in bodies if b != "universal"]
    assert event["source"] == "aws.scheduler" and event["detail-type"] == "Scheduled Event"


async def test_retries_then_the_dead_letter_queue(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    clock = Clock(cloud, cloud_settings)
    await aws.queue("dead")
    await create(
        aws,
        "a",
        second(0),
        target={
            "DeadLetterConfig": {"Arn": arn("dead")},
            "RetryPolicy": {"MaximumRetryAttempts": 2},
        },
    )
    assert await clock.tick(0) == START + timedelta(seconds=10)
    assert await clock.tick(10) == START + timedelta(seconds=30)
    assert await clock.take("dead") == []
    await clock.tick(30)
    [letter] = await clock.letters()
    assert json.loads(letter.body)["MessageBody"] == "a"
    found = {k: v["StringValue"] for k, v in letter.attributes.items()}
    assert found["ERROR_CODE"] == "AWS.SimpleQueueService.NonExistentQueue"
    assert found["EXHAUSTED_RETRY_CONDITION"] == "MaximumRetryAttempts"
    assert found["RETRY_ATTEMPTS"] == "2" and found["TARGET_ARN"] == arn("jobs")
    assert await clock.count(CloudOccurrence) == 0


async def test_a_retry_succeeds_when_the_queue_appears(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    clock = Clock(cloud, cloud_settings)
    await create(aws, "a", second(0), target={"Input": "<aws.scheduler.attempt-number>"})
    await clock.tick(0)
    await aws.queue("jobs")
    await clock.tick(10)
    assert await clock.take("jobs") == ["2"]


async def test_lost_dead_letters_are_only_logged(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    clock = Clock(cloud, cloud_settings)
    once = {"RetryPolicy": {"MaximumRetryAttempts": 0}}
    await create(aws, "none", second(0), target=once)
    lost = once | {"DeadLetterConfig": {"Arn": arn("absent")}}
    await create(aws, "lost", second(0), target=lost)
    await clock.tick(0)
    assert await clock.count(CloudOccurrence) == 0


async def test_missed_times_fire_once_and_only_while_young(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    clock = Clock(cloud, cloud_settings)
    await aws.queue("jobs")
    await aws.queue("dead")
    start = START.timestamp()
    await create(aws, "rate", "rate(1 minute)", StartDate=start)
    await create(aws, "cron", "cron(0 * * * ? *)", StartDate=start)
    await create(aws, "once", second(30))
    young = {
        "DeadLetterConfig": {"Arn": arn("dead")},
        "RetryPolicy": {"MaximumEventAgeInSeconds": 60},
    }
    await create(aws, "old", second(30), target=young)
    # The server was off for ten days.
    ten_days = 10 * 86400 + 90
    await clock.tick(ten_days)
    assert sorted(await clock.take("jobs")) == ["cron", "rate"]
    [letter] = await clock.letters()
    assert letter.attributes["EXHAUSTED_RETRY_CONDITION"]["StringValue"] == (
        "MaximumEventAgeInSeconds"
    )
    await clock.tick(ten_days + 1)
    assert await clock.take("jobs") == []


async def test_a_missed_time_within_the_age_fires(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    clock = Clock(cloud, cloud_settings)
    await aws.queue("jobs")
    await create(aws, "once", second(30))
    await create(
        aws, "daily", "rate(1 day)", StartDate=START.timestamp(), EndDate=START.timestamp()
    )
    await clock.tick(3600)
    assert sorted(await clock.take("jobs")) == ["daily", "once"]


async def test_a_flexible_window(cloud: FastAPI, cloud_settings: Settings, aws: Aws) -> None:
    clock = Clock(cloud, cloud_settings)
    await aws.queue("jobs")
    window = {"Mode": "FLEXIBLE", "MaximumWindowInMinutes": 10}
    await create(aws, "a", second(100), FlexibleTimeWindow=window)
    due = await clock.tick(100)
    if due:
        assert START + timedelta(seconds=100) <= due <= START + timedelta(seconds=700)
    await clock.tick(700)
    assert await clock.take("jobs") == ["a"]


async def test_the_server_loop_fires_on_time(aws: Aws) -> None:
    url = await aws.queue("jobs")
    soon = datetime.now(UTC) + timedelta(seconds=2)
    await create(aws, "now", f"at({soon:%Y-%m-%dT%H:%M:%S})")
    assert await aws.bodies(url, WaitTimeSeconds=10) == ["now"]


async def test_the_loop_survives_a_failing_round(
    cloud: FastAPI,
    aws: Aws,
    monkeypatch: Any,  # noqa: ANN401
) -> None:
    failures = []

    async def broken(*_: object) -> None:
        failures.append(1)
        raise OSError

    monkeypatch.setattr(delivery, "tick", broken)
    cloud.state.signals.work.set()
    for _ in range(100):
        if failures:
            break
        await asyncio.sleep(0.05)
    assert failures
    assert await refusal(aws.sqs("GetQueueUrl", QueueName="x")) == "QueueDoesNotExist"
