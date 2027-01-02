"""The administration client's calls: queues, topics, subscriptions, rules and their lists.

The client signs each call with a SAS token made from a key. The key's name prefix limits the
names it may see, as it does for the other calls, and a call with no good token gets 401. Each call
runs in its own transaction. The bodies and answers are Atom XML (see admin_xml.py).

Settings that a queue or subscription keeps, and the names the client uses for them, are in FIELDS:
lock_seconds (LockDuration), max_delivery_count, requires_duplicate_detection,
duplicate_window_seconds, default_ttl_seconds, dead_letter_on_expiry, requires_session,
auto_delete_idle_seconds, forward_to, forward_dead_lettered_to, max_size_mb and batched.
The status is the feed's state, or the topic's settings "status": active, disabled, sendDisabled or
receiveDisabled, for the client's Active, Disabled, SendDisabled and ReceiveDisabled.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, unquote

from sqlalchemy import and_, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.auth import box, server_secret
from app.cloud.bus import admin_xml as xml
from app.cloud.bus.broker import DEAD_LETTER_SUFFIX, SCOPE
from app.cloud.bus.cbs import KEY_CLOUD, SAS_PREFIX, TokenRefused, _unix_time, _verify_sas
from app.cloud.bus.forwarding import FORWARD_DEAD, FORWARD_TO
from app.cloud.bus.nodes import CLOUD, DEFERRED_AT
from app.cloud.bus.rules import (
    RULES,
    RuleError,
    all_rules,
    checked,
    default_rules,
    drop_rule,
    rule_of_feed,
    set_rule,
)
from app.cloud.topics import feeds
from app.config import Settings
from app.models import CloudFeed, CloudFeedMessage, CloudKey, CloudTopic

__all__ = ["Admin", "AdminError", "Call", "Reply"]

SUB_SEGMENT = "/Subscriptions/"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,258}")
SUB_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,48}")
STATUS = {
    "Active": "active",
    "Disabled": "disabled",
    "SendDisabled": "sendDisabled",
    "ReceiveDisabled": "receiveDisabled",
}
STATUS_NAME = {value: key for key, value in STATUS.items()}
# The client's element, the settings key it is kept under, its kind, and its default.
FIELDS: tuple[tuple[str, str, str, Any], ...] = (
    ("LockDuration", "lock_seconds", "duration", 60),
    ("MaxDeliveryCount", "max_delivery_count", "int", 10),
    ("RequiresDuplicateDetection", "requires_duplicate_detection", "bool", False),
    ("DuplicateDetectionHistoryTimeWindow", "duplicate_window_seconds", "duration", 600),
    ("DefaultMessageTimeToLive", "default_ttl_seconds", "duration", None),
    ("DeadLetteringOnMessageExpiration", "dead_letter_on_expiry", "bool", False),
    ("RequiresSession", "requires_session", "bool", False),
    ("AutoDeleteOnIdle", "auto_delete_idle_seconds", "duration", None),
    ("ForwardTo", FORWARD_TO, "text", ""),
    ("ForwardDeadLetteredMessagesTo", FORWARD_DEAD, "text", ""),
    ("MaxSizeInMegabytes", "max_size_mb", "int", 1024),
    ("EnableBatchedOperations", "batched", "bool", True),
)
ENTRY_TYPE = "application/atom+xml;type=entry;charset=utf-8"
FEED_TYPE = "application/atom+xml;type=feed;charset=utf-8"
XML_TYPE = "application/xml"
MAX_TOP = 100
SCHEDULED_ONLY = CloudFeedMessage.settings.contains({"scheduled": True})


@dataclass(frozen=True)
class Call:
    """One HTTP call. headers are in lower case, and target is the path with its query."""

    method: str
    target: str
    headers: dict[str, str]
    body: bytes = b""


@dataclass(frozen=True)
class Reply:
    status: int
    body: str = ""
    headers: dict[str, str] = field(default_factory=dict)


class AdminError(Exception):
    """A call that fails. The status and the detail go back to the client."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class Admin:
    """Answers the administration calls. One instance serves every request."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        self._sessions = sessions
        self._settings = settings

    async def answer(self, call: Call) -> Reply:
        try:
            async with self._sessions.begin() as session:
                return await self._dispatch(session, call)
        except AdminError as error:
            return _fail(error.status, error.detail)
        except (xml.XmlError, RuleError) as error:
            return _fail(400, str(error))

    async def _dispatch(self, session: AsyncSession, call: Call) -> Reply:
        path, _, query = call.target.partition("?")
        parts = [unquote(part) for part in path.strip("/").split("/")]
        now = datetime.now(UTC)
        prefix = await _prefix(session, self._settings, call.headers.get("authorization", ""), now)
        if parts == ["$namespaceinfo"]:
            content = xml.description_xml("NamespaceInfo", {"Status": "Active"})
            return _entry(xml.entry_xml("$namespaceinfo", "/$namespaceinfo", content, _stamp(now)))
        if len(parts) == 2 and parts[0] == "$Resources":
            return await _listing(session, parts[1], prefix, query, now)
        if not feeds.allowed(prefix, parts[0]):
            raise AdminError(401, "The key may not see this name.")
        if len(parts) == 1:
            return await _entity(session, call, parts[0], prefix, now)
        if parts[1].lower() != "subscriptions" or len(parts) > 5:
            raise AdminError(404, "Not found.")
        if len(parts) == 2:
            return await _subscriptions(session, parts[0], query, now)
        if len(parts) == 3:
            return await _subscription(session, call, parts[0], parts[2], prefix, now)
        if len(parts) >= 4 and parts[3].lower() == "rules":
            if len(parts) == 4:
                return await _rules(session, call, parts[0], parts[2], now)
            return await _rule(session, call, parts[0], parts[2], parts[4], now)
        raise AdminError(404, "Not found.")


async def _prefix(
    session: AsyncSession, settings: Settings, header: str, now: datetime
) -> str | None:
    """The name prefix of the key that signed the call. A missing or bad token is refused."""
    if not header.startswith(SAS_PREFIX):
        raise AdminError(401, "The call needs a SAS token.")
    fields = {
        name: values[0]
        for name, values in parse_qs(header[len(SAS_PREFIX) :], keep_blank_values=True).items()
    }
    if "sr" not in fields or "se" not in fields:
        raise AdminError(401, "The SAS token is not whole.")
    try:
        expires = _unix_time(fields["se"])
    except TokenRefused as error:
        raise AdminError(401, error.text) from error
    if expires <= now:
        raise AdminError(401, "The token has expired.")
    key = await session.get(CloudKey, fields.get("skn", ""))
    if key is None or key.cloud != KEY_CLOUD or key.secret is None:
        raise AdminError(401, "The key is not known.")
    try:
        _verify_sas(box(server_secret(settings)).decrypt(key.secret), fields)
    except TokenRefused as error:
        raise AdminError(401, error.text) from error
    return key.queue_prefix


async def _entity(
    session: AsyncSession, call: Call, name: str, prefix: str | None, now: datetime
) -> Reply:
    topic = await _topic(session, name)
    feed = None if topic is not None else await _queue(session, name)
    if call.method == "GET":
        if topic is not None:
            return _with_etag(200, _topic_entry(topic, now), topic)
        if feed is not None:
            return _with_etag(200, await _queue_entry(session, feed, now), feed)
        raise AdminError(404, f"{name} is not found.")
    if call.method == "PUT":
        return await _put_entity(session, call, name, prefix, topic, feed, now)
    if call.method == "DELETE":
        return await _delete_entity(session, name, topic, feed)
    raise AdminError(405, "The method is not allowed.")


async def _put_entity(
    session: AsyncSession,
    call: Call,
    name: str,
    prefix: str | None,
    topic: CloudTopic | None,
    feed: CloudFeed | None,
    now: datetime,
) -> Reply:
    root = xml.parse(call.body)
    element = xml.find_description(root, ("QueueDescription", "TopicDescription"))
    if element is None:
        raise AdminError(400, "The body has no queue or topic description.")
    if not NAME.fullmatch(name):
        raise AdminError(400, f"{name} is not a valid name.")
    is_topic = xml.local_name(element) == "TopicDescription"
    fresh = _settings_in(element)
    status = _status_in(element)
    await _check_forwarding(session, prefix, fresh, topic_ok=is_topic)
    if topic is None and feed is None:
        return await _create(session, name, is_topic, fresh, status, now)
    if (topic is not None) != is_topic:
        raise AdminError(400, "The kind of the entity does not match.")
    if topic is not None:
        _require_if_match(call.headers, _etag_of(topic))
        topic.settings = {**fresh, "status": status}
        return _with_etag(200, _topic_entry(topic, now), topic)
    assert feed is not None
    _require_if_match(call.headers, _etag_of(feed))
    feed.settings = dict(fresh)
    feed.state = status
    return _with_etag(200, await _queue_entry(session, feed, now), feed)


async def _create(
    session: AsyncSession,
    name: str,
    is_topic: bool,
    fresh: dict[str, Any],
    status: str,
    now: datetime,
) -> Reply:
    if is_topic:
        topic = CloudTopic(
            cloud=CLOUD, scope=SCOPE, name=name, settings={**fresh, "status": status}
        )
        session.add(topic)
        await session.flush()
        return _with_etag(201, _topic_entry(topic, now), topic)
    feed = CloudFeed(cloud=CLOUD, scope=SCOPE, name=name, settings=fresh, state=status)
    session.add(feed)
    session.add(CloudFeed(cloud=CLOUD, scope=SCOPE, name=name + DEAD_LETTER_SUFFIX, settings={}))
    await session.flush()
    return _with_etag(201, await _queue_entry(session, feed, now), feed)


async def _delete_entity(
    session: AsyncSession, name: str, topic: CloudTopic | None, feed: CloudFeed | None
) -> Reply:
    if topic is not None:
        # The subscriptions and their dead letter queues are named under the topic.
        await session.execute(
            delete(CloudFeed).where(
                CloudFeed.cloud == CLOUD,
                CloudFeed.scope == SCOPE,
                CloudFeed.name.startswith(name + "/", autoescape=True),
            )
        )
        await session.delete(topic)
        return Reply(200)
    if feed is None:
        raise AdminError(404, f"{name} is not found.")
    dead = await _feed(session, name + DEAD_LETTER_SUFFIX)
    if dead is not None:
        await session.delete(dead)
    await session.delete(feed)
    return Reply(200)


async def _subscriptions(
    session: AsyncSession, topic_name: str, query: str, now: datetime
) -> Reply:
    topic = await _topic(session, topic_name)
    if topic is None:
        raise AdminError(404, f"{topic_name} is not found.")
    skip, top = _paging(query)
    found = await session.execute(
        select(CloudFeed).where(CloudFeed.topic_id == topic.id).order_by(CloudFeed.name)
    )
    subs = list(found.scalars())
    entries = [_subscription_entry(topic_name, row, now) for row in subs[skip : skip + top]]
    return _listed(f"/{topic_name}/subscriptions", entries, now)


async def _subscription(
    session: AsyncSession, call: Call, topic_name: str, sub: str, prefix: str | None, now: datetime
) -> Reply:
    topic = await _topic(session, topic_name)
    if topic is None:
        raise AdminError(404, f"{topic_name} is not found.")
    full = topic_name + SUB_SEGMENT + sub
    feed = await _feed(session, full)
    if call.method == "GET":
        if feed is None:
            raise AdminError(404, f"{full} is not found.")
        return _with_etag(200, _subscription_entry(topic_name, feed, now), feed)
    if call.method == "DELETE":
        if feed is None:
            raise AdminError(404, f"{full} is not found.")
        dead = await _feed(session, full + DEAD_LETTER_SUFFIX)
        if dead is not None:
            await session.delete(dead)
        await session.delete(feed)
        return Reply(200)
    if call.method != "PUT":
        raise AdminError(405, "The method is not allowed.")
    if not SUB_NAME.fullmatch(sub):
        raise AdminError(400, f"{sub} is not a valid subscription name.")
    root = xml.parse(call.body)
    element = xml.find_description(root, ("SubscriptionDescription",))
    if element is None:
        raise AdminError(400, "The body has no subscription description.")
    fresh = _settings_in(element)
    status = _status_in(element)
    await _check_forwarding(session, prefix, fresh, topic_ok=True)
    if feed is None:
        created = CloudFeed(
            cloud=CLOUD,
            scope=SCOPE,
            name=full,
            topic_id=topic.id,
            settings={**fresh, RULES: default_rules()},
            state=status,
        )
        session.add(created)
        session.add(
            CloudFeed(cloud=CLOUD, scope=SCOPE, name=full + DEAD_LETTER_SUFFIX, settings={})
        )
        await session.flush()
        return _with_etag(201, _subscription_entry(topic_name, created, now), created)
    _require_if_match(call.headers, _etag_of(feed))
    feed.settings = {**fresh, RULES: (feed.settings or {}).get(RULES) or default_rules()}
    feed.state = status
    return _with_etag(200, _subscription_entry(topic_name, feed, now), feed)


async def _rules(
    session: AsyncSession, call: Call, topic_name: str, sub: str, now: datetime
) -> Reply:
    feed = await _subscription_feed(session, topic_name, sub)
    if call.method != "GET":
        raise AdminError(405, "The method is not allowed.")
    rules = await all_rules(session, feed.id)
    entries = [_rule_entry(topic_name, sub, name, stored, now) for name, stored in rules.items()]
    return _listed(f"/{topic_name}/subscriptions/{sub}/rules", entries, now)


async def _rule(
    session: AsyncSession, call: Call, topic_name: str, sub: str, name: str, now: datetime
) -> Reply:
    feed = await _subscription_feed(session, topic_name, sub)
    stored = await rule_of_feed(session, feed.id, name)
    if call.method == "GET":
        if stored is None:
            raise AdminError(404, f"{name} is not found.")
        return _with_rule_etag(200, _rule_entry(topic_name, sub, name, stored, now), stored)
    if call.method == "DELETE":
        if not await drop_rule(session, feed.id, name):
            raise AdminError(404, f"{name} is not found.")
        return Reply(200)
    if call.method != "PUT":
        raise AdminError(405, "The method is not allowed.")
    root = xml.parse(call.body)
    element = xml.find_description(root, ("RuleDescription",))
    if element is None:
        raise AdminError(400, "The body has no rule description.")
    wanted = checked(xml.rule_from_xml(element))
    if stored is not None:
        _require_if_match(call.headers, _digest(stored))
    await set_rule(session, feed.id, name, wanted)
    status = 200 if stored is not None else 201
    return _with_rule_etag(status, _rule_entry(topic_name, sub, name, wanted, now), wanted)


async def _listing(
    session: AsyncSession, kind: str, prefix: str | None, query: str, now: datetime
) -> Reply:
    skip, top = _paging(query)
    if kind == "queues":
        found = await session.execute(
            select(CloudFeed)
            .where(CloudFeed.cloud == CLOUD, CloudFeed.scope == SCOPE, CloudFeed.topic_id.is_(None))
            .order_by(CloudFeed.name)
        )
        rows = [
            row
            for row in found.scalars()
            if "/" not in row.name and feeds.allowed(prefix, row.name)
        ]
        entries = [_queue_listing(row, now) for row in rows[skip : skip + top]]
    elif kind == "topics":
        found = await session.execute(
            select(CloudTopic)
            .where(CloudTopic.cloud == CLOUD, CloudTopic.scope == SCOPE)
            .order_by(CloudTopic.name)
        )
        topics = [row for row in found.scalars() if feeds.allowed(prefix, row.name)]
        entries = [_topic_entry(row, now) for row in topics[skip : skip + top]]
    else:
        raise AdminError(404, "Not found.")
    return _listed(f"/$Resources/{kind}", entries, now)


async def _queue_entry(session: AsyncSession, feed: CloudFeed, now: datetime) -> str:
    """A queue's entry, with its runtime counts."""
    dead = await _feed(session, feed.name + DEAD_LETTER_SUFFIX)
    counts = await _counts(session, feed.id, None if dead is None else dead.id, now)
    content = xml.description_xml(
        "QueueDescription", _values_out(feed.settings or {}, feed.state), extra=counts
    )
    return xml.entry_xml(feed.name, "/" + feed.name, content, _stamp(now))


