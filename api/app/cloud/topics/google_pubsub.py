"""Pub/Sub topics, publish, and the helpers that subscriptions and snapshots share.

A publish puts each message in every subscription of its topic that its filter lets through: a
pulled subscription takes it from its feed, and a push subscription queues one push. A schema
topic checks each message first, and a refused message refuses the whole publish.

A subscription that has been idle past its expiry is not found: the background loop removes it.
"""

import json
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from app.cloud.call import Call, Refused
from app.cloud.topics import feeds, google_filter, google_push
from app.cloud.topics import google_schema as schema
from app.cloud.topics import google_snaps as snaps
from app.cloud.topics import google_values as v
from app.models import CloudFeed, CloudTopic

DELETED = "_deleted-topic_"
WEEK = 7 * 24 * 3600.0
MONTH = v.MONTH.total_seconds()
TOPIC_REFUSED = {
    "kmsKeyName": "Customer keys are not built: Google keeps the keys of this server's topics.",
    "messageStoragePolicy": "Regional storage is not built: messages stay where this server is.",
    "ingestionDataSourceSettings": "Ingestion from other services is not built.",
    "messageTransforms": "Message transforms are not built.",
}
TOPIC_MASK = {"labels", "messageRetentionDuration", "schemaSettings"}
# A header an attribute may not take over, and the names an attribute may use as a header.
RESERVED_HEADERS = {"host", "content-length", "content-type", "authorization", "transfer-encoding"}
HEADER_NAME = re.compile(r"[A-Za-z0-9-]{1,256}")


@dataclass(frozen=True)
class Item:
    """One message of a publish request, checked before any feed is written."""

    data: bytes
    attributes: dict[str, str]
    key: str | None


def full_topic(project: str, topic: str) -> str:
    return f"projects/{project}/topics/{topic}"


def full_sub(project: str, sub: str) -> str:
    return f"projects/{project}/subscriptions/{sub}"


def ended(settings: dict[str, Any], now: Any) -> bool:
    """Whether a subscription has been idle past its expiry. No `expire` key is 31 days, and an
    `expire` of None (an expiration policy with no ttl) never ends."""
    ttl = settings.get("expire", MONTH)
    if ttl is None:
        return False
    return now.timestamp() - float(settings["active"]) > float(ttl)


async def topic_row(call: Call, project: str, topic: str) -> CloudTopic | None:
    found = await call.session.execute(
        select(CloudTopic).where(
            CloudTopic.cloud == "google", CloudTopic.scope == project, CloudTopic.name == topic
        )
    )
    return found.scalar_one_or_none()


async def _topic_or_missing(call: Call, project: str, topic: str) -> CloudTopic:
    row = await topic_row(call, project, topic)
    if row is None:
        raise v.missing(f"Topic not found: {full_topic(project, topic)}.")
    return row


def topic_json(project: str, row: CloudTopic) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": full_topic(project, row.name),
        "messageRetentionDuration": v.duration_text(row.settings.get("retention", WEEK)),
    }
    if row.settings.get("labels"):
        out["labels"] = row.settings["labels"]
    if row.settings.get("schema"):
        out["schemaSettings"] = schema.schema_settings_json(project, row.settings["schema"])
    return out


async def _topic_settings(
    call: Call, project: str, body: dict[str, Any], base: dict[str, Any]
) -> dict[str, Any]:
    out = dict(base)
    if "labels" in body:
        out["labels"] = v.labels_of(body["labels"])
    if "messageRetentionDuration" in body:
        seconds = v.seconds_of(
            body["messageRetentionDuration"],
            "messageRetentionDuration",
            timedelta(minutes=10),
            v.MONTH,
        )
        out["retention"] = seconds if seconds is not None else WEEK
    if "schemaSettings" in body:
        found = await schema.topic_schema(call, project, body["schemaSettings"])
        out.pop("schema", None)
        if found is not None:
            out["schema"] = found
    return out


async def create_topic(call: Call, project: str, topic: str) -> dict[str, Any]:
    if await topic_row(call, project, topic) is not None:
        raise v.exists(f"Topic already exists: {full_topic(project, topic)}.")
    body = v.parse(call.request.body)
    v.refuse_fields(body, TOPIC_REFUSED)
    settings = await _topic_settings(call, project, body, {})
    row = CloudTopic(cloud="google", scope=project, name=topic, settings=settings)
    call.session.add(row)
    await call.session.flush()
    return topic_json(project, row)


