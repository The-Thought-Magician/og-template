"""The background reader of the event source mappings: it takes a batch from a queue and calls the
function with it.

Each mapping is read in a transaction with a row lock that other readers skip, and the lock is
released before the
function is called. The messages of a batch are deleted only after the call answers, and not when it
fails, so they
come back after their visibility timeout.
A batch whose answer reports failed items keeps those items, as ReportBatchItemFailures asks.
The server starts this loop only when FUNCTIONS_ENABLED, CLOUD_RUN_CONTAINERS and
FUNCTIONS_EVENT_SOURCES_ENABLED are true.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud import messages, queues
from app.cloud.auth import Caller
from app.cloud.compute import amazon_event_filter as event_filter
from app.cloud.compute import amazon_functions_store as store
from app.cloud.compute.amazon_functions_common import compute_settings
from app.cloud.compute.amazon_functions_invoke import target_for
from app.cloud.compute.amazon_functions_run import Outcome, Target, get_runtime
from app.cloud.compute.tables_amazon_lambda import CloudEventSourceMapping
from app.cloud.context import Context
from app.config import Settings as AppSettings

log = logging.getLogger("app.cloud")
# The server itself reads the queues of every mapping, so its caller may use every queue name.
SERVER_CALLER = Caller(key_id="event-source-mappings", queue_prefix="", group_prefix=None)
SQS_MAX_BATCH = 10
SQS_MAX_WAIT = 20


def _record(message: dict[str, Any], source_arn: str, region: str) -> dict[str, Any]:
    """One message in SQS's event shape, as Lambda gives it to a function."""
    return {
        "messageId": message["MessageId"],
        "receiptHandle": message["ReceiptHandle"],
        "body": message["Body"],
        "attributes": message.get("Attributes", {}),
        "messageAttributes": message.get("MessageAttributes", {}),
        "md5OfBody": message.get("MD5OfBody", ""),
        "eventSource": "aws:sqs",
        "eventSourceARN": source_arn,
        "awsRegion": region,
    }