def _queue_listing(feed: CloudFeed, now: datetime) -> str:
    content = xml.description_xml("QueueDescription", _values_out(feed.settings or {}, feed.state))
    return xml.entry_xml(feed.name, "/" + feed.name, content, _stamp(now))


def _topic_entry(topic: CloudTopic, now: datetime) -> str:
    settings = topic.settings or {}
    values = _values_out(settings, settings.get("status", "active"))
    content = xml.description_xml("TopicDescription", values)
    return xml.entry_xml(topic.name, "/" + topic.name, content, _stamp(now))


def _subscription_entry(topic_name: str, feed: CloudFeed, now: datetime) -> str:
    sub = feed.name.rpartition(SUB_SEGMENT)[2]
    settings = {key: value for key, value in (feed.settings or {}).items() if key != RULES}
    content = xml.description_xml("SubscriptionDescription", _values_out(settings, feed.state))
    return xml.entry_xml(sub, f"/{topic_name}/subscriptions/{sub}", content, _stamp(now))


def _rule_entry(topic_name: str, sub: str, name: str, stored: dict[str, Any], now: datetime) -> str:
    path = f"/{topic_name}/subscriptions/{sub}/rules/{name}"
    return xml.entry_xml(name, path, xml.rule_xml(stored, _stamp(now)), _stamp(now))