async def get_topic(call: Call, project: str, topic: str) -> dict[str, Any]:
    return topic_json(project, await _topic_or_missing(call, project, topic))


async def list_topics(call: Call, project: str) -> dict[str, Any]:
    size, token = v.page_of(v.query_of(call.request.query))
    found = await call.session.execute(
        select(CloudTopic).where(CloudTopic.cloud == "google", CloudTopic.scope == project)
    )
    # Schema rows share the table, and are listed by the schema calls only.
    rows = [row for row in found.scalars() if not row.name.startswith(schema.PREFIX)]
    page, following = v.window(rows, token, size, lambda row: row.name)
    out: dict[str, Any] = {"topics": [topic_json(project, row) for row in page]}
    if following:
        out["nextPageToken"] = following
    return out


async def patch_topic(call: Call, project: str, topic: str) -> dict[str, Any]:
    row = await _topic_or_missing(call, project, topic)
    body = v.parse(call.request.body)
    fields = v.mask_of(body.get("updateMask"))
    for name in fields:
        if name in TOPIC_REFUSED:
            raise v.later(TOPIC_REFUSED[name])
        if name not in TOPIC_MASK:
            raise v.bad(f"{name} cannot be changed.")
    sent = body.get("topic")
    sent = sent if isinstance(sent, dict) else {}
    changed = {k: sent.get(k) for k in fields}
    row.settings = await _topic_settings(call, project, changed, row.settings)
    await call.session.flush()
    return topic_json(project, row)


async def delete_topic(call: Call, project: str, topic: str) -> dict[str, Any]:
    row = await _topic_or_missing(call, project, topic)
    # The subscriptions stay, and name the deleted topic, as Pub/Sub keeps them.
    subs = await call.session.scalars(select(CloudFeed).where(CloudFeed.topic_id == row.id))
    for sub in subs:
        sub.topic_id = None
        sub.settings = {**sub.settings, "topic": DELETED}
    await call.session.flush()
    await call.session.delete(row)
    return {}


async def topic_subscriptions(call: Call, project: str, topic: str) -> dict[str, Any]:
    row = await _topic_or_missing(call, project, topic)
    size, token = v.page_of(v.query_of(call.request.query))
    subs = await call.session.scalars(select(CloudFeed).where(CloudFeed.topic_id == row.id))
    page, following = v.window(list(subs), token, size, lambda sub: sub.name)
    out: dict[str, Any] = {"subscriptions": [full_sub(project, sub.name) for sub in page]}
    if following:
        out["nextPageToken"] = following
    return out


async def topic_snapshots(call: Call, project: str, topic: str) -> dict[str, Any]:
    """The live snapshots made of a subscription of this topic."""
    row = await _topic_or_missing(call, project, topic)
    size, token = v.page_of(v.query_of(call.request.query))
    found = await call.session.scalars(
        select(CloudFeed).where(CloudFeed.cloud == "google", CloudFeed.scope == project)
    )
    mine = [
        snap
        for snap in found
        if snap.name.startswith(snaps.SNAPSHOT)
        and snap.settings.get("topic") == full_topic(project, row.name)
        and snaps.is_live(snap, call.now)
    ]
    page, following = v.window(mine, snaps.SNAPSHOT + token, size, lambda snap: snap.name)
    names = [f"projects/{project}/snapshots/{snap.name[len(snaps.SNAPSHOT) :]}" for snap in page]
    out: dict[str, Any] = {"snapshots": names}
    if following:
        out["nextPageToken"] = following[len(snaps.SNAPSHOT) :]
    return out


def _item(raw: Any) -> Item:
    if not isinstance(raw, dict):
        raise v.bad("Each message must be an object.")
    if "messageId" in raw or "publishTime" in raw:
        raise v.bad("The server sets messageId and publishTime; do not send them.")
    data = v.decode(raw["data"]) if "data" in raw else b""
    attributes = v.attributes_of(raw.get("attributes"))
    if not data and not attributes:
        raise v.bad("A message needs data or attributes.")
    key = raw.get("orderingKey")
    if key is not None:
        key = v.text_of(key, "orderingKey", v.ORDER_KEY_MAX) or None
    return Item(data, attributes, key)


def items_of(body: dict[str, Any]) -> list[Item]:
    """The checked messages of a publish request: 1 to 1000, one ordering key, 10 MB of data."""
    raw = body.get("messages")
    if not isinstance(raw, list) or not 1 <= len(raw) <= v.PUBLISH_MAX:
        raise v.bad("A publish needs from 1 to 1000 messages.")
    items = [_item(each) for each in raw]
    if len({item.key for item in items}) > 1:
        raise v.bad("All messages of one publish request must have the same ordering key.")
    if sum(len(item.data) for item in items) > v.DATA_MAX:
        raise v.bad("The data of one publish request is larger than 10 MB.")
    return items


