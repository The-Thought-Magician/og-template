import asyncio
import base64
import hashlib
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update

from app.cloud import messages
from app.models import CloudDedup, CloudMessage

from .conftest import Aws, arn, refusal

ATTRIBUTES = {
    "zeta": {"DataType": "String", "StringValue": "héllo"},
    "Alpha": {"DataType": "Number", "StringValue": "42"},
    "bar.blob": {"DataType": "Binary.png", "BinaryValue": base64.b64encode(b"\x00\xff").decode()},
}


async def send(aws: Aws, url: str, body: str = "x", **extra: object) -> dict[str, Any]:
    return await aws.sqs("SendMessage", QueueUrl=url, MessageBody=body, **extra)


async def test_send_receive_delete(aws: Aws) -> None:
    url = await aws.queue("jobs")
    sent = await send(aws, url, "hello")
    assert sent["MD5OfMessageBody"] == hashlib.md5(b"hello").hexdigest()
    [message] = await aws.receive(url)
    assert message["Body"] == "hello" and message["MessageId"] == sent["MessageId"]
    assert "Attributes" not in message and "MessageAttributes" not in message
    handle = message["ReceiptHandle"]
    await aws.sqs("DeleteMessage", QueueUrl=url, ReceiptHandle=handle)
    # A second delete succeeds, as on Amazon.
    await aws.sqs("DeleteMessage", QueueUrl=url, ReceiptHandle=handle)
    assert await aws.receive(url, VisibilityTimeout=0) == []


async def test_attributes_and_their_digests(aws: Aws) -> None:
    url = await aws.queue("jobs")
    trace = {"AWSTraceHeader": {"DataType": "String", "StringValue": "Root=1"}}
    sent = await send(
        aws, url, MessageAttributes=ATTRIBUTES, MessageSystemAttributes=trace, MessageGroupId="g"
    )
    assert sent["MD5OfMessageAttributes"] == messages.attributes_md5(ATTRIBUTES)
    assert sent["MD5OfMessageSystemAttributes"] == messages.attributes_md5(trace)
    [got] = await aws.receive(
        url, MessageAttributeNames=["All"], MessageSystemAttributeNames=["All"], VisibilityTimeout=0
    )
    assert got["MessageAttributes"] == ATTRIBUTES
    assert got["MD5OfMessageAttributes"] == messages.attributes_md5(ATTRIBUTES)
    assert got["Attributes"]["AWSTraceHeader"] == "Root=1"
    assert got["Attributes"]["MessageGroupId"] == "g"
    assert got["Attributes"]["SenderId"] == "test-key"
    assert got["Attributes"]["ApproximateReceiveCount"] == "1"
    [got] = await aws.receive(
        url, MessageAttributeNames=["bar.*"], AttributeNames=["SentTimestamp"]
    )
    assert list(got["MessageAttributes"]) == ["bar.blob"]
    assert list(got["Attributes"]) == ["SentTimestamp"]


async def test_bad_messages_are_refused(aws: Aws) -> None:
    url = await aws.queue("jobs", MaximumMessageSize="1024")

    async def refused(body: object = "x", **extra: object) -> str:
        return await refusal(aws.sqs("SendMessage", QueueUrl=url, MessageBody=body, **extra))

    assert await refused("") == "MissingParameter"
    assert await refused("a\x00") == "InvalidMessageContents"
    assert await refused("a" * 1025) == "InvalidParameterValue"
    assert await refused(DelaySeconds=901) == "InvalidParameterValue"
    assert await refused(DelaySeconds="x") == "InvalidParameterValue"
    assert await refused(DelaySeconds=[]) == "InvalidParameterValue"
    assert await refused(MessageGroupId="a b") == "InvalidParameterValue"
    assert await refused(MessageDeduplicationId="1") == "InvalidParameterValue"
    text = {"DataType": "String", "StringValue": "v"}
    for name in ("aws.x", ".x", "x.", "a..b", "a b"):
        assert await refused(MessageAttributes={name: text}) == "InvalidParameterValue"
    for value in (
        "text",
        {"StringValue": "v"},
        {"DataType": "Date", "StringValue": "v"},
        {"DataType": "String"},
        {"DataType": "Binary", "BinaryValue": "***"},
        {"DataType": "String", "StringListValues": ["a"]},
    ):
        assert await refused(MessageAttributes={"a": value}) == "InvalidParameterValue", value
    many = {f"a{n}": text for n in range(101)}
    assert await refused(MessageAttributes=many) == "InvalidParameterValue"
    assert await refused(MessageSystemAttributes={"Other": text}) == "InvalidParameterValue"


