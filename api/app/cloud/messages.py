"""Sending, receiving, deleting and hiding messages."""

import base64
import hashlib
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import params, queues
from app.cloud.context import Context
from app.cloud.errors import CloudError, invalid
from app.cloud.params import Params
from app.models import CloudDedup, CloudGroup, CloudMessage, CloudQueue

# The channel that wakes long polls. The payload is the queue's row id.
CHANNEL = "cloud_queue"
LARGEST = 1048576
MAX_ATTRIBUTES = 100
MAX_IN_FLIGHT = 120_000
LONGEST_HIDDEN = timedelta(hours=12)
DEDUP_FOR = timedelta(minutes=5)
ATTEMPT_FOR = timedelta(minutes=5)
ATTRIBUTE_NAME = re.compile(r"(?!\.)(?!.*\.\.)[A-Za-z0-9_.-]{1,256}(?<!\.)")
DATA_TYPE = re.compile(r"(String|Number|Binary)(\..+)?", re.DOTALL)
TOKEN = re.compile(r"[\x21-\x7e]{1,128}")
# The characters XML allows, which are the ones SQS takes.
FORBIDDEN = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
SYSTEM_NAMES = (
    "SenderId",
    "SentTimestamp",
    "ApproximateReceiveCount",
    "ApproximateFirstReceiveTimestamp",
    "SequenceNumber",
    "MessageDeduplicationId",
    "MessageGroupId",
    "AWSTraceHeader",
    "DeadLetterQueueSourceArn",
)


@dataclass(frozen=True)
class Prepared:
    body: str
    attributes: dict[str, Any]
    system_attributes: dict[str, Any]
    delay: int | None
    group: str | None
    dedup: str | None
    size: int


