"""The worker of asynchronous calls: it runs each due call, then settles it with its result.

A call is claimed in one transaction, run with no transaction open, and settled in another. So a
slow
function holds no database transaction, and a crash in between leaves the call claimed until its
lease ends.
A success or a final failure goes to a destination; a failure with retries left waits for its next
try.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud import messages, queues
from app.cloud.call import Refused
from app.cloud.compute import amazon_functions_store as store
from app.cloud.compute.amazon_async_queue import (
    NO_QUALIFIER,
    async_settings,
    config_for,
    enqueue,
    retry_wait,
    rules_of,
)
from app.cloud.compute.amazon_functions_common import compute_settings, function_arn, iso
from app.cloud.compute.amazon_functions_invoke import target_for
from app.cloud.compute.amazon_functions_run import Runtime, maybe_runtime
from app.cloud.compute.tables_amazon_async import CloudAsyncEvent
from app.cloud.containers import ContainerError
from app.cloud.errors import CloudError
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
# A call refused as busy waits this long before it is tried again. It is not counted as a try.
BUSY_WAIT = timedelta(seconds=5)
# Calls settled by one tick at most, so a cycle of destinations cannot hold the worker forever.
MAX_PER_TICK = 100


@dataclass(frozen=True)
class Job:
    """A claimed call, copied out of its row so the row is not needed while the function runs."""

    event_id: str
    name: str
    qualifier: str
    version: str
    payload: bytes
    attempts: int
    first_at: datetime


@dataclass(frozen=True)
class Result:
    """What one run gave: a payload, the error the cloud reports (None on success), or busy."""

    payload: bytes = b""
    function_error: str | None = None
    busy: bool = False
    dead_letter: str | None = None


def _error_payload(text: str) -> bytes:
    return json.dumps({"errorMessage": text}).encode("utf-8")


def _as_json(raw: bytes) -> Any:
    """The payload as JSON when it is JSON, otherwise as text, as a destination record carries
    it."""
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", errors="replace")


def _text(value: str) -> dict[str, str]:
    return {"DataType": "String", "StringValue": value or "-"}


def _message(payload: bytes) -> str:
    found = _as_json(payload)
    text = found.get("errorMessage") if isinstance(found, dict) else found
    return str(text)[:256]


async def _run(sessions: Sessions, settings: Settings, runtime: Runtime, job: Job) -> Result:
    """The call itself, run with no transaction open. A refusal or a missing function is a failed
    try."""
    region = settings.cloud_region
    dead: str | None = None
    try:
        async with sessions.begin() as session:
            row = await store.find(session, job.name)
            if row is None:
                return Result(
                    _error_payload(f"Function not found: {job.name}"), "ResourceNotFoundException"
                )
            view = await store.view_of(session, compute_settings(), region, row, job.version)
            target = await target_for(session, job.name, view, region, row.reserved)
            dead = view.config.get("dead_letter")
            timeout = int(view.config["timeout_s"])
        outcome = await runtime.invoke(target, job.payload, timeout)
    except Refused as refused:
        if refused.code == "TooManyRequestsException":
            return Result(busy=True)
        return Result(_error_payload(refused.message), refused.code, dead_letter=dead)
    except ContainerError:
        return Result(
            _error_payload("The function box did not answer."), "ServiceException", dead_letter=dead
        )
    return Result(outcome.payload, outcome.function_error, dead_letter=dead)


def _record(settings: Settings, job: Job, result: Result, condition: str, now: datetime) -> bytes:
    """The record a destination gets: the call, its answer, and why it was sent (Lambda's own shape,
    not confirmed)."""
    response: dict[str, Any] = {"statusCode": 200, "executedVersion": job.version}
    if result.function_error:
        response["functionError"] = result.function_error
    record = {
        "version": "1.0",
        "timestamp": iso(now),
        "requestContext": {
            "requestId": job.event_id,
            "functionArn": function_arn(
                compute_settings(), settings.cloud_region, job.name, job.version
            ),
            "condition": condition,
            "approximateInvokeCount": job.attempts + 1,
        },
        "requestPayload": _as_json(job.payload),
        "responseContext": response,
        "responsePayload": _as_json(result.payload),
    }
    return json.dumps(record).encode("utf-8")


async def _send_to_queue(
    session: AsyncSession, name: str, body: str, attributes: dict[str, Any], now: datetime
) -> None:
    """Puts one message in our queue, in the caller's transaction. A queue that is gone loses the
    message, with a log line."""
    queue = await queues.by_name(session, name)
    if queue is None:
        log.warning("asynchronous call: queue %s does not exist, so its message is lost", name)
        return
    try:
        async with session.begin_nested():
            await messages.put(
                session,
                queue,
                messages.prepare({"MessageBody": body, "MessageAttributes": attributes}),
                "lambda",
                now,
            )
    except (CloudError, Refused) as failed:
        log.error(
            "asynchronous call: queue %s refused the message: %s",
            name,
            getattr(failed, "code", "error"),
        )


def _lambda_target(arn: str) -> tuple[str, str]:
    """The function name and the qualifier of a Lambda destination's ARN."""
    name, _, qualifier = arn.split(":function:", 1)[1].partition(":")
    return name, qualifier or NO_QUALIFIER