async def _counts(session: AsyncSession, feed_id: int, dead_id: int | None, now: datetime) -> str:
    """The runtime counts of a queue, as the client's MessageCount and CountDetails elements."""
    scheduled = and_(SCHEDULED_ONLY, CloudFeedMessage.visible_at > now)
    active = await _count(session, feed_id, CloudFeedMessage.visible_at < DEFERRED_AT, ~scheduled)
    deferred = await _count(session, feed_id, CloudFeedMessage.visible_at == DEFERRED_AT)
    scheduled_count = await _count(session, feed_id, scheduled)
    dead = (
        0
        if dead_id is None
        else await _count(session, dead_id, CloudFeedMessage.visible_at < DEFERRED_AT)
    )
    details = {
        "ActiveMessageCount": active,
        "DeadLetterMessageCount": dead,
        "ScheduledMessageCount": scheduled_count,
        "TransferMessageCount": 0,
        "TransferDeadLetterMessageCount": 0,
    }
    inner = "".join(f"<{key}>{value}</{key}>" for key, value in details.items())
    total = active + dead + scheduled_count + deferred
    return f"<MessageCount>{total}</MessageCount><CountDetails>{inner}</CountDetails>"


async def _count(session: AsyncSession, feed_id: int, *where: Any) -> int:
    found = await session.execute(
        select(func.count())
        .select_from(CloudFeedMessage)
        .where(CloudFeedMessage.feed_id == feed_id, CloudFeedMessage.acked_at.is_(None), *where)
    )
    return int(found.scalar_one())


