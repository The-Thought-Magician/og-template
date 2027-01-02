"""Pub/Sub subscriptions: settings, pull, acknowledge, the ack deadline, push config, detach, seek,
and the dead-letter forward that a pull makes. A subscription is a feed row with its topic. Its
settings hold the cloud's own names: `ack`, `ordering`, `retention`, `retry`, `push`, `detached`,
`filter`, `dead` (topic and attempts), `retain_acked`, `expire` (None for no end), and `active`
(the last time it was used, which the expiry counts from).

Pull waits for messages only when the call can: see `pull` for the transaction it ends first.
"""

from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call
from app.cloud.topics import feeds, google_filter, push, waiting
from app.cloud.topics import google_snaps as snaps
from app.cloud.topics import google_values as v
from app.cloud.topics.google_pubsub import (
    WEEK,
    Item,
    ended,
    fan_out,
    feed_or_missing,
    full_sub,
    full_topic,
    message_json,
    topic_row,
)
from app.models import CloudFeed, CloudFeedMessage

ACK_DEFAULT = 10
DEAD_DEFAULT = 5
PULL_WAIT = 10.0
SUB_REFUSED = {
    "bigqueryConfig": "BigQuery subscriptions are not built.",
    "cloudStorageConfig": "Cloud Storage subscriptions are not built.",
    "bigtableConfig": "Bigtable subscriptions are not built.",
    "messageTransforms": "Message transforms are not built.",
}
MASK = {
    "ackDeadlineSeconds",
    "pushConfig",
    "messageRetentionDuration",
    "labels",
    "enableMessageOrdering",
    "enableExactlyOnceDelivery",
    "retryPolicy",
    "expirationPolicy",
    "retainAckedMessages",
    "deadLetterPolicy",
}
PUSH_ATTRIBUTE = "x-goog-version"
PUSH_VERSIONS = ("v1beta1", "v1", "v1beta2")
FILTER_FIXED = "filter cannot be changed: it is set when the subscription is created."
PUSH_DEAD = (
    "Dead letters for push subscriptions are not built: only a pulled subscription forwards "
    "its messages after their last try."
)


def sub_json(project: str, name: str, settings: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": full_sub(project, name),
        "topic": settings["topic"],
        "ackDeadlineSeconds": int(settings.get("ack", ACK_DEFAULT)),
        "messageRetentionDuration": v.duration_text(settings.get("retention", WEEK)),
        "retainAckedMessages": bool(settings.get("retain_acked")),
        "enableMessageOrdering": bool(settings.get("ordering")),
        "enableExactlyOnceDelivery": bool(settings.get("exactly_once")),
        "filter": settings.get("filter", ""),
        "detached": bool(settings.get("detached")),
        "state": "ACTIVE",
    }
    if "push" in settings:
        out["pushConfig"] = _push_json(settings["push"])
    if settings.get("dead"):
        out["deadLetterPolicy"] = {
            "deadLetterTopic": settings["dead"]["topic"],
            "maxDeliveryAttempts": settings["dead"]["max"],
        }
    if "retry" in settings:
        out["retryPolicy"] = {
            "minimumBackoff": v.duration_text(settings["retry"]["minimum"]),
            "maximumBackoff": v.duration_text(settings["retry"]["maximum"]),
        }
    ttl = settings["expire"] if "expire" in settings else v.MONTH.total_seconds()
    out["expirationPolicy"] = {"ttl": v.duration_text(ttl)} if ttl is not None else {}
    if settings.get("labels"):
        out["labels"] = settings["labels"]
    return out


def _push_json(push_cfg: dict[str, Any]) -> dict[str, Any]:
    cfg: dict[str, Any] = {"pushEndpoint": push_cfg["url"], "attributes": push_cfg["attributes"]}
    if push_cfg.get("nowrap"):
        cfg["noWrapper"] = {"writeMetadata": bool(push_cfg.get("metadata"))}
    else:
        cfg["pubsubWrapper"] = {}
    if push_cfg.get("oidc"):
        cfg["oidcToken"] = {
            "audience": push_cfg["oidc"].get("audience", ""),
            "serviceAccountEmail": push_cfg["oidc"]["email"],
        }
    return cfg


