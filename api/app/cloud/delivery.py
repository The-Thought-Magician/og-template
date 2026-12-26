"""Fires the schedules.

Two steps, each in its own transaction. Planning turns a due time into an occurrence row.
Delivering sends the message and removes the row in one transaction, so an occurrence is
delivered once, even when the server is killed in between.

A time missed while the server was off is planned at the next start: of the missed times of
one schedule only the latest, and only if it is no older than the event's maximum age.
"""

import json
import logging
import random
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud import messages, queues, schedules, targets
from app.cloud.errors import CloudError
from app.cloud.expressions import At, parse
from app.config import Settings
from app.models import CloudOccurrence, CloudSchedule, CloudToken

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
# Amazon's defaults.
MAX_AGE = 86400
MAX_RETRIES = 185
# Amazon does not publish its waits between retries. Ours double from this up to an hour.
FIRST_RETRY = 10
LONGEST_RETRY = 3600
# Longer than the largest age plus the largest window, so nothing still alive is skipped.
LOOK_BACK = timedelta(days=3)
# A ClientToken protects a request against being repeated for this long.
TOKEN_KEPT = timedelta(hours=24)


def window(config: dict[str, Any]) -> timedelta:
    return timedelta(minutes=config["FlexibleTimeWindow"].get("MaximumWindowInMinutes", 0))


def _end(config: dict[str, Any], once: bool) -> datetime | None:
    end = None if once else config.get("EndDate")
    return None if end is None else schedules.timestamp(end)


async def _finish(session: AsyncSession, schedule: CloudSchedule) -> None:
    """Delete a schedule that asked for it once nothing is left to do."""
    if schedule.next_at is not None or schedule.config["ActionAfterCompletion"] != "DELETE":
        return
    waiting = await session.scalar(
        select(func.count()).where(CloudOccurrence.schedule_id == schedule.id)
    )
    if not waiting:
        await session.delete(schedule)


async def plan(session: AsyncSession, now: datetime) -> None:
    due = await session.scalars(
        select(CloudSchedule).where(CloudSchedule.next_at <= now).with_for_update(skip_locked=True)
    )
    for schedule in list(due):
        config = schedule.config
        expression = parse(config["ScheduleExpression"], config["ScheduleExpressionTimezone"])
        end = _end(config, isinstance(expression, At))
        nominal = schedule.next_at
        assert nominal is not None
        if nominal < now - LOOK_BACK:
            recent = expression.next_after(now - LOOK_BACK, schedule.anchor)
            if recent and recent <= now and (end is None or recent <= end):
                nominal = recent
        following = expression.next_after(nominal, schedule.anchor)
        while following and following <= now and (end is None or following <= end):
            nominal, following = following, expression.next_after(following, schedule.anchor)
        schedule.next_at = None if following and end and following > end else following
        # Inside the window a time is picked from what is left of it. After it, at once.
        latest = max(now, nominal + window(config))
        earliest = max(now, nominal)
        run_at = earliest + (latest - earliest) * random.random()
        await session.execute(
            insert(CloudOccurrence)
            .values(schedule_id=schedule.id, scheduled_at=nominal, run_at=run_at)
            .on_conflict_do_nothing()
        )


def _text(value: str) -> dict[str, str]:
    return {"DataType": "String", "StringValue": value}


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _request(
    settings: Settings,
    schedule: CloudSchedule,
    occurrence: CloudOccurrence,
    execution: str,
) -> tuple[str, dict[str, Any]]:
    """The queue's name and the SendMessage request, with the placeholders filled in."""
    delivery = targets.read(settings, schedule.config["Target"])
    arn = schedules.schedule_arn(settings, schedule.group_name, schedule.name)
    values = {
        "<aws.scheduler.schedule-arn>": arn,
        "<aws.scheduler.scheduled-time>": _iso(occurrence.scheduled_at),
        "<aws.scheduler.execution-id>": execution,
        "<aws.scheduler.attempt-number>": str(occurrence.attempts + 1),
    }
    request = dict(delivery.request)
    body = request.get("MessageBody")
    if body is None:
        body = json.dumps(
            {
                "version": "0",
                "id": execution,
                "detail-type": "Scheduled Event",
                "source": "aws.scheduler",
                "account": settings.cloud_account_id,
                "time": _iso(occurrence.scheduled_at),
                "region": settings.cloud_region,
                "resources": [arn],
                "detail": "{}",
            }
        )
    for keyword, value in values.items():
        body = body.replace(keyword, value)
    request["MessageBody"] = body
    return delivery.queue, request