async def _topic(session: AsyncSession, name: str) -> CloudTopic | None:
    found = await session.execute(
        select(CloudTopic).where(
            CloudTopic.cloud == CLOUD, CloudTopic.scope == SCOPE, CloudTopic.name == name
        )
    )
    return found.scalar_one_or_none()


async def _queue(session: AsyncSession, name: str) -> CloudFeed | None:
    if "/" in name:
        return None
    feed = await _feed(session, name)
    return feed if feed is not None and feed.topic_id is None else None


async def _feed(session: AsyncSession, name: str) -> CloudFeed | None:
    return await feeds.feed(session, CLOUD, SCOPE, name)


async def _subscription_feed(session: AsyncSession, topic_name: str, sub: str) -> CloudFeed:
    topic = await _topic(session, topic_name)
    feed = await _feed(session, topic_name + SUB_SEGMENT + sub)
    if topic is None or feed is None or feed.topic_id != topic.id:
        raise AdminError(404, f"{topic_name}/{sub} is not found.")
    return feed


async def _check_forwarding(
    session: AsyncSession, prefix: str | None, settings: dict[str, Any], topic_ok: bool
) -> None:
    """A forward target must exist: a queue, or a topic for forward_to. The key must see it too."""
    for key, may_be_topic in ((FORWARD_TO, topic_ok), (FORWARD_DEAD, False)):
        target = settings.get(key)
        if not target:
            continue
        if not feeds.allowed(prefix, target):
            raise AdminError(401, "The key may not see the forwarding target.")
        if await _queue(session, target) is not None:
            continue
        if may_be_topic and await _topic(session, target) is not None:
            continue
        raise AdminError(400, f"The forwarding target {target} is not found.")