def _split_by_filters(
    row: CloudEventSourceMapping, batch: list[dict[str, Any]], region: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The messages the mapping's filters keep, and the ones they drop. With no filters nothing is
    dropped."""
    compiled = event_filter.compile_all(list(row.config.get("filters") or []))
    if not compiled:
        return batch, []
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for message in batch:
        if event_filter.keep(compiled, _record(message, row.source_arn, region)):
            kept.append(message)
        else:
            dropped.append(message)
    return kept, dropped


def failed_items(payload: bytes) -> set[str] | None:
    """The message IDs the call reports as failed. None when the answer is not the shape Lambda
    expects, which fails the batch."""
    try:
        value = json.loads(payload or b"{}")
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    items = value.get("batchItemFailures", [])
    if not isinstance(items, list):
        return None
    ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("itemIdentifier"), str):
            return None
        ids.add(item["itemIdentifier"])
    return ids


async def _read_batch(
    context: Context, row: CloudEventSourceMapping, url: str
) -> list[dict[str, Any]]:
    """One long poll of the queue, with as many messages as the batch size asks for, up to SQS's own
    limit."""
    wanted = min(int(row.config["batch_size"]), SQS_MAX_BATCH)
    wait = min(int(row.config["window"]), SQS_MAX_WAIT)
    receive = await messages.read_receive(
        context,
        {
            "QueueUrl": url,
            "MaxNumberOfMessages": wanted,
            "WaitTimeSeconds": wait,
            "AttributeNames": ["All"],
            "MessageAttributeNames": ["All"],
        },
    )
    return await messages.take(context, receive)


@dataclass(frozen=True)
class Call:
    """What one call needs, read in the first transaction and used with no transaction open."""

    target: Target
    timeout_s: int
    payload: bytes
    response_types: list[str]


async def _prepare(
    session: AsyncSession, row: CloudEventSourceMapping, batch: list[dict[str, Any]], region: str
) -> Call | None:
    """The target and the payload of the call. None when the function is gone, and the batch then
    stays on the queue."""
    fn = await store.find(session, row.function_name)
    if fn is None:
        return None
    view = await store.view_of(session, compute_settings(), region, fn, row.qualifier or None)
    target = await target_for(session, row.function_name, view, region, fn.reserved)
    payload = json.dumps({"Records": [_record(m, row.source_arn, region) for m in batch]}).encode()
    return Call(
        target, int(view.config["timeout_s"]), payload, list(row.config.get("response_types", []))
    )


def _settle_result(call: Call, outcome: Outcome) -> tuple[set[str], str | None]:
    """The message IDs to keep, and the reason the batch is kept whole, if it is."""
    if outcome.function_error:
        return set(), "Function error"
    if "ReportBatchItemFailures" not in call.response_types:
        return set(), None
    found = failed_items(outcome.payload)
    if found is None:
        return set(), "Invalid answer: the batch is kept"
    return found, None


async def _settle(
    context: Context,
    row: CloudEventSourceMapping,
    url: str,
    batch: list[dict[str, Any]],
    failed: set[str],
) -> int:
    """Deletes the messages the call did not report as failed. Their result is kept on the
    mapping."""
    done = [m for m in batch if m["MessageId"] not in failed]
    for message in done:
        await messages.delete_message(
            context, {"QueueUrl": url, "ReceiptHandle": message["ReceiptHandle"]}
        )
    row.last_result = (
        f"{len(done)} processed" if not failed else f"{len(done)} processed, {len(failed)} kept"
    )
    return len(done)


def _context(session: AsyncSession, app_settings: AppSettings) -> Context:
    return Context(
        session=session,
        settings=app_settings,
        caller=SERVER_CALLER,
        base_url="",
        now=datetime.now(UTC),
    )


async def _locked(
    session: AsyncSession, uid: str, *, enabled_only: bool
) -> CloudEventSourceMapping | None:
    query = select(CloudEventSourceMapping).where(CloudEventSourceMapping.uuid == uid)
    if enabled_only:
        query = query.where(CloudEventSourceMapping.enabled.is_(True))
    return await session.scalar(query.with_for_update(skip_locked=True))


async def poll_mapping(
    sessions: async_sessionmaker[AsyncSession], app_settings: AppSettings, uid: str
) -> int:
    """One batch of one mapping. Three steps: read the batch, call the function with no transaction
    open, then settle.

    The queue keeps the batch hidden for its visibility timeout, so a step that fails leaves the
    messages to come back.
    Returns the number of messages deleted.
    """
    region = app_settings.cloud_region
    async with sessions.begin() as session:
        row = await _locked(session, uid, enabled_only=True)
        if row is None:
            return 0
        context = _context(session, app_settings)
        queue_url = queues.url(context, row.queue_name)
        batch = await _read_batch(context, row, queue_url)
        batch, dropped = _split_by_filters(row, batch, region)
        # Lambda removes the messages its filters drop from the queue, without a call.
        for message in dropped:
            await messages.delete_message(
                context, {"QueueUrl": queue_url, "ReceiptHandle": message["ReceiptHandle"]}
            )
        if not batch:
            row.last_result = "Filtered out" if dropped else "No records processed"
            return len(dropped)
        call = await _prepare(session, row, batch, region)
        if call is None:
            row.last_result = "Function not found"
            return 0
    outcome = await get_runtime().invoke(call.target, call.payload, call.timeout_s)
    failed, reason = _settle_result(call, outcome)
    async with sessions.begin() as session:
        row = await _locked(session, uid, enabled_only=False)
        if row is None:
            # The mapping was removed during the call: the messages come back after their timeout.
            return 0
        if reason is not None:
            row.last_result = reason
            return 0
        context = _context(session, app_settings)
        settled = await _settle(context, row, queues.url(context, row.queue_name), batch, failed)
        return settled + len(dropped)


async def poll_once(sessions: async_sessionmaker[AsyncSession], app_settings: AppSettings) -> int:
    """One pass over the enabled mappings. A mapping that fails is logged by its type, and the pass
    goes on."""
    async with sessions.begin() as session:
        ids = (
            await session.scalars(
                select(CloudEventSourceMapping.uuid)
                .where(CloudEventSourceMapping.enabled.is_(True))
                .order_by(CloudEventSourceMapping.id)
            )
        ).all()
    total = 0
    for uid in ids:
        try:
            total += await poll_mapping(sessions, app_settings, uid)
        except Exception as error:
            # Only the type: an error text can quote a message body.
            log.error("event source mapping failed: %s", type(error).__name__)
    return total


async def run_forever(
    sessions: async_sessionmaker[AsyncSession],
    app_settings: AppSettings,
    interval_s: float,
    stop: asyncio.Event,
) -> None:
    """The loop the server starts. It stops when `stop` is set, and never raises out of a pass."""
    while not stop.is_set():
        try:
            await poll_once(sessions, app_settings)
        except Exception as error:
            log.error("event source pass failed: %s", type(error).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_s)
        except TimeoutError:
            continue