async def _destination(
    session: AsyncSession,
    settings: Settings,
    job: Job,
    arn: str | None,
    condition: str,
    result: Result,
    now: datetime,
) -> None:
    """Sends the record to a destination: a function is called with it, a queue gets it as a
    message."""
    if not arn:
        return
    body = _record(settings, job, result, condition, now)
    if arn.startswith("arn:aws:lambda:"):
        name, qualifier = _lambda_target(arn)
        await enqueue(session, name, qualifier, qualifier, body, now)
        return
    await _send_to_queue(session, arn.rpartition(":")[2], body.decode("utf-8"), {}, now)


async def _dead_letter(
    session: AsyncSession, settings: Settings, job: Job, result: Result, now: datetime
) -> None:
    """The dead letter queue of the function: the call's payload, and why it failed. Used when no
    OnFailure destination is set."""
    if not result.dead_letter:
        return
    attributes = {
        "RequestID": _text(job.event_id),
        "ErrorCode": _text(result.function_error or ""),
        "ErrorMessage": _text(_message(result.payload)),
    }
    text = job.payload.decode("utf-8", errors="replace")
    await _send_to_queue(session, result.dead_letter.rpartition(":")[2], text, attributes, now)


async def _settle(
    session: AsyncSession, settings: Settings, job: Job, result: Result, now: datetime
) -> None:
    """Ends the call, retries it, or sends it to a destination, in one transaction with its row."""
    row = await session.scalar(
        select(CloudAsyncEvent).where(CloudAsyncEvent.id == job.event_id).with_for_update()
    )
    if row is None:
        return
    if result.busy:
        row.run_at = now + BUSY_WAIT
        return
    rules = rules_of(await config_for(session, job.name, job.qualifier))
    if result.function_error is None:
        await _destination(session, settings, job, rules.on_success, "Success", result, now)
        await session.delete(row)
        return
    row.attempts += 1
    too_old = now - job.first_at > timedelta(seconds=rules.age_s)
    if not too_old and row.attempts <= rules.retries:
        row.run_at = now + retry_wait(row.attempts, async_settings().functions_async_retry_seconds)
        return
    condition = "EventAgeExceeded" if too_old else "RetriesExhausted"
    if rules.on_failure:
        await _destination(session, settings, job, rules.on_failure, condition, result, now)
    else:
        await _dead_letter(session, settings, job, result, now)
    await session.delete(row)


async def deliver_one(sessions: Sessions, settings: Settings, now: datetime) -> bool:
    """Runs and settles one due call. False when none is due, or when the runtime is not started."""
    runtime = maybe_runtime()
    if runtime is None:
        return False
    lease = timedelta(seconds=async_settings().functions_async_lease_seconds)
    async with sessions.begin() as session:
        row = await session.scalar(
            select(CloudAsyncEvent)
            .where(CloudAsyncEvent.run_at <= now)
            .order_by(CloudAsyncEvent.run_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is None:
            return False
        row.run_at = now + lease
        job = Job(
            row.id,
            row.function_name,
            row.qualifier,
            row.version,
            row.payload,
            row.attempts,
            row.first_at,
        )
    result = await _run(sessions, settings, runtime, job)
    async with sessions.begin() as session:
        await _settle(session, settings, job, result, now)
    return True


async def tick(sessions: Sessions, settings: Settings, now: datetime) -> int:
    """Runs what is due, up to MAX_PER_TICK calls. Returns how many were settled."""
    done = 0
    while done < MAX_PER_TICK and await deliver_one(sessions, settings, now):
        done += 1
    return done


async def run_forever(sessions: Sessions, settings: Settings, stop: asyncio.Event) -> None:
    """The loop the server starts: it runs what is due, then waits the poll time or until stop is
    set."""
    poll = async_settings().functions_async_poll_seconds
    while not stop.is_set():
        try:
            await tick(sessions, settings, datetime.now(UTC))
        except Exception:
            log.exception("asynchronous call worker failed; it tries again")
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll)
        except TimeoutError:
            pass