def _push_of(cfg: Any, local: bool) -> dict[str, Any] | None:
    """The push config of a Subscription, checked. An empty config makes a pull subscription."""
    if not cfg:
        return None
    if not isinstance(cfg, dict):
        raise v.bad("pushConfig must be an object.")
    if "noWrapper" in cfg and "pubsubWrapper" in cfg:
        raise v.bad("Set one of noWrapper and pubsubWrapper, not both.")
    url = v.text_of(cfg.get("pushEndpoint"), "pushEndpoint")
    try:
        push.split_url(url, local)
    except push.PushRefused as refused:
        raise v.bad(str(refused)) from None
    attributes = cfg.get("attributes") or {}
    if set(attributes) - {PUSH_ATTRIBUTE}:
        raise v.bad("The only push attribute is x-goog-version.")
    if attributes and attributes[PUSH_ATTRIBUTE] not in PUSH_VERSIONS:
        raise v.bad("x-goog-version must be v1beta1, v1 or v1beta2.")
    oidc = None
    if cfg.get("oidcToken"):
        token = cfg["oidcToken"]
        email = v.text_of(token.get("serviceAccountEmail"), "serviceAccountEmail")
        oidc = {"audience": v.text_of(token.get("audience", ""), "audience"), "email": email}
    nowrap = cfg.get("noWrapper") is not None
    metadata = False
    if nowrap:
        raw = cfg["noWrapper"]
        given = raw.get("writeMetadata", False) if isinstance(raw, dict) else False
        metadata = _flag(given, "writeMetadata")
    return {
        "url": url,
        "attributes": {k: str(v_) for k, v_ in attributes.items()},
        "oidc": oidc,
        "nowrap": nowrap,
        "metadata": metadata,
    }


def _dead_of(value: Any, project: str) -> dict[str, Any] | None:
    """The dead-letter policy, checked as far as its own fields go. None removes it."""
    if not value:
        return None
    if not isinstance(value, dict):
        raise v.bad("deadLetterPolicy must be an object.")
    topic = v.text_of(value.get("deadLetterTopic"), "deadLetterTopic")
    name = _topic_name(topic, project)
    attempts = v.whole(
        value.get("maxDeliveryAttempts"), "maxDeliveryAttempts", 5, 100, DEAD_DEFAULT
    )
    return {"topic": full_topic(project, name), "max": attempts}


def _topic_name(full: str, project: str) -> str:
    prefix = f"projects/{project}/topics/"
    if not full.startswith(prefix):
        raise v.bad(f"{full} is not a topic of this project.")
    return v.name_of(v.TOPIC_ID, full[len(prefix) :], "deadLetterTopic")


def _filter_of(value: Any) -> str:
    text = v.text_of(value if value is not None else "", "filter")
    try:
        google_filter.check(text)
    except google_filter.FilterError as err:
        raise v.bad(str(err)) from None
    return text


def settings_of(
    body: dict[str, Any], base: dict[str, Any], local: bool, project: str
) -> dict[str, Any]:
    """The settings a Subscription body gives, over `base`. A field not in the body keeps its
    value. Refused fields are refused with their sentence."""
    v.refuse_fields(body, SUB_REFUSED)
    out = dict(base)
    if "filter" in body:
        out["filter"] = _filter_of(body["filter"])
    if "ackDeadlineSeconds" in body:
        secs = v.whole(body["ackDeadlineSeconds"], "ackDeadlineSeconds", 0, 600, ACK_DEFAULT)
        out["ack"] = max(secs, 10)
    if "labels" in body:
        out["labels"] = v.labels_of(body["labels"])
    if "messageRetentionDuration" in body:
        seconds = v.seconds_of(
            body["messageRetentionDuration"],
            "messageRetentionDuration",
            timedelta(minutes=10),
            v.MONTH,
        )
        out["retention"] = WEEK if seconds is None else seconds
    if "enableMessageOrdering" in body:
        out["ordering"] = _flag(body["enableMessageOrdering"], "enableMessageOrdering")
    if "enableExactlyOnceDelivery" in body:
        out["exactly_once"] = _flag(body["enableExactlyOnceDelivery"], "enableExactlyOnceDelivery")
    if "retainAckedMessages" in body:
        out["retain_acked"] = _flag(body["retainAckedMessages"], "retainAckedMessages")
    if "deadLetterPolicy" in body:
        dead = _dead_of(body["deadLetterPolicy"], project)
        out.pop("dead", None)
        if dead is not None:
            out["dead"] = dead
    if "retryPolicy" in body:
        out["retry"] = _retry_of(body["retryPolicy"])
    if "expirationPolicy" in body:
        ttl = (body["expirationPolicy"] or {}).get("ttl")
        out["expire"] = v.seconds_of(ttl, "ttl", v.DAY, v.DAY * 3650)
    if "pushConfig" in body:
        cfg = _push_of(body["pushConfig"], local)
        out.pop("push", None)
        if cfg is not None:
            out["push"] = cfg
    if out.get("push") and out.get("dead"):
        raise v.later(PUSH_DEAD)
    # The feed keeps acked messages for this many seconds when the subscription retains them.
    out[feeds.RETAIN_KEY] = float(out.get("retention", WEEK)) if out.get("retain_acked") else 0
    return out