async def publish(call: Call, project: str, topic: str) -> dict[str, Any]:
    row = await _topic_or_missing(call, project, topic)
    items = items_of(v.parse(call.request.body))
    if row.settings.get("schema"):
        # Every message is checked before any feed is written, so a bad one refuses all of them.
        for item in items:
            await schema.check_for_topic(call, project, row.settings["schema"], item.data)
    subs = list(await call.session.scalars(select(CloudFeed).where(CloudFeed.topic_id == row.id)))
    ids: list[str] = []
    # Imported here, so loading the topics does not load the compute part.
    from app.cloud.compute import google_gen1_runs

    for item in items:
        message_id = uuid4()
        await fan_out(call, project, row, item, message_id, subs)
        # A 1st gen function that listens here gets the message as an event. Refused as a whole when
        # off.
        await google_gen1_runs.fan_out_event(
            call, project, full_topic(project, topic), item.data, item.attributes, str(message_id)
        )
        ids.append(str(message_id))
    return {"messageIds": ids}


async def fan_out(
    call: Call,
    project: str,
    topic: CloudTopic,
    item: Item,
    message_id: UUID,
    subs: list[CloudFeed] | None = None,
) -> None:
    """Puts one message in each live subscription of the topic that its filter lets through."""
    if subs is None:
        subs = list(
            await call.session.scalars(select(CloudFeed).where(CloudFeed.topic_id == topic.id))
        )
    for sub in subs:
        if sub.settings.get("detached") or ended(sub.settings, call.now):
            continue
        if not google_filter.matches(sub.settings.get("filter", ""), item.attributes):
            continue
        await _deliver(call, project, sub, message_id, item)


async def _deliver(call: Call, project: str, sub: CloudFeed, message_id: UUID, item: Item) -> None:
    retention = float(sub.settings.get("retention", WEEK))
    if "push" in sub.settings:
        await _push(call, project, sub, message_id, item, retention)
        return
    row = await feeds.put(
        call.session,
        sub.id,
        item.data,
        now=call.now,
        retention=timedelta(seconds=retention),
        attributes=item.attributes,
        order_key=item.key,
    )
    row.message_id = message_id


async def _push(
    call: Call, project: str, sub: CloudFeed, message_id: UUID, item: Item, retention: float
) -> None:
    push = sub.settings["push"]
    if push.get("nowrap"):
        # No wrapper: the data is the body, and the metadata goes to headers if asked for.
        body = item.data
        headers: dict[str, str] = {"Content-Type": "application/octet-stream"}
        if push.get("metadata"):
            headers.update(_metadata_headers(message_id, item, call.now))
    else:
        envelope = {
            "message": _wire(message_id, item, call.now),
            "subscription": full_sub(project, sub.name),
        }
        body = json.dumps(envelope, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json"}
    request: dict[str, Any] = {"url": push["url"], "method": "POST", "headers": headers}
    if push.get("oidc"):
        # The sender makes the token when it sends the push, not now.
        request["oidc"] = push["oidc"]
    await google_push.queue_push(
        call.session,
        call.settings,
        feed=sub,
        request=request,
        body=body,
        retry=google_push.pubsub_retry(sub.settings, retention),
        answers=google_push.PUBSUB_ANSWERS,
        now=call.now,
    )


def _metadata_headers(message_id: UUID, item: Item, now: Any) -> dict[str, str]:
    """The headers of a write-metadata push. Names the docs leave open are marked in the docs."""
    out = {"x-goog-pubsub-message-id": str(message_id), "x-goog-pubsub-publish-time": v.stamp(now)}
    if item.key:
        out["x-goog-pubsub-ordering-key"] = item.key
    for key, value in item.attributes.items():
        if HEADER_NAME.fullmatch(key) and key.lower() not in RESERVED_HEADERS:
            if value.isascii() and "\r" not in value and "\n" not in value:
                out[key] = value
    return out


def _wire(message_id: UUID, item: Item, now: Any) -> dict[str, Any]:
    """A message as Pub/Sub sends it: base64 data, the attributes, and both spellings of the ids
    and the time that its push examples show."""
    when = v.stamp(now)
    out: dict[str, Any] = {
        "messageId": str(message_id),
        "message_id": str(message_id),
        "publishTime": when,
        "publish_time": when,
        "attributes": item.attributes,
    }
    if item.data:
        out["data"] = v.encode(item.data)
    if item.key:
        out["orderingKey"] = item.key
    return out


def message_json(taken: feeds.Taken) -> dict[str, Any]:
    """A pulled message, as the pull answer has it."""
    out: dict[str, Any] = {
        "messageId": str(taken.message_id),
        "publishTime": v.stamp(taken.sent_at),
        "attributes": taken.attributes,
    }
    if taken.body:
        out["data"] = v.encode(taken.body)
    if taken.order_key:
        out["orderingKey"] = taken.order_key
    return out


async def feed_or_missing(call: Call, project: str, name: str) -> CloudFeed:
    row = await feeds.feed(call.session, "google", project, name)
    if row is None or name.startswith(snaps.SNAPSHOT) or ended(row.settings, call.now):
        raise Refused("NOT_FOUND", f"Subscription not found: {full_sub(project, name)}.", 404)
    return row


def _last(full: str, kind: str, project: str) -> str:
    """The name in a full resource name such as projects/p/subscriptions/s, checked to be that."""
    prefix = f"projects/{project}/{kind}/"
    if not full.startswith(prefix):
        raise v.bad(f"{full} is not a {kind} of this project.")
    return v.name_of(v.SUB_ID, full[len(prefix) :], "The name")


def snapshot_json(project: str, snap: str, row: CloudFeed) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": f"projects/{project}/snapshots/{snap}",
        "topic": row.settings["topic"],
        "expireTime": row.settings["expire"],
    }
    if row.settings.get("labels"):
        out["labels"] = row.settings["labels"]
    return out


