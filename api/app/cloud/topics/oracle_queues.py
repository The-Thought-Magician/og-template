"""Oracle Queue's admin calls: a queue's create, get, list, update, delete, purge and compartment.

A queue is a feed named by its OCID, and it has a dead letter feed of its own. Its settings hold
Oracle's names for its values (`retention`, `visibility`, `timeout`, `dlq`, ...), so the view is
written back in Oracle's own shape.
"""

from typing import Any

from sqlalchemy import delete, false, select
from starlette.responses import Response

from app.cloud.topics.oracle_groups import groups_of, target_of
from app.cloud.topics.oracle_shape import (
    CLOUD,
    DEDUP_WINDOW,
    DEFAULT_DEDUP_WINDOW,
    DEFAULT_DLQ_COUNT,
    DEFAULT_RETENTION,
    DEFAULT_TIMEOUT,
    DEFAULT_VISIBILITY,
    DLQ_COUNT,
    RETENTION,
    TIMEOUT,
    VISIBILITY,
    Req,
    after_of,
    dead_feed,
    dict_of,
    int_field,
    invalid,
    limit_of,
    new_id,
    not_found,
    number_of,
    page,
    precondition,
    prefix_clause,
    queue_feed,
    refuse_field,
    refuse_sorting,
    reply,
    stamp,
    tags_of,
    text_of,
    unsupported,
)
from app.cloud.topics.oracle_work import record
from app.models import CloudFeed, CloudFeedMessage

QUEUE_TYPES = ("STANDARD", "FIFO")
CONSUMER_GROUPS = "CONSUMER_GROUPS"
CUSTOMER_KEYS = "Customer encryption keys are not built in this server."
CHANNEL_LIMITS = "Channel consumption limits are not built in this server."


def queue_view(feed: CloudFeed, endpoint: str, *, summary: bool = False) -> dict[str, Any]:
    s = feed.settings
    caps: list[Any] = list(s["capabilities"])
    if not summary:
        caps = [{"type": name} for name in caps]
    view: dict[str, Any] = {
        "id": feed.name,
        "displayName": s["displayName"],
        "compartmentId": s["compartmentId"],
        "timeCreated": s["created"],
        "timeUpdated": s["updated"],
        "lifecycleState": "ACTIVE",
        "messagesEndpoint": endpoint,
        "retentionInSeconds": s["retention"],
        "visibilityInSeconds": s["visibility"],
        "timeoutInSeconds": s["timeout"],
        "deadLetterQueueDeliveryCount": s["dlq"],
        "queueType": s["queueType"],
        "capabilities": caps,
        "freeformTags": s["freeformTags"],
        "definedTags": s["definedTags"],
    }
    if "fifo" in s:
        view["fifoConfig"] = s["fifo"]
    return view


def fifo_of(raw: object) -> dict[str, Any]:
    """The FIFO settings, as Oracle keeps them. The dedup window default is our choice."""
    if not isinstance(raw, dict):
        raise invalid("fifoConfig must be an object.")
    dedup = raw.get("isContentBasedDedupEnabled", "FALSE")
    if dedup not in ("TRUE", "FALSE"):
        raise invalid("isContentBasedDedupEnabled must be TRUE or FALSE.")
    window = raw.get("deduplicationWindowSeconds", DEFAULT_DEDUP_WINDOW)
    if window is None:
        window = DEFAULT_DEDUP_WINDOW
    inflight = raw.get("maxInflightPerChannel", 1)
    if inflight != 1:
        raise invalid("maxInflightPerChannel must be 1.")
    return {
        "isContentBasedDedupEnabled": dedup,
        "deduplicationWindowSeconds": number_of(
            window, "deduplicationWindowSeconds", *DEDUP_WINDOW
        ),
        "maxInflightPerChannel": 1,
    }