def md5(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def attributes_md5(attributes: dict[str, Any]) -> str:
    """As in the Developer Guide, "Calculating the MD5 message digest for message attributes"."""
    buffer = b""
    for name in sorted(attributes):
        value = attributes[name]
        data_type: str = value["DataType"]
        binary = data_type.startswith("Binary")
        raw = base64.b64decode(value["BinaryValue"]) if binary else value["StringValue"].encode()
        for part in (name.encode(), data_type.encode()):
            buffer += struct.pack("!I", len(part)) + part
        buffer += bytes([2 if binary else 1]) + struct.pack("!I", len(raw)) + raw
    return md5(buffer)


def check_characters(value: str) -> str:
    if FORBIDDEN.search(value):
        raise CloudError("InvalidMessageContents", "The message holds characters SQS refuses.")
    return value


def _attributes(given: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """The attributes as stored, and their size in bytes."""
    found: dict[str, Any] = {}
    size = 0
    if len(given) > MAX_ATTRIBUTES:
        raise invalid(f"A message can have at most {MAX_ATTRIBUTES} attributes.")
    for name, value in given.items():
        if not ATTRIBUTE_NAME.fullmatch(name) or name.lower().startswith(("aws.", "amazon.")):
            raise invalid(f"{name!r} is not a message attribute name.")
        if not isinstance(value, dict):
            raise invalid(f"The attribute {name} must have a DataType and a value.")
        entry = cast("dict[str, Any]", value)
        data_type = entry.get("DataType")
        if not isinstance(data_type, str) or len(data_type) > 256:
            raise invalid(f"The attribute {name} has no valid DataType.")
        if not DATA_TYPE.fullmatch(data_type):
            raise invalid("A DataType is String, Number or Binary, with an optional .label.")
        if "StringListValues" in entry or "BinaryListValues" in entry:
            raise invalid("List values are reserved by SQS and not supported.")
        field = "BinaryValue" if data_type.startswith("Binary") else "StringValue"
        content = entry.get(field)
        if not isinstance(content, str) or not content:
            raise invalid(f"The attribute {name} needs a {field}.")
        if field == "BinaryValue":
            try:
                length = len(base64.b64decode(content, validate=True))
            except ValueError:
                raise invalid(f"The attribute {name} is not base64.") from None
        else:
            length = len(check_characters(content).encode())
        check_characters(data_type)
        size += len(name) + len(data_type.encode()) + length
        found[name] = {"DataType": data_type, field: content}
    return found, size


def prepare(request: Params) -> Prepared:
    """Checks what does not depend on the queue."""
    body = params.text(request, "MessageBody")
    if not body:
        raise CloudError("MissingParameter", "The request must contain the parameter MessageBody.")
    check_characters(body)
    attributes, size = _attributes(params.mapping(request, "MessageAttributes"))
    system, _ = _attributes(params.mapping(request, "MessageSystemAttributes"))
    if set(system) - {"AWSTraceHeader"}:
        raise invalid("AWSTraceHeader is the only system attribute that can be sent.")
    group = params.optional_text(request, "MessageGroupId")
    dedup = params.optional_text(request, "MessageDeduplicationId")
    for name, value in (("MessageGroupId", group), ("MessageDeduplicationId", dedup)):
        if value is not None and not TOKEN.fullmatch(value):
            raise invalid(f"{name} is 1 to 128 letters, digits and punctuation.")
    delay = params.number(request, "DelaySeconds", 0, 900, None)
    return Prepared(body, attributes, system, delay, group, dedup, len(body.encode()) + size)


async def notify(session: AsyncSession, queue_id: int) -> None:
    """Delivered when the transaction commits."""
    await session.execute(select(func.pg_notify(CHANNEL, str(queue_id))))


async def lock_group(session: AsyncSession, queue_id: int, group: str) -> None:
    """Held to the end of the transaction. Sends to a group then commit in sequence order."""
    await session.execute(
        insert(CloudGroup).values(queue_id=queue_id, group_id=group).on_conflict_do_nothing()
    )
    await session.execute(
        select(CloudGroup)
        .where(CloudGroup.queue_id == queue_id, CloudGroup.group_id == group)
        .with_for_update()
    )


async def put(
    session: AsyncSession, queue: CloudQueue, message: Prepared, sender: str, now: datetime
) -> dict[str, Any]:
    """Add the message to the queue. Never commits, so it is part of the caller's transaction."""
    limit = queues.number_of(queue, "MaximumMessageSize")
    if message.size > limit:
        raise invalid(f"One or more parameters are invalid. Message must be shorter than {limit}.")
    message_id = uuid4()
    delay = message.delay
    dedup, scope = message.dedup, ""
    if queues.is_fifo(queue):
        if message.group is None:
            raise CloudError("MissingParameter", "A FIFO queue needs a MessageGroupId.")
        if delay:
            raise invalid("A FIFO queue takes DelaySeconds on the queue, not on a message.")
        if dedup is None:
            if queue.attributes.get("ContentBasedDeduplication") != "true":
                raise invalid(
                    "The queue needs ContentBasedDeduplication or a MessageDeduplicationId."
                )
            dedup = hashlib.sha256(message.body.encode()).hexdigest()
        if queue.attributes.get("DeduplicationScope") == "messageGroup":
            scope = message.group
        await lock_group(session, queue.id, message.group)
    elif dedup is not None:
        raise invalid("MessageDeduplicationId is for FIFO queues.")
    if delay is None:
        delay = queues.number_of(queue, "DelaySeconds")
    answer: dict[str, Any] = {"MD5OfMessageBody": md5(message.body.encode())}
    if message.attributes:
        answer["MD5OfMessageAttributes"] = attributes_md5(message.attributes)
    if message.system_attributes:
        answer["MD5OfMessageSystemAttributes"] = attributes_md5(message.system_attributes)

    record: CloudDedup | None = None
    if queues.is_fifo(queue):
        key = (queue.id, scope, dedup)
        fresh = {"message_id": message_id, "sequence": 0, "expires_at": now + DEDUP_FOR}
        claimed = await session.scalar(
            insert(CloudDedup)
            .values(queue_id=queue.id, scope=scope, dedup_id=dedup, **fresh)
            .on_conflict_do_update(
                index_elements=["queue_id", "scope", "dedup_id"],
                set_=fresh,
                where=CloudDedup.expires_at <= now,
            )
            .returning(CloudDedup.message_id)
        )
        record = await session.get_one(CloudDedup, key, populate_existing=True)
        if claimed is None:
            # A repeat is accepted and answers as the first send did.
            return answer | {
                "MessageId": str(record.message_id),
                "SequenceNumber": str(record.sequence),
            }

    row = CloudMessage(
        queue_id=queue.id,
        message_id=message_id,
        body=message.body,
        attributes=message.attributes,
        system_attributes=message.system_attributes,
        group_id=message.group,
        dedup_id=dedup,
        sender=sender,
        sent_at=now,
        visible_at=now + timedelta(seconds=delay),
    )
    session.add(row)
    await session.flush()
    answer["MessageId"] = str(message_id)
    if record is not None:
        record.sequence = row.id
        answer["SequenceNumber"] = str(row.id)
    await notify(session, queue.id)
    return answer


async def send_message(context: Context, request: Params) -> dict[str, Any]:
    queue = await queues.find(context, request)
    message = prepare(request)
    return await put(context.session, queue, message, context.caller.key_id, context.now)


def entries(request: Params) -> list[dict[str, Any]]:
    found: object = request.get("Entries")
    if not isinstance(found, list) or not found:
        raise CloudError("EmptyBatchRequest", "A batch request must contain an entry.")
    items = cast("list[object]", found)
    if len(items) > 10:
        raise CloudError("TooManyEntriesInBatchRequest", "A batch holds at most 10 entries.")
    if not all(isinstance(item, dict) for item in items):
        raise invalid("Every batch entry is a structure.")
    batch = cast("list[dict[str, Any]]", items)
    ids = [params.text(item, "Id") for item in batch]
    if not all(re.fullmatch(r"[A-Za-z0-9_-]{1,80}", entry_id) for entry_id in ids):
        raise CloudError("InvalidBatchEntryId", "An Id is up to 80 letters, digits, - and _.")
    if len(set(ids)) != len(ids):
        raise CloudError("BatchEntryIdsNotDistinct", "Two entries have the same Id.")
    return batch


def failure(entry_id: str, error: CloudError) -> dict[str, Any]:
    return {
        "Id": entry_id,
        "SenderFault": True,
        "Code": error.query_code,
        "Message": error.message,
    }


async def send_message_batch(context: Context, request: Params) -> dict[str, Any]:
    queue = await queues.find(context, request)
    batch = entries(request)
    prepared: list[tuple[str, Prepared]] = []
    failed: list[dict[str, Any]] = []
    for entry in batch:
        try:
            prepared.append((entry["Id"], prepare(entry)))
        except CloudError as error:
            failed.append(failure(entry["Id"], error))
    if sum(message.size for _, message in prepared) > LARGEST:
        raise CloudError("BatchRequestTooLong", "The batch is larger than 1048576 bytes.")
    if queues.is_fifo(queue):
        # Taken in one order, so two batches cannot wait for each other.
        for group in sorted({m.group for _, m in prepared if m.group is not None}):
            await lock_group(context.session, queue.id, group)
    done: list[dict[str, Any]] = []
    for entry_id, message in prepared:
        try:
            sent = await put(context.session, queue, message, context.caller.key_id, context.now)
            done.append({"Id": entry_id} | sent)
        except CloudError as error:
            failed.append(failure(entry_id, error))
    return {"Successful": done, "Failed": failed}


def handle(row: CloudMessage) -> str:
    return base64.urlsafe_b64encode(f"{row.queue_id}:{row.id}:{row.receipt}".encode()).decode()


def read_handle(request: Params) -> tuple[int, int, UUID]:
    value = params.text(request, "ReceiptHandle")
    try:
        queue_id, row_id, receipt = base64.urlsafe_b64decode(value).decode().split(":")
        return int(queue_id), int(row_id), UUID(receipt)
    except ValueError:
        raise CloudError("ReceiptHandleIsInvalid", "The receipt handle is not valid.") from None


async def _held(context: Context, queue: CloudQueue, request: Params) -> tuple[CloudMessage, UUID]:
    """The handle's message, locked, or None when it is gone from the queue."""
    queue_id, row_id, receipt = read_handle(request)
    if queue_id != queue.id:
        raise CloudError("ReceiptHandleIsInvalid", "The receipt handle is of another queue.")
    row = await context.session.get(CloudMessage, row_id, with_for_update=True)
    if row is None or row.queue_id != queue.id:
        raise KeyError(row_id)
    return row, receipt


async def _delete(context: Context, queue: CloudQueue, request: Params) -> None:
    try:
        row, receipt = await _held(context, queue, request)
    except KeyError:
        return
    stale = row.receipt != receipt
    if queues.is_fifo(queue):
        if stale or row.visible_at <= context.now:
            raise CloudError("ReceiptHandleIsInvalid", "The receipt handle has expired.")
    elif stale:
        # Amazon answers success and keeps the message another consumer now holds.
        return
    await context.session.delete(row)
    if queues.is_fifo(queue):
        await notify(context.session, queue.id)


async def _change(context: Context, queue: CloudQueue, request: Params) -> None:
    timeout = params.number(request, "VisibilityTimeout", 0, 43200, None)
    if timeout is None:
        raise CloudError("MissingParameter", "The request must contain VisibilityTimeout.")
    try:
        row, receipt = await _held(context, queue, request)
    except KeyError:
        raise invalid("The message does not exist or is not available.") from None
    if row.receipt != receipt:
        raise CloudError("ReceiptHandleIsInvalid", "The receipt handle has expired.")
    if row.visible_at <= context.now or row.received_at is None:
        raise CloudError("MessageNotInflight", "The message is not in flight.")
    until = context.now + timedelta(seconds=timeout)
    if until - row.received_at > LONGEST_HIDDEN:
        raise invalid("A message can be hidden for at most 12 hours from when it was received.")
    row.visible_at = until
    await notify(context.session, queue.id)


async def delete_message(context: Context, request: Params) -> dict[str, Any]:
    await _delete(context, await queues.find(context, request), request)
    return {}


async def change_message_visibility(context: Context, request: Params) -> dict[str, Any]:
    await _change(context, await queues.find(context, request), request)
    return {}


async def _each(
    context: Context,
    request: Params,
    action: Callable[[Context, CloudQueue, Params], Any],
) -> dict[str, Any]:
    queue = await queues.find(context, request)
    done: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for entry in entries(request):
        try:
            await action(context, queue, entry)
            done.append({"Id": entry["Id"]})
        except CloudError as error:
            failed.append(failure(entry["Id"], error))
    return {"Successful": done, "Failed": failed}


async def delete_message_batch(context: Context, request: Params) -> dict[str, Any]:
    return await _each(context, request, _delete)


async def change_message_visibility_batch(context: Context, request: Params) -> dict[str, Any]:
    return await _each(context, request, _change)


def relocate(row: CloudMessage, queue_id: int, now: datetime) -> None:
    row.queue_id = queue_id
    row.queue_receives = 0
    row.receipt = None
    row.attempt_id = None
    row.visible_at = now


async def _dead_letter(context: Context, row: CloudMessage, source: str, dead: CloudQueue) -> None:
    relocate(row, dead.id, context.now)
    row.dead_letter_source = queues.arn(context.settings, source)
    if queues.is_fifo(dead):
        # A FIFO dead letter queue counts retention from the move.
        row.sent_at = context.now
        await lock_group(context.session, dead.id, row.group_id or "")
    await notify(context.session, dead.id)


@dataclass(frozen=True)
class Receive:
    """One ReceiveMessage request, already checked."""

    queue: CloudQueue
    count: int
    visibility: timedelta
    wait: int
    attempt: str | None
    system_names: list[str]
    attribute_names: list[str]


async def read_receive(context: Context, request: Params) -> Receive:
    queue = await queues.find(context, request)
    count = params.number(request, "MaxNumberOfMessages", 1, 10, 1)
    hidden = params.number(
        request, "VisibilityTimeout", 0, 43200, queues.number_of(queue, "VisibilityTimeout")
    )
    wait = params.number(
        request,
        "WaitTimeSeconds",
        0,
        20,
        queues.number_of(queue, "ReceiveMessageWaitTimeSeconds"),
    )
    assert count is not None and hidden is not None and wait is not None
    attempt = params.optional_text(request, "ReceiveRequestAttemptId")
    if attempt is not None and (not queues.is_fifo(queue) or not TOKEN.fullmatch(attempt)):
        raise invalid("ReceiveRequestAttemptId is up to 128 characters, for FIFO queues.")
    system = params.texts(request, "MessageSystemAttributeNames") + params.texts(
        request, "AttributeNames"
    )
    return Receive(
        queue,
        count,
        timedelta(seconds=hidden),
        wait,
        attempt,
        system,
        params.texts(request, "MessageAttributeNames"),
    )


def _kept(context: Context, queue: CloudQueue) -> datetime:
    return context.now - timedelta(seconds=queues.number_of(queue, "MessageRetentionPeriod"))


def _take(context: Context, receive: Receive, row: CloudMessage) -> None:
    row.receives += 1
    row.queue_receives += 1
    row.first_received_at = row.first_received_at or context.now
    row.received_at = context.now
    row.receipt = uuid4()
    row.attempt_id = receive.attempt
    row.visible_at = context.now + receive.visibility


async def _dead_queue(context: Context, queue: CloudQueue) -> tuple[CloudQueue | None, int]:
    policy = queues.redrive_of(queue)
    if policy is None:
        return None, 0
    return await queues.by_name(context.session, policy[0]), policy[1]


async def _standard(context: Context, receive: Receive) -> list[CloudMessage]:
    queue = receive.queue
    dead, most = await _dead_queue(context, queue)
    taken: list[CloudMessage] = []
    # Again after a move to the dead letter queue, to fill the request.
    while True:
        rows = list(
            await context.session.scalars(
                select(CloudMessage)
                .where(
                    CloudMessage.queue_id == queue.id,
                    CloudMessage.visible_at <= context.now,
                    CloudMessage.sent_at > _kept(context, queue),
                )
                .order_by(CloudMessage.visible_at, CloudMessage.id)
                .limit(receive.count - len(taken))
                .with_for_update(skip_locked=True)
            )
        )
        moved = False
        for row in rows:
            if dead and row.queue_receives >= most:
                await _dead_letter(context, row, queue.name, dead)
                moved = True
            else:
                _take(context, receive, row)
                taken.append(row)
        await context.session.flush()
        if not moved:
            break
    return taken


async def _fifo(context: Context, receive: Receive) -> list[CloudMessage]:
    """A group with a message in flight gives nothing, and a group goes to one consumer at once."""
    queue = receive.queue
    dead, most = await _dead_queue(context, queue)
    of_group = (
        CloudMessage.queue_id == queue.id,
        CloudMessage.group_id == CloudGroup.group_id,
        CloudMessage.sent_at > _kept(context, queue),
    )
    in_flight = exists().where(
        *of_group, CloudMessage.visible_at > context.now, CloudMessage.receipt.is_not(None)
    )
    oldest = (
        select(func.min(CloudMessage.id))
        .where(*of_group, CloudMessage.visible_at <= context.now)
        .scalar_subquery()
    )
    taken: list[CloudMessage] = []
    moved = True
    while moved and not taken:
        moved = False
        groups = await context.session.scalars(
            select(CloudGroup.group_id)
            .where(CloudGroup.queue_id == queue.id, oldest.is_not(None), ~in_flight)
            .order_by(oldest)
            .limit(receive.count)
            .with_for_update(skip_locked=True)
        )
        for group in list(groups):
            # Read again now the group is locked: another consumer may just have committed.
            rows = list(
                await context.session.scalars(
                    select(CloudMessage)
                    .where(
                        CloudMessage.queue_id == queue.id,
                        CloudMessage.group_id == group,
                        CloudMessage.sent_at > _kept(context, queue),
                    )
                    .order_by(CloudMessage.id)
                    .limit(receive.count)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if any(row.receipt and row.visible_at > context.now for row in rows):
                continue
            for row in rows:
                if len(taken) == receive.count or row.visible_at > context.now:
                    break
                if dead and row.queue_receives >= most:
                    await _dead_letter(context, row, queue.name, dead)
                    moved = True
                else:
                    _take(context, receive, row)
                    taken.append(row)
            await context.session.flush()
    return taken


async def _repeated(context: Context, receive: Receive) -> list[CloudMessage]:
    """The same attempt id gets the same messages and handles again."""
    rows = list(
        await context.session.scalars(
            select(CloudMessage)
            .where(
                CloudMessage.queue_id == receive.queue.id,
                CloudMessage.attempt_id == receive.attempt,
                CloudMessage.received_at > context.now - ATTEMPT_FOR,
                CloudMessage.visible_at > context.now,
            )
            .order_by(CloudMessage.id)
            .with_for_update()
        )
    )
    for row in rows:
        row.visible_at = context.now + receive.visibility
    return rows


def _wanted(name: str, patterns: list[str]) -> bool:
    return any(
        pattern in ("All", ".*", name) or (pattern.endswith(".*") and name.startswith(pattern[:-1]))
        for pattern in patterns
    )


def _millis(when: datetime) -> str:
    return str(int(when.timestamp() * 1000))


def shown(receive: Receive, row: CloudMessage) -> dict[str, Any]:
    message: dict[str, Any] = {
        "MessageId": str(row.message_id),
        "ReceiptHandle": handle(row),
        "MD5OfBody": md5(row.body.encode()),
        "Body": row.body,
    }
    assert row.first_received_at is not None
    system = {
        "SenderId": row.sender,
        "SentTimestamp": _millis(row.sent_at),
        "ApproximateReceiveCount": str(row.receives),
        "ApproximateFirstReceiveTimestamp": _millis(row.first_received_at),
        "SequenceNumber": str(row.id) if row.dedup_id is not None else None,
        "MessageDeduplicationId": row.dedup_id,
        "MessageGroupId": row.group_id,
        "AWSTraceHeader": row.system_attributes.get("AWSTraceHeader", {}).get("StringValue"),
        "DeadLetterQueueSourceArn": row.dead_letter_source,
    }
    asked = {
        name: value
        for name, value in system.items()
        if value is not None and _wanted(name, receive.system_names)
    }
    if asked:
        message["Attributes"] = asked
    attributes = {
        name: value
        for name, value in row.attributes.items()
        if _wanted(name, receive.attribute_names)
    }
    if attributes:
        message["MessageAttributes"] = attributes
        message["MD5OfMessageAttributes"] = attributes_md5(attributes)
    return message


async def take(context: Context, receive: Receive) -> list[dict[str, Any]]:
    """One look into the queue. Long polling calls it again when something changes."""
    if context.caller.queue_prefix is not None and receive.wait == 0:
        in_flight = (
            select(CloudMessage.id)
            .where(
                CloudMessage.queue_id == receive.queue.id,
                CloudMessage.visible_at > context.now,
                CloudMessage.receipt.is_not(None),
            )
            .limit(MAX_IN_FLIGHT)
            .subquery()
        )
        counted = await context.session.scalar(select(func.count()).select_from(in_flight))
        if counted == MAX_IN_FLIGHT:
            raise CloudError("OverLimit", "Too many messages are in flight.")
    rows = await _repeated(context, receive) if receive.attempt else []
    if not rows:
        fifo = queues.is_fifo(receive.queue)
        rows = await (_fifo(context, receive) if fifo else _standard(context, receive))
    return [shown(receive, row) for row in rows]


async def next_visible(session: AsyncSession, queue_id: int, now: datetime) -> datetime | None:
    """When a hidden or delayed message of the queue comes back."""
    return await session.scalar(
        select(func.min(CloudMessage.visible_at)).where(
            CloudMessage.queue_id == queue_id, CloudMessage.visible_at > now
        )
    )


async def expire(session: AsyncSession, now: datetime) -> None:
    """Remove what is older than its queue's retention, and old deduplication ids."""
    for queue in list(await session.scalars(select(CloudQueue))):
        kept = now - timedelta(seconds=queues.number_of(queue, "MessageRetentionPeriod"))
        await session.execute(
            delete(CloudMessage).where(
                CloudMessage.queue_id == queue.id, CloudMessage.sent_at <= kept
            )
        )
    await session.execute(delete(CloudDedup).where(CloudDedup.expires_at <= now))