async def create_snapshot(call: Call, project: str, snap: str) -> dict[str, Any]:
    found = await feeds.feed(call.session, "google", project, snaps.SNAPSHOT + snap)
    if found is not None:
        if snaps.is_live(found, call.now):
            raise v.exists(f"Snapshot already exists: projects/{project}/snapshots/{snap}.")
        # An ended snapshot does not hold its name: the new one takes it.
        await call.session.delete(found)
        await call.session.flush()
    body = v.parse(call.request.body)
    sub_name = v.text_of(body.get("subscription"), "subscription")
    sub = await feed_or_missing(call, project, _last(sub_name, "subscriptions", project))
    row = await snaps.capture(call, project, sub, snap, v.labels_of(body.get("labels")))
    return snapshot_json(project, snap, row)


async def _snapshot_or_missing(call: Call, project: str, snap: str) -> CloudFeed:
    row = await snaps.live(call, project, snap)
    if row is None:
        raise v.missing(f"Snapshot not found: projects/{project}/snapshots/{snap}.")
    return row


async def get_snapshot(call: Call, project: str, snap: str) -> dict[str, Any]:
    return snapshot_json(project, snap, await _snapshot_or_missing(call, project, snap))


async def list_snapshots(call: Call, project: str) -> dict[str, Any]:
    size, token = v.page_of(v.query_of(call.request.query))
    found = await call.session.scalars(
        select(CloudFeed).where(CloudFeed.cloud == "google", CloudFeed.scope == project)
    )
    live = [
        row for row in found if row.name.startswith(snaps.SNAPSHOT) and snaps.is_live(row, call.now)
    ]
    # Snapshot rows are named with the prefix, so the token is compared with it.
    page, following = v.window(live, snaps.SNAPSHOT + token, size, lambda row: row.name)
    out: dict[str, Any] = {
        "snapshots": [snapshot_json(project, row.name[len(snaps.SNAPSHOT) :], row) for row in page]
    }
    if following:
        out["nextPageToken"] = following[len(snaps.SNAPSHOT) :]
    return out


async def patch_snapshot(call: Call, project: str, snap: str) -> dict[str, Any]:
    row = await _snapshot_or_missing(call, project, snap)
    body = v.parse(call.request.body)
    fields = v.mask_of(body.get("updateMask"))
    if fields - {"labels"}:
        raise v.bad("Only labels of a snapshot can change.")
    sent = body.get("snapshot")
    sent = sent if isinstance(sent, dict) else {}
    row.settings = {**row.settings, "labels": v.labels_of(sent.get("labels"))}
    await call.session.flush()
    return snapshot_json(project, snap, row)


async def delete_snapshot(call: Call, project: str, snap: str) -> dict[str, Any]:
    await call.session.delete(await _snapshot_or_missing(call, project, snap))
    return {}
