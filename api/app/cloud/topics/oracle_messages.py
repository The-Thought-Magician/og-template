"""Oracle Queue's message calls: put, get (a long poll when it waits), update and delete of one or
many receipts, stats and the channels of a queue.

A put goes into the queue's feed, and into each enabled consumer group's feed. On a FIFO queue a
put is one channel, and a get gives each channel one batch at a time (the feed's `one_batch`).
Dedup records are kept in the queue's own settings, and pruned to their window at each put.
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.topics import feeds, waiting
from app.cloud.topics.oracle_groups import groups_of, target_of
from app.cloud.topics.oracle_shape import (
    MAX_BATCH,
    MAX_MESSAGE,
    MAX_PUT,
    TIMEOUT,
    VISIBILITY,
    Req,
    after_of,
    bounded,
    dead_feed,
    int_field,
    invalid,
    limit_of,
    page,
    queue_feed,
    receipt_of,
    receipt_token,
    reply,
    stale_receipt,
    stamp,
    text_of,
)
from app.models import CloudFeed, CloudFeedMessage


@dataclass(frozen=True)
class Item:
    """One message of a put, as it is checked."""

    content: bytes
    dedup: str | None
    channel: str | None
    properties: dict[str, str]


def _items(raw: object) -> list[Item]:
    if not isinstance(raw, list) or not raw:
        raise invalid("messages must be a list with at least one message.")
    if len(raw) > MAX_BATCH:
        raise invalid(f"A put has at most {MAX_BATCH} messages.")
    items: list[Item] = []
    total = 0
    for entry in raw:
        if not isinstance(entry, dict):
            raise invalid("Each message must be an object.")
        data = (text_of(entry, "content", required=True) or "").encode()
        if len(data) > MAX_MESSAGE:
            raise invalid("A message is larger than 256 KB.")
        total += len(data)
        meta = entry.get("metadata")
        if meta is not None and not isinstance(meta, dict):
            raise invalid("metadata must be an object.")
        channel = None
        properties: dict[str, str] = {}
        if meta is not None:
            channel = text_of(meta, "channelId", required=True)
            raw_props = meta.get("customProperties", {})
            if not isinstance(raw_props, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in raw_props.items()
            ):
                raise invalid("customProperties must map text to text.")
            properties = raw_props
        items.append(Item(data, text_of(entry, "messageDeduplicationId"), channel, properties))
    if total > MAX_PUT:
        raise invalid("A put request is larger than 512 KB.")
    return items


def _attributes(item: Item) -> dict[str, Any]:
    return {"customProperties": item.properties} if item.properties else {}


def _dedup_key(queue: CloudFeed, item: Item) -> str | None:
    if item.dedup is not None:
        return item.dedup
    if queue.settings["fifo"]["isContentBasedDedupEnabled"] == "TRUE":
        return hashlib.sha256(item.content).hexdigest()
    return None


async def put_messages(req: Req) -> Response:
    queue = await queue_feed(req, req.args["queueId"])
    s = queue.settings
    fifo = s["queueType"] == "FIFO"
    items = _items(req.body.get("messages"))
    if not fifo and any(item.dedup is not None for item in items):
        raise invalid("Deduplication is for FIFO queues only.")
    if fifo and (None in {item.channel for item in items} or len({i.channel for i in items}) != 1):
        raise invalid("On a FIFO queue every message needs a channelId, all the same in one put.")
    session = req.session
    retention = timedelta(seconds=int(s["retention"]))
    groups = []
    if not fifo:
        everyone = await groups_of(session, req.scope, queue.name)
        groups = [g for g in everyone if g.settings["enabled"]]
    seen: dict[str, Any] = {}
    window = timedelta(0)  # Only a FIFO put records a dedup window.
    if fifo:
        # Locked, so two puts of one FIFO queue see each other's dedup records.
        queue = await session.get(CloudFeed, queue.id, with_for_update=True) or queue
        seen = dict(queue.settings.get("dedup", {}))
        window = timedelta(seconds=int(queue.settings["fifo"]["deduplicationWindowSeconds"]))
        seen = {k: v for k, v in seen.items() if v["until"] > stamp(req.now)}
    out: list[dict[str, Any]] = []
    for item in items:
        dedup = _dedup_key(queue, item) if fifo else None
        if fifo and dedup is not None:
            key = f"{item.channel}\n{dedup}"
            if key in seen:
                old = seen[key]["id"]
                out.append({"id": old, "sequenceNumber": old, "isDeduplicated": True})
                continue
        row = await feeds.put(
            session,
            queue.id,
            item.content,
            now=req.now,
            retention=retention,
            attributes=_attributes(item),
            channel=item.channel,
            dedup_id=dedup,
        )
        for group in groups:
            await feeds.put(
                session,
                group.id,
                item.content,
                now=req.now,
                retention=retention,
                attributes=_attributes(item),
                channel=item.channel,
            )
        entry: dict[str, Any] = {"id": row.id, "expireAfter": stamp(row.expires_at)}
        if fifo:
            entry |= {"sequenceNumber": row.id, "isDeduplicated": False}
            if dedup is not None:
                seen[f"{item.channel}\n{dedup}"] = {"id": row.id, "until": stamp(req.now + window)}
        out.append(entry)
    if fifo:
        queue.settings = {**queue.settings, "dedup": seen}
    return reply(req, 200, {"messages": out})


def _view(
    message: feeds.Taken, *, fifo: bool, retention: timedelta, visible: datetime
) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": message.id,
        "content": message.body.decode(),
        "receipt": receipt_token(message.receipt),
        "deliveryCount": message.attempts,
        "visibleAfter": stamp(visible),
        "expireAfter": stamp(message.sent_at + retention),
        "createdAt": stamp(message.sent_at),
    }
    if fifo:
        view["sequenceNumber"] = message.id
    meta: dict[str, Any] = {}
    if message.channel is not None:
        meta["channelId"] = message.channel
    if message.attributes.get("customProperties"):
        meta["customProperties"] = message.attributes["customProperties"]
    if meta:
        view["metadata"] = meta
    return view


async def _busy(session: AsyncSession, feed_id: int, channel: str, now: datetime) -> bool:
    """Whether the channel has a batch in flight. Such a channel answers at once."""
    found = await session.execute(
        select(CloudFeedMessage.id)
        .where(
            CloudFeedMessage.feed_id == feed_id,
            CloudFeedMessage.channel == channel,
            CloudFeedMessage.receipt.is_not(None),
            CloudFeedMessage.visible_at > now,
        )
        .limit(1)
    )
    return found.first() is not None


async def get_messages(req: Req) -> Response:
    queue = await queue_feed(req, req.args["queueId"])
    s = queue.settings
    fifo = s["queueType"] == "FIFO"
    target = await target_of(req, queue, req.query.get("consumerGroupId"))
    query = req.query
    visibility = bounded(query, "visibilityInSeconds", *VISIBILITY, int(s["visibility"]))
    timeout = bounded(query, "timeoutInSeconds", *TIMEOUT, int(s["timeout"]))
    limit = bounded(query, "limit", 1, MAX_BATCH, 1)
    channel = query.get("channelFilter") or None
    session = req.session
    if fifo and channel is not None and await _busy(session, target.id, channel, req.now):
        raise Refused("ChannelBusy", "The channel has messages in flight; wait for them.", 409)
    dead = await dead_feed(session, target)
    dlq = int(target.settings["dlq"])
    taking = feeds.Taking(
        lease=timedelta(seconds=visibility),
        limit=limit,
        channel=channel,
        one_batch=fifo,
        max_attempts=dlq + 1 if dlq > 0 and dead is not None else None,
        dead_feed_id=dead.id if dlq > 0 and dead is not None else None,
    )
    call = req.call
    if timeout > 0 and call.sessions is not None and call.watch is not None:
        # The wait holds no connection: the transaction ends here, as the queue's receive does.
        await session.commit()
        found = await waiting.poll(call.sessions, call.watch, target.id, taking, float(timeout))
    else:
        rows = await feeds.take(session, target.id, taking, req.now)
        found = [feeds.taken(row) for row in rows]
    visible = datetime.now(UTC) + timedelta(seconds=visibility)
    retention = timedelta(seconds=int(s["retention"]))
    body = [_view(message, fifo=fifo, retention=retention, visible=visible) for message in found]
    return reply(req, 200, {"messages": body})


async def update_message(req: Req) -> Response:
    queue = await queue_feed(req, req.args["queueId"])
    target = await target_of(req, queue, req.query.get("consumerGroupId"))
    receipt = receipt_of(req.args["receipt"])
    seconds = int_field(req.body, "visibilityInSeconds", *VISIBILITY, default=None)
    row = await feeds.change(
        req.session, target.id, receipt, wait=timedelta(seconds=seconds), now=req.now
    )
    if row is None:
        raise stale_receipt()
    return reply(req, 200, {"id": row.id, "visibleAfter": stamp(row.visible_at)})


async def delete_message(req: Req) -> Response:
    queue = await queue_feed(req, req.args["queueId"])
    target = await target_of(req, queue, req.query.get("consumerGroupId"))
    if not await feeds.ack(req.session, target.id, receipt_of(req.args["receipt"])):
        raise stale_receipt()
    return reply(req, 204)


def _entries(req: Req) -> list[dict[str, Any]]:
    raw = req.body.get("entries")
    if not isinstance(raw, list) or len(raw) > MAX_BATCH:
        raise invalid(f"entries must be a list of at most {MAX_BATCH} receipts.")
    if not all(isinstance(entry, dict) for entry in raw):
        raise invalid("Each entry must be an object.")
    return raw


async def update_messages(req: Req) -> Response:
    queue = await queue_feed(req, req.args["queueId"])
    target = await target_of(req, queue, req.query.get("consumerGroupId"))
    results: list[dict[str, Any]] = []
    failed = 0
    for entry in _entries(req):
        try:
            receipt = receipt_of(str(entry.get("receipt", "")))
            seconds = int_field(entry, "visibilityInSeconds", *VISIBILITY, default=None)
            row = await feeds.change(
                req.session, target.id, receipt, wait=timedelta(seconds=seconds), now=req.now
            )
        except Refused as refused:
            failed += 1
            results.append({"errorCode": refused.code, "errorMessage": refused.message})
            continue
        if row is None:
            failed += 1
            stale = stale_receipt()
            results.append({"errorCode": stale.code, "errorMessage": stale.message})
            continue
        results.append({"id": row.id, "visibleAfter": stamp(row.visible_at)})
    return reply(req, 200, {"serverFailures": 0, "clientFailures": failed, "entries": results})


async def delete_messages(req: Req) -> Response:
    queue = await queue_feed(req, req.args["queueId"])
    target = await target_of(req, queue, req.query.get("consumerGroupId"))
    results: list[dict[str, Any]] = []
    failed = 0
    for entry in _entries(req):
        try:
            receipt = receipt_of(str(entry.get("receipt", "")))
        except Refused as refused:
            failed += 1
            results.append({"errorCode": refused.code, "errorMessage": refused.message})
            continue
        if await feeds.ack(req.session, target.id, receipt):
            results.append({})
        else:
            failed += 1
            stale = stale_receipt()
            results.append({"errorCode": stale.code, "errorMessage": stale.message})
    return reply(req, 200, {"serverFailures": 0, "clientFailures": failed, "entries": results})


async def _stats(
    session: AsyncSession, feed_id: int, now: datetime, channel: str | None
) -> dict[str, int]:
    clause = [CloudFeedMessage.feed_id == feed_id, CloudFeedMessage.expires_at > now]
    if channel is not None:
        clause.append(CloudFeedMessage.channel == channel)
    found = await session.execute(
        select(
            func.count().filter(CloudFeedMessage.visible_at <= now),
            func.count().filter(
                CloudFeedMessage.visible_at > now, CloudFeedMessage.receipt.is_not(None)
            ),
            func.coalesce(func.sum(func.octet_length(CloudFeedMessage.body)), 0),
        ).where(*clause)
    )
    visible, flying, size = found.one()
    return {"visibleMessages": visible, "inFlightMessages": flying, "sizeInBytes": int(size)}


async def get_stats(req: Req) -> Response:
    queue = await queue_feed(req, req.args["queueId"])
    group_id = req.query.get("consumerGroupId")
    target = await target_of(req, queue, group_id)
    channel = req.query.get("channelId")
    body: dict[str, Any] = {"queue": await _stats(req.session, target.id, req.now, channel)}
    dead = await dead_feed(req.session, target)
    body["dlq"] = (
        await _stats(req.session, dead.id, req.now, channel)
        if dead is not None
        else {"visibleMessages": 0, "inFlightMessages": 0, "sizeInBytes": 0}
    )
    if channel is not None:
        body["channelId"] = channel
    if group_id is not None:
        body["consumerGroupId"] = group_id
    return reply(req, 200, body)


async def list_channels(req: Req) -> Response:
    queue = await queue_feed(req, req.args["queueId"])
    target = await target_of(req, queue, req.query.get("consumerGroupId"))
    limit = limit_of(req)
    clause = [
        CloudFeedMessage.feed_id == target.id,
        CloudFeedMessage.channel.is_not(None),
        CloudFeedMessage.expires_at > req.now,
        CloudFeedMessage.channel > after_of(req),
    ]
    if "channelFilter" in req.query:
        clause.append(CloudFeedMessage.channel == req.query["channelFilter"])
    found = await req.session.execute(
        select(CloudFeedMessage.channel)
        .where(*clause)
        .distinct()
        .order_by(CloudFeedMessage.channel)
        .limit(limit + 1)
    )
    shown, headers = page([str(c) for c in found.scalars()], lambda name: name, limit)
    return reply(req, 200, {"items": shown}, headers)