def _flag(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise v.bad(f"{what} must be true or false.")
    return value


def _retry_of(policy: Any) -> dict[str, float]:
    policy = policy or {}
    top = timedelta(seconds=600)
    low = v.seconds_of(policy.get("minimumBackoff"), "minimumBackoff", timedelta(0), top)
    high = v.seconds_of(policy.get("maximumBackoff"), "maximumBackoff", timedelta(0), top)
    return {"minimum": low or 10.0, "maximum": high or 600.0}


async def _check_dead(call: Call, project: str, body: dict[str, Any]) -> None:
    """A dead-letter topic must exist in the project, as Pub/Sub needs it to."""
    dead = _dead_of(body.get("deadLetterPolicy"), project) if body.get("deadLetterPolicy") else None
    if dead is None:
        return
    name = _topic_name(dead["topic"], project)
    if await topic_row(call, project, name) is None:
        raise v.missing(f"Topic not found: {dead['topic']}.")


def _touch(row: CloudFeed, now: Any) -> None:
    """Counts the use of a subscription, which its expiry is measured from."""
    row.settings = {**row.settings, "active": now.timestamp()}


async def create_subscription(call: Call, project: str, sub: str) -> dict[str, Any]:
    if await feeds.feed(call.session, "google", project, sub) is not None:
        raise v.exists(f"Subscription already exists: {full_sub(project, sub)}.")
    body = v.parse(call.request.body)
    topic_name = v.text_of(body.get("topic"), "topic")
    prefix = f"projects/{project}/topics/"
    if not topic_name.startswith(prefix):
        raise v.bad("topic must be a topic of this project.")
    name = v.name_of(v.TOPIC_ID, topic_name[len(prefix) :], "topic")
    topic = await topic_row(call, project, name)
    if topic is None:
        raise v.missing(f"Topic not found: {topic_name}.")
    await _check_dead(call, project, body)
    base = {"kind": "subscription", "topic": full_topic(project, topic.name)}
    settings = settings_of(body, base, call.settings.cloud_push_local, project)
    settings["active"] = call.now.timestamp()
    row = CloudFeed(
        cloud="google",
        scope=project,
        name=v.name_of(v.SUB_ID, sub, "The subscription"),
        topic_id=topic.id,
        settings=settings,
    )
    call.session.add(row)
    await call.session.flush()
    return sub_json(project, sub, row.settings)


async def get_subscription(call: Call, project: str, sub: str) -> dict[str, Any]:
    row = await feed_or_missing(call, project, sub)
    return sub_json(project, sub, row.settings)


async def list_subscriptions(call: Call, project: str) -> dict[str, Any]:
    size, token = v.page_of(v.query_of(call.request.query))
    found = await call.session.scalars(
        select(CloudFeed).where(CloudFeed.cloud == "google", CloudFeed.scope == project)
    )
    subs = [
        row
        for row in found
        if row.settings.get("kind") == "subscription" and not ended(row.settings, call.now)
    ]
    page, following = v.window(subs, token, size, lambda row: row.name)
    out: dict[str, Any] = {
        "subscriptions": [sub_json(project, row.name, row.settings) for row in page]
    }
    if following:
        out["nextPageToken"] = following
    return out


async def patch_subscription(call: Call, project: str, sub: str) -> dict[str, Any]:
    row = await feed_or_missing(call, project, sub)
    body = v.parse(call.request.body)
    fields = v.mask_of(body.get("updateMask"))
    sent = body.get("subscription")
    sent = sent if isinstance(sent, dict) else {}
    for name in fields:
        if name in SUB_REFUSED:
            raise v.later(SUB_REFUSED[name])
        if name == "filter":
            raise v.bad(FILTER_FIXED)
        if name not in MASK:
            raise v.bad(f"{name} cannot be changed.")
    changed = {name: sent.get(name) for name in fields}
    await _check_dead(call, project, changed)
    row.settings = settings_of(changed, row.settings, call.settings.cloud_push_local, project)
    _touch(row, call.now)
    await call.session.flush()
    return sub_json(project, sub, row.settings)


async def delete_subscription(call: Call, project: str, sub: str) -> dict[str, Any]:
    await call.session.delete(await feed_or_missing(call, project, sub))
    return {}


def _check_live(row: CloudFeed) -> None:
    if row.settings.get("detached"):
        raise v.precondition("The subscription is detached, so it takes no pull.")
    if "push" in row.settings:
        raise v.precondition("A push subscription takes no pull: its messages are sent to it.")


def _ack_ids(body: dict[str, Any], key: str) -> list[UUID]:
    raw = body.get(key)
    if not isinstance(raw, list) or not raw:
        raise v.bad(f"{key} needs at least one ack ID.")
    out: list[UUID] = []
    for each in raw:
        try:
            out.append(UUID(v.text_of(each, "An ack ID")))
        except ValueError:
            raise v.bad("An ack ID is not valid.") from None
    return out


async def _forward_dead(call: Call, project: str, row: CloudFeed) -> None:
    """Moves the messages that used up their tries to the dead-letter topic, with the attributes
    that say where they came from. Run in the pull's transaction, before the take."""
    dead = row.settings.get("dead")
    if not dead:
        return
    topic = await topic_row(call, project, dead["topic"].rsplit("/", 1)[-1])
    if topic is None:
        return
    found = await call.session.scalars(
        select(CloudFeedMessage)
        .where(
            CloudFeedMessage.feed_id == row.id,
            CloudFeedMessage.visible_at <= call.now,
            CloudFeedMessage.attempts >= dead["max"],
            CloudFeedMessage.acked_at.is_(None),
        )
        .with_for_update(skip_locked=True)
    )
    for held in list(found):
        attrs = {
            "CloudPubSubDeadLetterSourceDeliveryCount": str(held.attempts),
            "CloudPubSubDeadLetterSourceSubscription": row.name,
            "CloudPubSubDeadLetterSourceSubscriptionProject": project,
            "CloudPubSubDeadLetterSourceTopicPublishTime": v.stamp(held.sent_at),
        }
        item = Item(held.body, {**held.attributes, **attrs}, held.order_key)
        await fan_out(call, project, topic, item, held.message_id)
        await call.session.delete(held)
    await call.session.flush()


async def pull(call: Call, project: str, sub: str) -> dict[str, Any]:
    row = await feed_or_missing(call, project, sub)
    _check_live(row)
    body = v.parse(call.request.body)
    limit = body.get("maxMessages")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise v.bad("maxMessages must be from 1 to 1000.")
    await _forward_dead(call, project, row)
    _touch(row, call.now)
    ack = int(row.settings.get("ack", ACK_DEFAULT))
    counted = bool(row.settings.get("dead"))
    taking = feeds.Taking(
        lease=timedelta(seconds=ack), limit=limit, ordered=bool(row.settings.get("ordering"))
    )
    if call.sessions is not None and call.watch is not None and not body.get("returnImmediately"):
        # The transaction ends before the wait, so no database connection is held while it lasts.
        feed_id = row.id
        await call.session.commit()
        found = await waiting.poll(call.sessions, call.watch, feed_id, taking, PULL_WAIT)
    else:
        rows = await feeds.take(call.session, row.id, taking, call.now)
        found = [feeds.taken(each) for each in rows]
    return {
        "receivedMessages": [
            {
                "ackId": str(each.receipt),
                "message": message_json(each),
                # Without a dead-letter policy Pub/Sub reports 0 deliveries.
                "deliveryAttempt": each.attempts if counted else 0,
            }
            for each in found
        ]
    }


async def acknowledge(call: Call, project: str, sub: str) -> dict[str, Any]:
    row = await feed_or_missing(call, project, sub)
    for receipt in _ack_ids(v.parse(call.request.body), "ackIds"):
        # Acking an acked message is not an error, so a False from the base is not checked.
        await feeds.ack(call.session, row.id, receipt)
    return {}


async def modify_ack_deadline(call: Call, project: str, sub: str) -> dict[str, Any]:
    row = await feed_or_missing(call, project, sub)
    body = v.parse(call.request.body)
    # Zero is the proto3 default, so the JSON leaves it out.
    seconds = body.get("ackDeadlineSeconds", 0)
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 0 <= seconds <= 600:
        raise v.bad("ackDeadlineSeconds must be from 0 to 600.")
    for receipt in _ack_ids(body, "ackIds"):
        await feeds.change(
            call.session, row.id, receipt, wait=timedelta(seconds=seconds), now=call.now
        )
    return {}


async def modify_push_config(call: Call, project: str, sub: str) -> dict[str, Any]:
    row = await feed_or_missing(call, project, sub)
    body = v.parse(call.request.body)
    changed = {"pushConfig": body.get("pushConfig")}
    row.settings = settings_of(changed, row.settings, call.settings.cloud_push_local, project)
    _touch(row, call.now)
    await call.session.flush()
    return {}


async def detach(call: Call, project: str, sub: str) -> dict[str, Any]:
    row = await feed_or_missing(call, project, sub)
    row.settings = {**row.settings, "detached": True}
    await call.session.flush()
    return {}


async def seek(call: Call, project: str, sub: str) -> dict[str, Any]:
    """Seeks to a snapshot of the same topic, or to a time. One of the two, as Pub/Sub takes."""
    row = await feed_or_missing(call, project, sub)
    body = v.parse(call.request.body)
    given = [key for key in ("snapshot", "time") if body.get(key) not in (None, "")]
    if len(given) != 1:
        raise v.bad("A seek needs one of snapshot or time.")
    if given[0] == "snapshot":
        snap = await _snapshot_of(call, project, body["snapshot"])
        if snap.settings["topic"] != row.settings["topic"]:
            raise v.bad("The snapshot and the subscription must be on the same topic.")
        await snaps.restore(call, row, snap)
    else:
        # `given` holds only a time that is set, so instant gives a time here.
        when = v.instant(body["time"], "time")
        assert when is not None
        if not row.settings.get("retain_acked") and when < call.now:
            raise v.precondition("A seek to a past time needs retainAckedMessages.")
        await feeds.seek(call.session, row.id, when, call.now)
    _touch(row, call.now)
    await call.session.flush()
    return {}


async def _snapshot_of(call: Call, project: str, full: Any) -> CloudFeed:
    text = v.text_of(full, "snapshot")
    prefix = f"projects/{project}/snapshots/"
    if not text.startswith(prefix):
        raise v.bad(f"{text} is not a snapshot of this project.")
    name = v.name_of(v.SUB_ID, text[len(prefix) :], "The snapshot name")
    snap = await snaps.live(call, project, name)
    if snap is None:
        raise v.missing(f"Snapshot not found: {text}.")
    return snap


async def expire_due(session: AsyncSession, now: Any) -> None:
    """Removes the subscriptions idle past their expiry, and the snapshots that have ended. The
    background loop calls this; the reads already treat an ended one as not found."""
    found = await session.scalars(select(CloudFeed).where(CloudFeed.cloud == "google"))
    for row in found:
        if row.settings.get("kind") == "subscription" and ended(row.settings, now):
            await session.delete(row)
    await snaps.expire_snapshots(session, now)
