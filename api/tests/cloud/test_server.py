import asyncio
import json
from datetime import timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import false, select, text, update

from app.cloud import delivery, messages, moves, server
from app.cloud.auth import Caller
from app.config import Settings
from app.models import CloudMessage, CloudMoveTask, CloudOccurrence, CloudSchedule

from .conftest import Aws, arn, refusal
from .test_delivery import START, Clock, create, second


async def stop_loop(cloud: FastAPI) -> None:
    """End the server's background work, so that a test can run each step itself."""
    cloud.state.signals.stopping.set()
    cloud.state.signals.work.set()
    await asyncio.sleep(0.2)


async def test_a_move_task_step_by_step(cloud: FastAPI, cloud_settings: Settings, aws: Aws) -> None:
    await aws.queue("dead.fifo")
    policy = json.dumps({"deadLetterTargetArn": arn("dead.fifo"), "maxReceiveCount": 1})
    url = await aws.queue("jobs.fifo", RedrivePolicy=policy, ContentBasedDeduplication="true")
    for body in ("a", "b"):
        await aws.sqs("SendMessage", QueueUrl=url, MessageBody=body, MessageGroupId="g")
    await aws.receive(url, VisibilityTimeout=0)
    assert await aws.receive(url) == []
    await stop_loop(cloud)
    await aws.sqs(
        "StartMessageMoveTask", SourceArn=arn("dead.fifo"), MaxNumberOfMessagesPerSecond=1
    )

    async def step() -> tuple[str, int]:
        async with cloud.state.sessions.begin() as session:
            await session.execute(update(CloudMoveTask).values(next_at="2020-01-01Z"))
            await moves.run(session, cloud_settings, START)
            task = (await session.scalars(select(CloudMoveTask))).one()
            return task.status, task.moved

    assert await step() == ("RUNNING", 1)
    assert await step() == ("COMPLETED", 2)
    async with cloud.state.sessions.begin() as session:
        rows = await session.scalars(select(CloudMessage).order_by(CloudMessage.id))
        assert [row.body for row in rows] == ["a", "b"]


async def test_a_schedule_with_two_times_waiting_is_deleted_after_the_last(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    await stop_loop(cloud)
    await aws.queue("jobs")
    end = (START + timedelta(seconds=60)).timestamp()
    await create(
        aws,
        "r",
        "rate(1 minute)",
        StartDate=START.timestamp(),
        EndDate=end,
        ActionAfterCompletion="DELETE",
    )
    sessions = cloud.state.sessions
    for after in (0, 60):
        async with sessions.begin() as session:
            await delivery.plan(session, START + timedelta(seconds=after))
    clock = Clock(cloud, cloud_settings)
    assert await delivery.deliver_one(sessions, cloud_settings, START + timedelta(seconds=60))
    assert await clock.count(CloudSchedule) == 1
    await clock.tick(60)
    assert await clock.count(CloudSchedule) == 0 and await clock.count(CloudOccurrence) == 0


async def test_no_time_before_the_end_date(cloud: FastAPI, aws: Aws) -> None:
    await create(aws, "c", "cron(0 0 1 1 ? 2150)", EndDate=START.timestamp())
    await create(aws, "s", second(10))
    async with cloud.state.sessions() as session:
        found = await session.scalars(select(CloudSchedule).order_by(CloudSchedule.name))
        assert [row.next_at is None for row in found] == [True, False]


async def test_the_listener_comes_back(cloud: FastAPI, aws: Aws) -> None:
    url = await aws.queue("jobs")
    async with cloud.state.sessions.begin() as session:
        ended = await session.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE query LIKE 'LISTEN %' AND datname = current_database()"
            )
        )
        assert len(ended.all()) == 1
    async with asyncio.timeout(8):
        waiting = asyncio.create_task(aws.bodies(url, WaitTimeSeconds=5))
        await asyncio.sleep(1.5)
        await aws.sqs("SendMessage", QueueUrl=url, MessageBody="heard")
        assert await waiting == ["heard"]