async def test_batches(aws: Aws) -> None:
    url = await aws.queue("jobs")
    entries: list[dict[str, object]] = [{"Id": str(n), "MessageBody": str(n)} for n in range(3)]
    entries.append({"Id": "bad", "MessageBody": "\x00"})
    entries.append({"Id": "slow", "MessageBody": "s", "DelaySeconds": 5, "MessageGroupId": "a"})
    entries.append({"Id": "dedup", "MessageBody": "s", "MessageDeduplicationId": "1"})
    out = await aws.sqs("SendMessageBatch", QueueUrl=url, Entries=entries)
    assert [entry["Id"] for entry in out["Successful"]] == ["0", "1", "2", "slow"]
    assert [(f["Id"], f["Code"]) for f in out["Failed"]] == [
        ("bad", "InvalidMessageContents"),
        ("dedup", "InvalidParameterValue"),
    ]
    received = await aws.receive(url)
    deletes = [{"Id": str(n), "ReceiptHandle": m["ReceiptHandle"]} for n, m in enumerate(received)]
    changes: list[dict[str, Any]] = [dict(e, VisibilityTimeout=30) for e in deletes]
    changes.append({"Id": "junk", "ReceiptHandle": "junk", "VisibilityTimeout": 1})
    out = await aws.sqs("ChangeMessageVisibilityBatch", QueueUrl=url, Entries=changes)
    assert len(out["Successful"]) == 3 and out["Failed"][0]["Code"] == "ReceiptHandleIsInvalid"
    out = await aws.sqs("DeleteMessageBatch", QueueUrl=url, Entries=[*deletes, changes[-1]])
    assert len(out["Successful"]) == 3 and out["Failed"][0]["Id"] == "junk"


@pytest.mark.parametrize(
    ("entries", "code"),
    [
        (None, "EmptyBatchRequest"),
        ([], "EmptyBatchRequest"),
        ([{"Id": str(n)} for n in range(11)], "TooManyEntriesInBatchRequest"),
        (["x"], "InvalidParameterValue"),
        ([{"Id": "a b"}], "InvalidBatchEntryId"),
        ([{"Id": "a"}, {"Id": "a"}], "BatchEntryIdsNotDistinct"),
        ([{"Id": str(n), "MessageBody": "a" * 600_000} for n in range(2)], "BatchRequestTooLong"),
    ],
)
async def test_batch_limits(aws: Aws, entries: object, code: str) -> None:
    url = await aws.queue("jobs")
    assert await refusal(aws.sqs("SendMessageBatch", QueueUrl=url, Entries=entries)) == code