def capabilities_of(raw: object, fifo: bool) -> list[str]:
    """Only CONSUMER_GROUPS is built, and FIFO queues have none."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise invalid("capabilities must be a list.")
    names: list[str] = []
    for item in raw:
        kind = item.get("type") if isinstance(item, dict) else None
        if kind == "LARGE_MESSAGES":
            raise unsupported("The LARGE_MESSAGES capability")
        if kind != CONSUMER_GROUPS:
            raise invalid("The capability type is not one of CONSUMER_GROUPS and LARGE_MESSAGES.")
        if fifo:
            raise invalid("FIFO queues do not support the CONSUMER_GROUPS capability.")
        names.append(CONSUMER_GROUPS)
    return names


def _reject_keys_and_limits(body: dict[str, Any]) -> None:
    refuse_field(body, "customEncryptionKeyId", CUSTOMER_KEYS)
    refuse_field(body, "channelConsumptionLimit", CHANNEL_LIMITS)


async def create_queue(req: Req) -> Response:
    body = req.body
    name = text_of(body, "displayName", required=True) or ""
    compartment = text_of(body, "compartmentId", required=True) or ""
    if not compartment.startswith("ocid1."):
        raise invalid("compartmentId must be an OCID.")
    _reject_keys_and_limits(body)
    if not req.caller.may_use_queue(name):
        raise not_found()
    queue_type = body.get("queueType") or "STANDARD"
    if queue_type not in QUEUE_TYPES:
        raise invalid("queueType must be STANDARD or FIFO.")
    fifo = queue_type == "FIFO"
    if fifo and body.get("fifoConfig") is None:
        raise invalid("A FIFO queue needs fifoConfig.")
    if not fifo and body.get("fifoConfig") is not None:
        raise invalid("fifoConfig is for FIFO queues only.")
    if not fifo:
        refuse_field(body, "messageDeduplicationId", "Deduplication is for FIFO queues only.")
    freeform, defined = tags_of(body)
    ocid = new_id("queue")
    dead_row = CloudFeed(
        cloud=CLOUD, scope=req.scope, name=f"{ocid}.dlq", settings={"kind": "dlq", "owner": ocid}
    )
    req.session.add(dead_row)
    await req.session.flush()
    settings: dict[str, Any] = {
        "kind": "queue",
        "displayName": name,
        "compartmentId": compartment,
        "queueType": queue_type,
        "retention": int_field(body, "retentionInSeconds", *RETENTION, default=DEFAULT_RETENTION),
        "visibility": int_field(
            body, "visibilityInSeconds", *VISIBILITY, default=DEFAULT_VISIBILITY
        ),
        "timeout": int_field(body, "timeoutInSeconds", *TIMEOUT, default=DEFAULT_TIMEOUT),
        "dlq": int_field(
            body, "deadLetterQueueDeliveryCount", *DLQ_COUNT, default=DEFAULT_DLQ_COUNT
        ),
        "dead": dead_row.id,
        "capabilities": capabilities_of(body.get("capabilities"), fifo),
        "freeformTags": freeform,
        "definedTags": defined,
        "created": stamp(req.now),
        "updated": stamp(req.now),
    }
    if fifo:
        settings["fifo"] = fifo_of(body["fifoConfig"])
    feed = CloudFeed(cloud=CLOUD, scope=req.scope, name=ocid, settings=settings)
    req.session.add(feed)
    await req.session.flush()
    work = await record(req, "CREATE_QUEUE", "queue", ocid, "CREATED", compartment)
    return reply(req, 200, queue_view(feed, req.endpoint), {"opc-work-request-id": work})


async def get_queue(req: Req) -> Response:
    feed = await queue_feed(req, req.args["queueId"])
    return reply(req, 200, queue_view(feed, req.endpoint))


def _list_filters(req: Req, query: Any) -> Any:
    """The SQL tests of a list call's own filters. Each one is a value the queue has."""
    q = req.query
    if "compartmentId" in q:
        query = query.where(CloudFeed.settings["compartmentId"].astext == q["compartmentId"])
    if "displayName" in q:
        query = query.where(CloudFeed.settings["displayName"].astext == q["displayName"])
    if "id" in q:
        query = query.where(CloudFeed.name == q["id"])
    if q.get("lifecycleState", "ACTIVE") != "ACTIVE":
        query = query.where(false())
    return query


async def list_queues(req: Req) -> Response:
    refuse_sorting(req)
    limit = limit_of(req)
    query = select(CloudFeed).where(
        CloudFeed.cloud == CLOUD,
        CloudFeed.scope == req.scope,
        CloudFeed.settings["kind"].astext == "queue",
        prefix_clause(CloudFeed.settings["displayName"].astext, req.caller.queue_prefix),
        CloudFeed.name > after_of(req),
    )
    found = await req.session.execute(
        _list_filters(req, query).order_by(CloudFeed.name).limit(limit + 1)
    )
    shown, headers = page(list(found.scalars()), lambda feed: feed.name, limit)
    items = [queue_view(feed, req.endpoint, summary=True) for feed in shown]
    return reply(req, 200, {"items": items}, headers)