def _settings_in(element: Any) -> dict[str, Any]:
    values = {xml.local_name(item): (item.text or "").strip() for item in element}
    settings: dict[str, Any] = {}
    for element_name, key, kind, _default in FIELDS:
        if element_name in values:
            settings[key] = _parse(kind, values[element_name])
    return settings


def _parse(kind: str, text: str) -> Any:
    if kind == "duration":
        seconds = xml.duration_seconds(text)
        return None if seconds >= xml.FOREVER_SECONDS else seconds
    if kind == "bool":
        if text.lower() not in ("true", "false"):
            raise AdminError(400, f"{text} is not true or false.")
        return text.lower() == "true"
    if kind == "int":
        try:
            return int(text)
        except ValueError as error:
            raise AdminError(400, f"{text} is not a whole number.") from error
    return text


def _status_in(element: Any) -> str:
    text = xml.text_of(element, "Status") or "Active"
    if text not in STATUS:
        raise AdminError(400, f"{text} is not a status.")
    return STATUS[text]


def _values_out(settings: dict[str, Any], status: str) -> dict[str, str]:
    values = {
        element: _format(kind, settings.get(key, default)) for element, key, kind, default in FIELDS
    }
    values["Status"] = STATUS_NAME.get(status, "Active")
    return values


def _format(kind: str, value: Any) -> str:
    if kind == "duration":
        return xml.duration_text(value)
    if kind == "bool":
        return "true" if value else "false"
    return "" if value is None else str(value)