async def test_visibility(aws: Aws) -> None:
    url = await aws.queue("jobs")
    await send(aws, url)
    [first] = await aws.receive(url, VisibilityTimeout=30)
    handle = first["ReceiptHandle"]
    assert await aws.receive(url) == []

    def change(seconds: int | None, receipt: str = handle) -> Any:  # noqa: ANN401
        extra = {} if seconds is None else {"VisibilityTimeout": seconds}
        return aws.sqs("ChangeMessageVisibility", QueueUrl=url, ReceiptHandle=receipt, **extra)

    assert await refusal(change(None)) == "MissingParameter"
    assert await refusal(change(43200)) == "InvalidParameterValue"
    await change(0)
    assert await refusal(change(5)) == "MessageNotInflight"
    [again] = await aws.receive(url, AttributeNames=["ApproximateReceiveCount"])
    assert again["Attributes"]["ApproximateReceiveCount"] == "2"
    assert await refusal(change(5)) == "ReceiptHandleIsInvalid"
    # Deleting with the old handle succeeds but keeps the message another consumer holds.
    await aws.sqs("DeleteMessage", QueueUrl=url, ReceiptHandle=handle)
    new = again["ReceiptHandle"]
    await change(0, new)
    assert await aws.bodies(url, VisibilityTimeout=0) == ["x"]
    [last] = await aws.receive(url)
    await aws.sqs("DeleteMessage", QueueUrl=url, ReceiptHandle=last["ReceiptHandle"])
    assert await refusal(change(5, last["ReceiptHandle"])) == "InvalidParameterValue"
    other = await aws.queue("other")
    crossed = aws.sqs("DeleteMessage", QueueUrl=other, ReceiptHandle=new)
    assert await refusal(crossed) == "ReceiptHandleIsInvalid"


async def test_retention_and_the_sweeper(cloud: FastAPI, aws: Aws) -> None:
    url = await aws.queue("jobs", MessageRetentionPeriod="60")
    fifo = await aws.queue("a.fifo", ContentBasedDeduplication="true")
    await send(aws, url)
    await send(aws, fifo, MessageGroupId="g")
    async with cloud.state.sessions.begin() as session:
        await session.execute(update(CloudMessage).values(sent_at="2020-01-01Z"))
        await session.execute(update(CloudDedup).values(expires_at="2020-01-01Z"))
    assert await aws.receive(url) == [] and await aws.receive(fifo) == []
    async with cloud.state.sessions.begin() as session:
        await messages.expire(session, (await session.scalar(select(func.now()))))  # pyright: ignore[reportArgumentType]
        assert await session.scalar(select(func.count()).select_from(CloudMessage)) == 0
        assert await session.scalar(select(func.count()).select_from(CloudDedup)) == 0


