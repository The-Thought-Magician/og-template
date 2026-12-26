"""Message move tasks: sending a dead letter queue's messages back."""

import base64
import json
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import messages, params, queues
from app.cloud.context import Context, wake_worker
from app.cloud.errors import CloudError, invalid
from app.cloud.params import Params
from app.config import Settings
from app.models import CloudMessage, CloudMoveTask, CloudQueue

# Moved in one transaction, and the most per second that can be asked for.
BATCH = 500


def not_found(what: str) -> CloudError:
    return CloudError("ResourceNotFoundException", f"The {what} does not exist.")


async def _queue(context: Context, value: str) -> CloudQueue:
    name = queues.name_in_arn(context.settings, value)
    if name is None:
        raise not_found("queue")
    queues.allow(context, name)
    queue = await queues.by_name(context.session, name, lock=True)
    if queue is None:
        raise not_found("queue")
    return queue


def task_handle(task: CloudMoveTask) -> str:
    value = {"taskId": str(task.id), "sourceArn": task.source_arn}
    return base64.b64encode(json.dumps(value).encode()).decode()


async def start_message_move_task(context: Context, request: Params) -> dict[str, Any]:
    source_arn = params.text(request, "SourceArn")
    destination_arn = params.optional_text(request, "DestinationArn")
    rate = params.number(request, "MaxNumberOfMessagesPerSecond", 1, BATCH, None)
    source = await _queue(context, source_arn)
    sources = await queues.sources_of(context, source.name)
    if not sources:
        raise invalid("Source queue must be configured as a Dead Letter Queue.")
    if destination_arn is None:
        for name in sources:
            queues.allow(context, name)
    else:
        destination = await _queue(context, destination_arn)
        if queues.is_fifo(destination) != queues.is_fifo(source) or destination.id == source.id:
            raise invalid("The destination is another queue of the same type.")
    running = await context.session.scalar(
        select(CloudMoveTask.id).where(
            CloudMoveTask.source_arn == source_arn, CloudMoveTask.status == "RUNNING"
        )
    )
    if running:
        raise invalid("There is already an active message movement task for this queue.")
    count, last = (
        await context.session.execute(
            select(func.count(), func.coalesce(func.max(CloudMessage.id), 0)).where(
                CloudMessage.queue_id == source.id
            )
        )
    ).one()
    assert context.caller.queue_prefix is not None
    task = CloudMoveTask(
        id=uuid4(),
        source_arn=source_arn,
        destination_arn=destination_arn,
        max_per_second=rate,
        status="RUNNING",
        to_move=count,
        last_message=last,
        started_at=context.now,
        next_at=context.now,
        queue_prefix=context.caller.queue_prefix,
    )
    context.session.add(task)
    await wake_worker(context.session)
    return {"TaskHandle": task_handle(task)}


async def cancel_message_move_task(context: Context, request: Params) -> dict[str, Any]:
    value = params.text(request, "TaskHandle")
    try:
        task_id = UUID(json.loads(base64.b64decode(value))["taskId"])
    except (ValueError, KeyError, TypeError):
        raise not_found("task") from None
    task = await context.session.get(CloudMoveTask, task_id, with_for_update=True)
    if task is None or task.status != "RUNNING":
        raise not_found("running task")
    queues.allow(context, task.source_arn.rpartition(":")[2])
    task.status = "CANCELLED"
    return {"ApproximateNumberOfMessagesMoved": task.moved}


async def list_message_move_tasks(context: Context, request: Params) -> dict[str, Any]:
    source_arn = params.text(request, "SourceArn")
    size = params.number(request, "MaxResults", 1, 10, 1)
    await _queue(context, source_arn)
    tasks = await context.session.scalars(
        select(CloudMoveTask)
        .where(CloudMoveTask.source_arn == source_arn)
        .order_by(CloudMoveTask.started_at.desc())
        .limit(size)
    )
    results: list[dict[str, Any]] = []
    for task in tasks:
        entry: dict[str, Any] = {
            "Status": task.status,
            "SourceArn": task.source_arn,
            "ApproximateNumberOfMessagesMoved": task.moved,
            "ApproximateNumberOfMessagesToMove": task.to_move,
            "StartedTimestamp": int(task.started_at.timestamp() * 1000),
        }
        optional = {
            "TaskHandle": task_handle(task) if task.status == "RUNNING" else None,
            "DestinationArn": task.destination_arn,
            "MaxNumberOfMessagesPerSecond": task.max_per_second,
            "FailureReason": task.failure,
        }
        results.append(entry | {k: v for k, v in optional.items() if v is not None})
    return {"Results": results}


def _left(task: CloudMoveTask, source: CloudQueue) -> tuple[ColumnElement[bool], ...]:
    return (CloudMessage.queue_id == source.id, CloudMessage.id <= task.last_message)


async def _move(
    session: AsyncSession,
    settings: Settings,
    task: CloudMoveTask,
    row: CloudMessage,
    now: datetime,
) -> str | None:
    """Return why the message cannot be moved."""
    arn = task.destination_arn or row.dead_letter_source
    name = queues.name_in_arn(settings, arn) if arn else None
    destination = await queues.by_name(session, name) if name else None
    if destination is None:
        return "CouldNotDetermineMessageSource"
    if not destination.name.startswith(task.queue_prefix):
        return "AccessDenied"
    if queues.is_fifo(destination):
        await messages.lock_group(session, destination.id, row.group_id or "")
    # A new row: the message joins the end of the queue with a new id, as on Amazon.
    session.add(
        CloudMessage(
            queue_id=destination.id,
            message_id=uuid4(),
            body=row.body,
            attributes=row.attributes,
            system_attributes=row.system_attributes,
            group_id=row.group_id,
            dedup_id=row.dedup_id,
            sender=row.sender,
            sent_at=now,
            visible_at=now,
        )
    )
    await session.delete(row)
    await messages.notify(session, destination.id)
    task.moved += 1
    return None


async def run(session: AsyncSession, settings: Settings, now: datetime) -> datetime | None:
    """Move one batch of each due task. Return when the next batch is due."""
    tasks = await session.scalars(
        select(CloudMoveTask)
        .where(CloudMoveTask.status == "RUNNING", CloudMoveTask.next_at <= now)
        .with_for_update(skip_locked=True)
    )
    for task in list(tasks):
        name = task.source_arn.rpartition(":")[2]
        source = await queues.by_name(session, name)
        if source is None:
            task.status, task.failure = "FAILED", "SourceQueueDoesNotExist"
            continue
        rows = await session.scalars(
            select(CloudMessage)
            .where(*_left(task, source), CloudMessage.visible_at <= now)
            .order_by(CloudMessage.id)
            .limit(task.max_per_second or BATCH)
            .with_for_update(skip_locked=True)
        )
        for row in list(rows):
            problem = await _move(session, settings, task, row, now)
            if problem:
                task.status, task.failure = "FAILED", problem
                break
        await session.flush()
        remaining = await session.scalar(select(func.count()).where(*_left(task, source)))
        if task.status == "RUNNING" and not remaining:
            task.status = "COMPLETED"
        task.next_at = now + timedelta(seconds=1)
    return await session.scalar(
        select(func.min(CloudMoveTask.next_at)).where(CloudMoveTask.status == "RUNNING")
    )