async def test_a_crash_is_an_internal_error(
    aws: Aws, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(*_: object) -> dict[str, object]:
        raise RuntimeError("private")

    monkeypatch.setitem(server.SQS, "ListQueues", broken)
    monkeypatch.setitem(server.SCHEDULER, ("GET", "schedules", False), broken)
    assert await refusal(aws.sqs("ListQueues")) == "InternalFailure"
    assert await refusal(aws.scheduler("GET", "/schedules")) == "InternalServerException"
    status, root = await aws.query({"Action": "ListQueues"})
    assert status == 500 and root.findtext(".//Error/Type") == "Receiver"
    assert "private" not in caplog.text


async def test_a_nul_character_is_refused(aws: Aws) -> None:
    await aws.queue("jobs")
    listing = aws.sqs("ListQueues", QueueNamePrefix="\0")
    assert await refusal(listing) == "InvalidParameterValue"
    made = create(aws, "a", second(1), Description="\0")
    assert await refusal(made) == "ValidationException"


async def test_requests_that_are_not_understood(aws: Aws, monkeypatch: pytest.MonkeyPatch) -> None:
    headers = {"content-type": "application/x-amz-json-1.0", "x-amz-target": "Other.ListQueues"}
    response = await aws.send("POST", "/", b"{}", headers, "sqs")
    assert response.json()["__type"].endswith("InvalidAction")
    headers["x-amz-target"] = "AmazonSQS.ListQueues"
    for body in (b"x", b"[]"):
        response = await aws.send("POST", "/", body, headers, "sqs")
        assert response.json()["__type"].endswith("InvalidParameterValue")
    monkeypatch.setattr(server, "MAX_REQUEST", 1)
    response = await aws.send("POST", "/", b"{}", headers, "sqs")
    assert response.status_code == 413


@pytest.mark.parametrize(
    ("source", "prefix", "reason"),
    [(None, "", "CouldNotDetermineMessageSource"), (arn("jobs"), "app-", "AccessDenied")],
)
async def test_why_a_move_fails(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    source: str | None,
    prefix: str,
    reason: str,
) -> None:
    dead = await aws.queue("dead")
    policy = json.dumps({"deadLetterTargetArn": arn("dead"), "maxReceiveCount": 1})
    await aws.queue("jobs", RedrivePolicy=policy)
    await aws.sqs("SendMessage", QueueUrl=dead, MessageBody="a")
    await stop_loop(cloud)
    await aws.sqs("StartMessageMoveTask", SourceArn=arn("dead"))
    async with cloud.state.sessions.begin() as session:
        await session.execute(update(CloudMessage).values(dead_letter_source=source))
        await session.execute(update(CloudMoveTask).values(queue_prefix=prefix))
        await moves.run(session, cloud_settings, START)
        task = (await session.scalars(select(CloudMoveTask))).one()
        assert (task.status, task.failure) == ("FAILED", reason)


async def test_a_group_taken_in_the_meantime_is_left_alone(
    aws: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = await aws.queue("a.fifo", ContentBasedDeduplication="true")
    for body in ("1", "2"):
        await aws.sqs("SendMessage", QueueUrl=url, MessageBody=body, MessageGroupId="g")
    assert await aws.bodies(url, MaxNumberOfMessages=1) == ["1"]

    class Stale:
        """As when another consumer commits between the choice of a group and its lock."""

        def where(self, *_: object) -> object:
            return false()

    monkeypatch.setattr(messages, "exists", Stale)
    assert await aws.bodies(url) == []


async def test_a_caller_who_hung_up_gets_nothing(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    url = await aws.queue("jobs")

    async def gone() -> bool:
        return True

    waiting = asyncio.create_task(
        server.receive(
            cloud.state.sessions,
            cloud_settings,
            cloud.state.signals,
            Caller("test-key", "", ""),
            "http://test",
            {"QueueUrl": url, "WaitTimeSeconds": 10},
            gone,
        )
    )
    await asyncio.sleep(0.3)
    await aws.sqs("SendMessage", QueueUrl=url, MessageBody="kept")
    assert await waiting == {}
    assert await aws.bodies(url) == ["kept"]