def _etag_of(entity: CloudFeed | CloudTopic) -> str:
    """The tag of a queue, a subscription or a topic: its settings and status, without its rules."""
    settings = {key: value for key, value in (entity.settings or {}).items() if key != RULES}
    status = (
        entity.settings.get("status", "active") if isinstance(entity, CloudTopic) else entity.state
    )
    return _digest({"settings": settings, "status": status})


def _digest(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _require_if_match(headers: dict[str, str], etag: str) -> None:
    """An update must name the entity's current tag. Without a tag, the entity exists, so it
    conflicts."""
    wanted = headers.get("if-match")
    if wanted is None:
        raise AdminError(409, "The entity already exists.")
    if wanted.strip() != "*" and wanted.strip().strip('"') != etag:
        raise AdminError(412, "The entity changed since it was read.")


def _with_etag(status: int, entry: str, entity: CloudFeed | CloudTopic) -> Reply:
    return Reply(status, entry, {"Content-Type": ENTRY_TYPE, "ETag": f'"{_etag_of(entity)}"'})


def _with_rule_etag(status: int, entry: str, stored: dict[str, Any]) -> Reply:
    return Reply(status, entry, {"Content-Type": ENTRY_TYPE, "ETag": f'"{_digest(stored)}"'})


def _entry(entry: str) -> Reply:
    return Reply(200, entry, {"Content-Type": ENTRY_TYPE})


def _listed(path: str, entries: list[str], now: datetime) -> Reply:
    return Reply(200, xml.feed_xml(path, entries, _stamp(now)), {"Content-Type": FEED_TYPE})


def _fail(status: int, detail: str) -> Reply:
    return Reply(status, xml.error_xml(status, detail), {"Content-Type": XML_TYPE})


def _paging(query: str) -> tuple[int, int]:
    """The $skip and $top of a list. $top is at most 100, and the default is 100."""
    params = parse_qs(query)
    try:
        skip = int(params.get("$skip", ["0"])[0])
        top = int(params.get("$top", [str(MAX_TOP)])[0])
    except ValueError as error:
        raise AdminError(400, "$skip and $top are whole numbers.") from error
    return max(0, skip), min(max(0, top), MAX_TOP)


def _stamp(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


IDLE_KEY = "auto_delete_idle_seconds"


async def delete_idle(sessions: async_sessionmaker[AsyncSession], now: datetime) -> list[str]:
    """Deletes each queue, subscription and topic idle for longer than its auto delete on idle
    time, with its dead letter queues. Returns their names. The background loop calls it once a
    minute. A subscription is a feed with a topic, so it is checked on its own and never as a
    queue; a topic takes its subscriptions with it."""
    names: list[str] = []
    async with sessions.begin() as session:
        queues = await session.scalars(
            select(CloudFeed).where(CloudFeed.cloud == CLOUD, CloudFeed.topic_id.is_(None))
        )
        for feed in list(queues):
            if _idle_past(feed.settings, feed.updated_at, now):
                names.append(feed.name)
                await _delete_feed(session, feed)
        subs = await session.scalars(
            select(CloudFeed).where(CloudFeed.cloud == CLOUD, CloudFeed.topic_id.is_not(None))
        )
        for subscription in list(subs):
            if _idle_past(subscription.settings, subscription.updated_at, now):
                names.append(subscription.name)
                await _delete_feed(session, subscription)
        topics = await session.scalars(select(CloudTopic).where(CloudTopic.cloud == CLOUD))
        for topic in list(topics):
            if _idle_past(topic.settings, topic.updated_at, now):
                names.append(topic.name)
                subscriptions = await session.scalars(
                    select(CloudFeed).where(CloudFeed.topic_id == topic.id)
                )
                for subscription in list(subscriptions):
                    await _delete_feed(session, subscription)
                await session.delete(topic)
    return names


def _idle_past(settings: dict[str, Any], updated: datetime, now: datetime) -> bool:
    """Whether the entity's idle time is over. A missing or bad setting means it is never idle."""
    seconds = settings.get(IDLE_KEY)
    if isinstance(seconds, bool) or not isinstance(seconds, int | float) or seconds <= 0:
        return False
    return updated + timedelta(seconds=seconds) <= now


async def _delete_feed(session: AsyncSession, feed: CloudFeed) -> None:
    await session.execute(
        delete(CloudFeed).where(
            CloudFeed.cloud == CLOUD,
            CloudFeed.scope == feed.scope,
            CloudFeed.name == feed.name + DEAD_LETTER_SUFFIX,
        )
    )
    await session.delete(feed)