async def test_too_many_in_flight(aws: Aws, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(messages, "MAX_IN_FLIGHT", 1)
    url = await aws.queue("jobs")
    await send(aws, url)
    await send(aws, url)
    await aws.receive(url, MaxNumberOfMessages=1)
    assert await refusal(aws.receive(url)) == "OverLimit"
    assert len(await aws.receive(url, WaitTimeSeconds=1)) == 1


async def test_long_polling_wakes_on_send(aws: Aws) -> None:
    url = await aws.queue("jobs")
    loop = asyncio.get_running_loop()
    started = loop.time()
    assert await aws.receive(url, WaitTimeSeconds=1) == []
    assert 0.9 <= loop.time() - started < 3
    waiting = asyncio.create_task(aws.bodies(url, WaitTimeSeconds=10))
    await asyncio.sleep(0.3)
    started = loop.time()
    await send(aws, url, "late")
    assert await waiting == ["late"] and loop.time() - started < 2


async def test_long_polling_wakes_when_a_hidden_message_returns(aws: Aws) -> None:
    url = await aws.queue("jobs", ReceiveMessageWaitTimeSeconds="10")
    await send(aws, url, "later", DelaySeconds=1)
    loop = asyncio.get_running_loop()
    started = loop.time()
    assert await aws.bodies(url) == ["later"]
    assert loop.time() - started < 3


async def test_a_waiting_poll_ends_when_the_queue_goes_or_the_server_stops(
    cloud: FastAPI, aws: Aws
) -> None:
    url = await aws.queue("jobs")
    waiting = asyncio.create_task(aws.receive(url, WaitTimeSeconds=10))
    await asyncio.sleep(0.3)
    await aws.sqs("DeleteQueue", QueueUrl=url)
    cloud.state.signals.wake_all()
    assert await waiting == []
    other = await aws.queue("other")
    waiting = asyncio.create_task(aws.receive(other, WaitTimeSeconds=10))
    await asyncio.sleep(0.3)
    cloud.state.signals.stop()
    assert await waiting == []
    assert cloud.state.signals.waiting == {}


async def test_fifo_keeps_order_and_holds_a_group(aws: Aws) -> None:
    url = await aws.queue("a.fifo", ContentBasedDeduplication="true")
    for body, group in (("a1", "a"), ("a2", "a"), ("b1", "b"), ("a3", "a")):
        sent = await send(aws, url, body, MessageGroupId=group)
    assert int(sent["SequenceNumber"]) > 0
    [first] = await aws.receive(url, MaxNumberOfMessages=1, MessageSystemAttributeNames=["All"])
    assert first["Body"] == "a1" and first["Attributes"]["SequenceNumber"]
    assert await aws.bodies(url) == ["b1"]
    assert await aws.bodies(url) == []
    await aws.sqs("DeleteMessage", QueueUrl=url, ReceiptHandle=first["ReceiptHandle"])
    assert await aws.bodies(url, VisibilityTimeout=0) == ["a2", "a3"]


async def test_fifo_rules(aws: Aws) -> None:
    url = await aws.queue("a.fifo")
    missing = aws.sqs("SendMessage", QueueUrl=url, MessageBody="x", MessageDeduplicationId="1")
    assert await refusal(missing) == "MissingParameter"
    no_id = aws.sqs("SendMessage", QueueUrl=url, MessageBody="x", MessageGroupId="g")
    assert await refusal(no_id) == "InvalidParameterValue"
    delayed = aws.sqs(
        "SendMessage",
        QueueUrl=url,
        MessageBody="x",
        MessageGroupId="g",
        MessageDeduplicationId="1",
        DelaySeconds=1,
    )
    assert await refusal(delayed) == "InvalidParameterValue"
    standard = await aws.queue("plain")
    attempt = aws.receive(standard, ReceiveRequestAttemptId="1")
    assert await refusal(attempt) == "InvalidParameterValue"


async def test_fifo_deduplication(cloud: FastAPI, aws: Aws) -> None:
    url = await aws.queue("a.fifo")
    first = await send(aws, url, "1", MessageGroupId="g", MessageDeduplicationId="k")
    again = await send(aws, url, "2", MessageGroupId="h", MessageDeduplicationId="k")
    assert again["MessageId"] == first["MessageId"]
    assert again["SequenceNumber"] == first["SequenceNumber"]
    assert await aws.bodies(url) == ["1"]
    async with cloud.state.sessions.begin() as session:
        await session.execute(update(CloudDedup).values(expires_at="2020-01-01Z"))
    later = await send(aws, url, "3", MessageGroupId="h", MessageDeduplicationId="k")
    assert later["MessageId"] != first["MessageId"]
    scoped = await aws.queue("s.fifo", DeduplicationScope="messageGroup")
    one = await send(aws, scoped, MessageGroupId="g", MessageDeduplicationId="k")
    two = await send(aws, scoped, MessageGroupId="h", MessageDeduplicationId="k")
    assert one["MessageId"] != two["MessageId"]


async def test_fifo_receipt_and_attempt_id(aws: Aws) -> None:
    url = await aws.queue("a.fifo", ContentBasedDeduplication="true")
    entries = [{"Id": str(n), "MessageBody": str(n), "MessageGroupId": "g"} for n in range(2)]
    await aws.sqs("SendMessageBatch", QueueUrl=url, Entries=[*entries, {"Id": "x"}])
    first = await aws.receive(url, ReceiveRequestAttemptId="try")
    again = await aws.receive(url, ReceiveRequestAttemptId="try", VisibilityTimeout=5)
    assert [m["ReceiptHandle"] for m in again] == [m["ReceiptHandle"] for m in first]
    handle = first[0]["ReceiptHandle"]
    await aws.sqs(
        "ChangeMessageVisibility", QueueUrl=url, ReceiptHandle=handle, VisibilityTimeout=0
    )
    # An expired handle of a FIFO queue cannot delete.
    delete = aws.sqs("DeleteMessage", QueueUrl=url, ReceiptHandle=handle)
    assert await refusal(delete) == "ReceiptHandleIsInvalid"


async def test_dead_letter_queue(aws: Aws) -> None:
    policy = f'{{"deadLetterTargetArn": "{arn("dead")}", "maxReceiveCount": 2}}'
    dead = await aws.queue("dead")
    url = await aws.queue("jobs", RedrivePolicy=policy)
    sent = await send(aws, url, "poison")
    for _ in range(2):
        assert await aws.bodies(url, VisibilityTimeout=0) == ["poison"]
    assert await aws.bodies(url, VisibilityTimeout=0) == []
    [moved] = await aws.receive(dead, MessageSystemAttributeNames=["All"])
    assert moved["MessageId"] == sent["MessageId"]
    assert moved["Attributes"]["DeadLetterQueueSourceArn"] == arn("jobs")
    assert moved["Attributes"]["ApproximateReceiveCount"] == "3"


async def test_fifo_dead_letter_queue(aws: Aws) -> None:
    policy = f'{{"deadLetterTargetArn": "{arn("dead.fifo")}", "maxReceiveCount": 1}}'
    dead = await aws.queue("dead.fifo")
    url = await aws.queue("a.fifo", RedrivePolicy=policy, ContentBasedDeduplication="true")
    await send(aws, url, "one", MessageGroupId="g")
    await send(aws, url, "two", MessageGroupId="g")
    assert await aws.bodies(url, VisibilityTimeout=0) == ["one", "two"]
    assert await aws.bodies(url, VisibilityTimeout=0) == []
    assert await aws.bodies(dead) == ["one", "two"]


async def test_a_deleted_dead_letter_queue_keeps_delivering(aws: Aws) -> None:
    policy = f'{{"deadLetterTargetArn": "{arn("dead")}", "maxReceiveCount": 1}}'
    dead = await aws.queue("dead")
    url = await aws.queue("jobs", RedrivePolicy=policy)
    await aws.sqs("DeleteQueue", QueueUrl=dead)
    await send(aws, url)
    for _ in range(2):
        assert await aws.bodies(url, VisibilityTimeout=0) == ["x"]


async def test_many_consumers_get_each_message_once(aws: Aws) -> None:
    url = await aws.queue("jobs")
    for start in range(0, 60, 10):
        entries = [{"Id": str(n), "MessageBody": str(n)} for n in range(start, start + 10)]
        await aws.sqs("SendMessageBatch", QueueUrl=url, Entries=entries)
    got = await asyncio.gather(*(aws.bodies(url) for _ in range(8)))
    seen = [body for batch in got for body in batch]
    assert len(seen) == len(set(seen)) == 60


async def test_many_consumers_keep_fifo_order(aws: Aws) -> None:
    url = await aws.queue("a.fifo", ContentBasedDeduplication="true")
    for index in range(6):
        entries = [
            {"Id": str(g), "MessageBody": f"{g}:{index}", "MessageGroupId": str(g)}
            for g in range(3)
        ]
        await aws.sqs("SendMessageBatch", QueueUrl=url, Entries=entries)
    order: dict[str, list[int]] = {}

    async def consume() -> None:
        while batch := await aws.receive(url, MaxNumberOfMessages=2):
            for message in batch:
                group, index = message["Body"].split(":")
                order.setdefault(group, []).append(int(index))
                await aws.sqs("DeleteMessage", QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])

    await asyncio.gather(*(consume() for _ in range(4)))
    assert order == {str(g): list(range(6)) for g in range(3)}
