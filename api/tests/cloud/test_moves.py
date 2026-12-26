import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from sqlalchemy import select, update

from app.cloud import moves
from app.config import Settings
from app.models import CloudMessage, CloudMoveTask

from .conftest import Aws, arn, refusal


def policy(name: str) -> str:
    return json.dumps({"deadLetterTargetArn": arn(name), "maxReceiveCount": 1})


async def poisoned(aws: Aws, count: int = 2, suffix: str = "") -> tuple[str, str]:
    """A queue whose messages have all gone to its dead letter queue."""
    dead = await aws.queue("dead" + suffix)
    url = await aws.queue("jobs" + suffix, RedrivePolicy=policy("dead" + suffix))
    for number in range(count):
        extra: dict[str, object] = {}
        if suffix:
            extra = {"MessageGroupId": "g", "MessageDeduplicationId": str(number)}
        await aws.sqs("SendMessage", QueueUrl=url, MessageBody=str(number), **extra)
    await aws.receive(url, VisibilityTimeout=0)
    assert await aws.receive(url, VisibilityTimeout=0) == []
    return url, dead


async def tasks(aws: Aws, source: str = "dead") -> list[dict[str, Any]]:
    return (await aws.sqs("ListMessageMoveTasks", SourceArn=arn(source)))["Results"]


async def finished(aws: Aws, source: str = "dead") -> dict[str, Any]:
    task = (await tasks(aws, source))[0]
    for _ in range(200):
        if task["Status"] != "RUNNING":
            break
        await asyncio.sleep(0.05)
        task = (await tasks(aws, source))[0]
    return task


async def run(cloud: FastAPI, settings: Settings, later: int = 0) -> None:
    async with cloud.state.sessions.begin() as session:
        await moves.run(session, settings, datetime.now(UTC) + timedelta(seconds=later))


async def test_messages_go_back_to_their_queue(aws: Aws) -> None:
    url, _ = await poisoned(aws)
    handle = (await aws.sqs("StartMessageMoveTask", SourceArn=arn("dead")))["TaskHandle"]
    task = await finished(aws)
    assert task["Status"] == "COMPLETED" and "TaskHandle" not in task
    assert task["ApproximateNumberOfMessagesMoved"] == 2
    assert task["ApproximateNumberOfMessagesToMove"] == 2
    assert handle
    assert await aws.bodies(url) == ["0", "1"]


async def test_messages_go_to_another_queue_at_a_rate(aws: Aws) -> None:
    await poisoned(aws, 2, ".fifo")
    other = await aws.queue("other.fifo")
    await aws.sqs(
        "StartMessageMoveTask",
        SourceArn=arn("dead.fifo"),
        DestinationArn=arn("other.fifo"),
        MaxNumberOfMessagesPerSecond=1,
    )
    task = (await tasks(aws, "dead.fifo"))[0]
    assert task["DestinationArn"] == arn("other.fifo")
    assert task["MaxNumberOfMessagesPerSecond"] == 1
    task = await finished(aws, "dead.fifo")
    assert task["Status"] == "COMPLETED"
    assert await aws.bodies(other) == ["0", "1"]


async def test_cancel(aws: Aws) -> None:
    await poisoned(aws)
    started = await aws.sqs(
        "StartMessageMoveTask", SourceArn=arn("dead"), MaxNumberOfMessagesPerSecond=1
    )
    again = aws.sqs("StartMessageMoveTask", SourceArn=arn("dead"))
    assert await refusal(again) == "InvalidParameterValue"
    cancel = await aws.sqs("CancelMessageMoveTask", TaskHandle=started["TaskHandle"])
    assert cancel["ApproximateNumberOfMessagesMoved"] <= 2
    assert (await tasks(aws))[0]["Status"] == "CANCELLED"
    twice = aws.sqs("CancelMessageMoveTask", TaskHandle=started["TaskHandle"])
    assert await refusal(twice) == "ResourceNotFoundException"
    unknown = base64.b64encode(b'{"taskId": "00000000-0000-0000-0000-000000000000"}').decode()
    for handle in ("junk", unknown):
        cancel_it = aws.sqs("CancelMessageMoveTask", TaskHandle=handle)
        assert await refusal(cancel_it) == "ResourceNotFoundException"


async def test_what_cannot_start(aws: Aws) -> None:
    await poisoned(aws)
    await aws.queue("dead.fifo")

    async def start(source: str, **extra: str) -> str:
        return await refusal(aws.sqs("StartMessageMoveTask", SourceArn=source, **extra))

    assert await start("nonsense") == "ResourceNotFoundException"
    assert await start(arn("absent")) == "ResourceNotFoundException"
    assert await start(arn("jobs")) == "InvalidParameterValue"
    assert await start(arn("dead"), DestinationArn=arn("dead")) == "InvalidParameterValue"
    assert await start(arn("dead"), DestinationArn=arn("dead.fifo")) == "InvalidParameterValue"


async def test_a_message_with_no_source_fails_the_task(aws: Aws) -> None:
    _, dead = await poisoned(aws, 0)
    await aws.sqs("SendMessage", QueueUrl=dead, MessageBody="direct")
    await aws.sqs("StartMessageMoveTask", SourceArn=arn("dead"))
    task = await finished(aws)
    assert task["Status"] == "FAILED"
    assert task["FailureReason"] == "CouldNotDetermineMessageSource"
    assert await aws.bodies(dead) == ["direct"]


async def test_a_task_waits_for_messages_in_flight_and_ends_without_its_queue(
    cloud: FastAPI, cloud_settings: Settings, aws: Aws
) -> None:
    _, dead = await poisoned(aws, 1)
    await aws.receive(dead, VisibilityTimeout=600)
    await aws.sqs("StartMessageMoveTask", SourceArn=arn("dead"))
    await run(cloud, cloud_settings, 2)
    assert (await tasks(aws))[0]["Status"] == "RUNNING"
    await aws.sqs("DeleteQueue", QueueUrl=dead)
    await run(cloud, cloud_settings, 4)
    async with cloud.state.sessions() as session:
        [task] = await session.scalars(select(CloudMoveTask))
    assert (task.status, task.failure) == ("FAILED", "SourceQueueDoesNotExist")


async def test_a_limited_key_cannot_move_out_of_its_prefix(
    cloud: FastAPI, aws: Aws, limited: Aws
) -> None:
    dead = await aws.queue("app-dead")
    url = await aws.queue("app-jobs", RedrivePolicy=policy("app-dead"))
    await aws.sqs("SendMessage", QueueUrl=url, MessageBody="x")
    await aws.receive(url, VisibilityTimeout=0)
    await aws.receive(url)
    # The key may start a move to where messages come from, as long as that is inside its prefix.
    await aws.receive(dead, VisibilityTimeout=2)
    await limited.sqs("StartMessageMoveTask", SourceArn=arn("app-dead"))
    # A message that came from outside the prefix stops the task.
    async with cloud.state.sessions.begin() as session:
        await session.execute(update(CloudMessage).values(dead_letter_source=arn("other")))
    await aws.queue("other")
    task = await finished(aws, "app-dead")
    assert (task["Status"], task["FailureReason"]) == ("FAILED", "AccessDenied")
