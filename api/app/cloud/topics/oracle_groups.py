"""Oracle Queue's consumer groups. A Standard queue with the CONSUMER_GROUPS capability has up to
ten groups. Each group is a feed of its own, with a dead letter feed, and each new message is copied
into every enabled group when it is put.

A group filter is refused: its grammar is not known, so it cannot be applied. Sending an empty
filter means every message, which is what the group does here.
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.topics.oracle_shape import (
    CLOUD,
    DEFAULT_DLQ_COUNT,
    DLQ_COUNT,
    MAX_GROUPS,
    Req,
    after_of,
    conflict,
    dead_feed,
    dict_of,
    feed_named,
    flag_of,
    int_field,
    invalid,
    limit_of,
    new_id,
    not_found,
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
)
from app.cloud.topics.oracle_work import record
from app.models import CloudFeed

FILTERS = "Consumer group filters are not built: their grammar is not known."
CONSUMER_GROUPS = "CONSUMER_GROUPS"


async def groups_of(session: AsyncSession, scope: str, queue_name: str) -> list[CloudFeed]:
    found = await session.execute(
        select(CloudFeed)
        .where(
            CloudFeed.cloud == CLOUD,
            CloudFeed.scope == scope,
            CloudFeed.settings["kind"].astext == "group",
            CloudFeed.settings["queue"].astext == queue_name,
        )
        .order_by(CloudFeed.name)
    )
    return list(found.scalars())


async def group_feed(req: Req, group_id: str) -> CloudFeed:
    feed = await feed_named(req, group_id, "group")
    if not req.caller.may_use_group(str(feed.settings["displayName"])):
        raise not_found()
    return feed


async def target_of(req: Req, queue: CloudFeed, group_id: str | None) -> CloudFeed:
    """The feed a call works on: the queue, or one of its consumer groups when one is named."""
    if group_id is None:
        return queue
    if queue.settings["queueType"] == "FIFO":
        raise invalid("FIFO queues do not support consumer groups.")
    group = await group_feed(req, group_id)
    if group.settings["queue"] != queue.name:
        raise not_found()
    return group


def group_view(feed: CloudFeed) -> dict[str, Any]:
    s = feed.settings
    return {
        "id": feed.name,
        "displayName": s["displayName"],
        "queueId": s["queue"],
        "filter": "",
        "isEnabled": s["enabled"],
        "deadLetterQueueDeliveryCount": s["dlq"],
        "lifecycleState": "ACTIVE",
        "timeCreated": s["created"],
        "timeUpdated": s["updated"],
        "freeformTags": s["freeformTags"],
        "definedTags": s["definedTags"],
    }


def _check_name(req: Req, name: str, siblings: list[CloudFeed], own: str | None) -> None:
    if not req.caller.may_use_group(name):
        raise not_found()
    for sibling in siblings:
        same = str(sibling.settings["displayName"]).lower() == name.lower()
        if same and sibling.name != own:
            raise conflict("A consumer group with this name already exists in the queue.")


async def create_consumer_group(req: Req) -> Response:
    body = req.body
    name = text_of(body, "displayName", required=True) or ""
    queue_id = text_of(body, "queueId", required=True) or ""
    refuse_field(body, "filter", FILTERS)
    enabled = flag_of(body, "isEnabled", True)
    dlq = int_field(body, "deadLetterQueueDeliveryCount", *DLQ_COUNT, default=DEFAULT_DLQ_COUNT)
    queue = await queue_feed(req, queue_id)
    if queue.settings["queueType"] == "FIFO":
        raise invalid("FIFO queues do not support consumer groups.")
    if CONSUMER_GROUPS not in queue.settings["capabilities"]:
        raise invalid("The queue has no CONSUMER_GROUPS capability.")
    siblings = await groups_of(req.session, req.scope, queue.name)
    _check_name(req, name, siblings, None)
    if len(siblings) >= MAX_GROUPS:
        raise Refused("LimitExceeded", "The queue has its limit of ten consumer groups.", 400)
    ocid = new_id("consumergroup")
    dead = CloudFeed(
        cloud=CLOUD, scope=req.scope, name=f"{ocid}.dlq", settings={"kind": "dlq", "owner": ocid}
    )
    req.session.add(dead)
    await req.session.flush()
    freeform, defined = tags_of(body)
    group = CloudFeed(
        cloud=CLOUD,
        scope=req.scope,
        name=ocid,
        settings={
            "kind": "group",
            "queue": queue.name,
            "displayName": name,
            "enabled": enabled,
            "dlq": dlq,
            "dead": dead.id,
            "freeformTags": freeform,
            "definedTags": defined,
            "created": stamp(req.now),
            "updated": stamp(req.now),
        },
    )
    req.session.add(group)
    await req.session.flush()
    compartment = queue.settings["compartmentId"]
    work = await record(req, "CREATE_CONSUMER_GROUP", "consumerGroup", ocid, "CREATED", compartment)
    return reply(req, 200, group_view(group), {"opc-work-request-id": work})


async def get_consumer_group(req: Req) -> Response:
    return reply(req, 200, group_view(await group_feed(req, req.args["consumerGroupId"])))


async def list_consumer_groups(req: Req) -> Response:
    refuse_sorting(req)
    limit = limit_of(req)
    q = req.query
    query = select(CloudFeed).where(
        CloudFeed.cloud == CLOUD,
        CloudFeed.scope == req.scope,
        CloudFeed.settings["kind"].astext == "group",
        prefix_clause(CloudFeed.settings["displayName"].astext, req.caller.group_prefix),
        CloudFeed.name > after_of(req),
    )
    if "queueId" in q:
        query = query.where(CloudFeed.settings["queue"].astext == q["queueId"])
    if "displayName" in q:
        query = query.where(CloudFeed.settings["displayName"].astext == q["displayName"])
    if "id" in q:
        query = query.where(CloudFeed.name == q["id"])
    found = await req.session.execute(query.order_by(CloudFeed.name).limit(limit + 1))
    shown, headers = page(list(found.scalars()), lambda feed: feed.name, limit)
    return reply(req, 200, {"items": [group_view(feed) for feed in shown]}, headers)


async def update_consumer_group(req: Req) -> Response:
    precondition(req)
    group = await group_feed(req, req.args["consumerGroupId"])
    body = req.body
    refuse_field(body, "filter", FILTERS)
    s = dict(group.settings)
    name = text_of(body, "displayName")
    if name is not None:
        siblings = await groups_of(req.session, req.scope, str(s["queue"]))
        _check_name(req, name, siblings, group.name)
        s["displayName"] = name
    s["enabled"] = flag_of(body, "isEnabled", bool(s["enabled"]))
    s["dlq"] = int_field(body, "deadLetterQueueDeliveryCount", *DLQ_COUNT, default=int(s["dlq"]))
    if "freeformTags" in body:
        s["freeformTags"] = dict_of(body, "freeformTags")
    if "definedTags" in body:
        s["definedTags"] = dict_of(body, "definedTags")
    s["updated"] = stamp(req.now)
    group.settings = s
    queue = await feed_named(req, str(s["queue"]), "queue")
    work = await record(
        req,
        "UPDATE_CONSUMER_GROUP",
        "consumerGroup",
        group.name,
        "UPDATED",
        queue.settings["compartmentId"],
    )
    return reply(req, 200, group_view(group), {"opc-work-request-id": work})


async def delete_consumer_group(req: Req) -> Response:
    precondition(req)
    group = await group_feed(req, req.args["consumerGroupId"])
    dead = await dead_feed(req.session, group)
    if dead is not None:
        await req.session.delete(dead)
    await req.session.delete(group)
    queue = await feed_named(req, str(group.settings["queue"]), "queue")
    work = await record(
        req,
        "DELETE_CONSUMER_GROUP",
        "consumerGroup",
        group.name,
        "DELETED",
        queue.settings["compartmentId"],
    )
    return reply(req, 204, headers={"opc-work-request-id": work})