async def _send(session: AsyncSession, name: str, request: dict[str, Any], now: datetime) -> None:
    queue = await queues.by_name(session, name)
    if queue is None:
        raise queues.no_queue()
    await messages.put(session, queue, messages.prepare(request), "scheduler", now)


async def _dead_letter(
    session: AsyncSession,
    settings: Settings,
    schedule: CloudSchedule,
    occurrence: CloudOccurrence,
    request: dict[str, Any],
    error: CloudError,
    execution: str,
    exhausted: str,
    now: datetime,
) -> None:
    target = schedule.config["Target"]
    arn = schedules.schedule_arn(settings, schedule.group_name, schedule.name)
    log.warning("schedule %s gave up: %s", arn, error.query_code)
    dead = target.get("DeadLetterConfig", {}).get("Arn")
    if dead is None:
        return
    attributes = {
        "ERROR_CODE": _text(error.query_code),
        "ERROR_MESSAGE": _text(error.message),
        "EXECUTION_ID": _text(execution),
        "EXHAUSTED_RETRY_CONDITION": _text(exhausted),
        "IS_PAYLOAD_TRUNCATED": _text("false"),
        "RETRY_ATTEMPTS": _text(str(max(occurrence.attempts - 1, 0))),
        "SCHEDULED_TIME": _text(_iso(occurrence.scheduled_at)),
        "SCHEDULE_ARN": _text(arn),
        "TARGET_ARN": _text(target["Arn"]),
    }
    letter = {"MessageBody": json.dumps(request), "MessageAttributes": attributes}
    try:
        async with session.begin_nested():
            await _send(session, dead.rpartition(":")[2], letter, now)
    except CloudError as failed:
        log.error("schedule %s lost its dead letter: %s", arn, failed.query_code)


async def deliver_one(sessions: Sessions, settings: Settings, now: datetime) -> bool:
    """Deliver, retry or give up one due occurrence. False when none is due."""
    async with sessions.begin() as session:
        occurrence = await session.scalar(
            select(CloudOccurrence)
            .where(CloudOccurrence.run_at <= now)
            .order_by(CloudOccurrence.run_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if occurrence is None:
            return False
        schedule = await session.get_one(CloudSchedule, occurrence.schedule_id)
        policy = schedule.config["Target"].get("RetryPolicy", {})
        age = timedelta(seconds=policy.get("MaximumEventAgeInSeconds", MAX_AGE))
        execution = uuid4().hex[:16]
        name, request = _request(settings, schedule, occurrence, execution)
        exhausted = None
        error = CloudError("MaximumEventAgeExceeded", "The event is older than its maximum age.")
        if now - occurrence.scheduled_at > age + window(schedule.config):
            exhausted = "MaximumEventAgeInSeconds"
        else:
            try:
                async with session.begin_nested():
                    await _send(session, name, request, now)
            except CloudError as failed:
                error = failed
                occurrence.attempts += 1
                if occurrence.attempts > policy.get("MaximumRetryAttempts", MAX_RETRIES):
                    exhausted = "MaximumRetryAttempts"
                else:
                    wait = min(FIRST_RETRY * 2 ** min(occurrence.attempts - 1, 20), LONGEST_RETRY)
                    occurrence.run_at = now + timedelta(seconds=wait)
                    return True
        if exhausted:
            await _dead_letter(
                session,
                settings,
                schedule,
                occurrence,
                request,
                error,
                execution,
                exhausted,
                now,
            )
        await session.delete(occurrence)
        await session.flush()
        await _finish(session, schedule)
    return True


async def tick(sessions: Sessions, settings: Settings, now: datetime) -> datetime | None:
    """Plan and deliver what is due. Return when something is due next."""
    async with sessions.begin() as session:
        await plan(session, now)
    while await deliver_one(sessions, settings, now):
        pass
    async with sessions.begin() as session:
        await session.execute(delete(CloudToken).where(CloudToken.created_at < now - TOKEN_KEPT))
        times = [
            await session.scalar(select(func.min(CloudSchedule.next_at))),
            await session.scalar(select(func.min(CloudOccurrence.run_at))),
        ]
    return min((when for when in times if when), default=None)