async def update_queue(req: Req) -> Response:
    precondition(req)
    feed = await queue_feed(req, req.args["queueId"])
    body = req.body
    _reject_keys_and_limits(body)
    s = dict(feed.settings)
    name = text_of(body, "displayName")
    if name is not None:
        if not req.caller.may_use_queue(name):
            raise not_found()
        s["displayName"] = name
    if "queueType" in body and body["queueType"] != s["queueType"]:
        raise invalid("queueType cannot be changed after the queue is made.")
    if body.get("fifoConfig") is not None and fifo_of(body["fifoConfig"]) != s.get("fifo"):
        raise invalid("fifoConfig cannot be changed after the queue is made.")
    s["visibility"] = int_field(body, "visibilityInSeconds", *VISIBILITY, default=s["visibility"])
    s["timeout"] = int_field(body, "timeoutInSeconds", *TIMEOUT, default=s["timeout"])
    s["dlq"] = int_field(body, "deadLetterQueueDeliveryCount", *DLQ_COUNT, default=s["dlq"])
    if "capabilities" in body:
        capabilities = capabilities_of(body["capabilities"], s["queueType"] == "FIFO")
        if CONSUMER_GROUPS in s["capabilities"] and CONSUMER_GROUPS not in capabilities:
            if await groups_of(req.session, req.scope, feed.name):
                raise invalid("Delete the consumer groups before the capability is removed.")
        s["capabilities"] = capabilities
    if "freeformTags" in body:
        s["freeformTags"] = dict_of(body, "freeformTags")
    if "definedTags" in body:
        s["definedTags"] = dict_of(body, "definedTags")
    s["updated"] = stamp(req.now)
    feed.settings = s
    work = await record(req, "UPDATE_QUEUE", "queue", feed.name, "UPDATED", s["compartmentId"])
    return reply(req, 200, queue_view(feed, req.endpoint), {"opc-work-request-id": work})


async def delete_queue(req: Req) -> Response:
    precondition(req)
    feed = await queue_feed(req, req.args["queueId"])
    session = req.session
    for group in await groups_of(session, req.scope, feed.name):
        dead = await dead_feed(session, group)
        if dead is not None:
            await session.delete(dead)
        await session.delete(group)
    dead = await dead_feed(session, feed)
    if dead is not None:
        await session.delete(dead)
    await session.delete(feed)
    work = await record(
        req, "DELETE_QUEUE", "queue", feed.name, "DELETED", feed.settings["compartmentId"]
    )
    return reply(req, 204, headers={"opc-work-request-id": work})


async def purge_queue(req: Req) -> Response:
    precondition(req)
    queue = await queue_feed(req, req.args["queueId"])
    body = req.body
    kind = body.get("purgeType")
    if kind not in ("NORMAL", "DLQ", "BOTH"):
        raise invalid("purgeType must be NORMAL, DLQ or BOTH.")
    channels = body.get("channelIds")
    if channels is not None and (
        not isinstance(channels, list) or not all(isinstance(item, str) for item in channels)
    ):
        raise invalid("channelIds must be a list of strings.")
    target = await target_of(req, queue, body.get("consumerGroupId"))
    ids: list[int] = []
    if kind in ("NORMAL", "BOTH"):
        ids.append(target.id)
    if kind in ("DLQ", "BOTH"):
        dead = await dead_feed(req.session, target)
        if dead is not None:
            ids.append(dead.id)
    clause = [CloudFeedMessage.feed_id.in_(ids)]
    if channels:
        clause.append(CloudFeedMessage.channel.in_(channels))
    await req.session.execute(delete(CloudFeedMessage).where(*clause))
    compartment = queue.settings["compartmentId"]
    work = await record(req, "PURGE_QUEUE", "queue", queue.name, "PURGED", compartment)
    return reply(req, 204, headers={"opc-work-request-id": work})


async def change_queue_compartment(req: Req) -> Response:
    precondition(req)
    feed = await queue_feed(req, req.args["queueId"])
    compartment = text_of(req.body, "compartmentId", required=True) or ""
    if not compartment.startswith("ocid1."):
        raise invalid("compartmentId must be an OCID.")
    feed.settings = {**feed.settings, "compartmentId": compartment, "updated": stamp(req.now)}
    work = await record(req, "MOVE_QUEUE", "queue", feed.name, "MOVED", compartment)
    return reply(req, 204, headers={"opc-work-request-id": work})
