"""The administration calls, forwarding, topic rules and the rule calls of the management link,
on the database. Each name is unique to its test, so the tests do not see each other's rows."""

from __future__ import annotations

import base64
import hashlib
import hmac
import uuid
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote_plus

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.auth import box, server_secret
from app.cloud.bus import forwarding
from app.cloud.bus.admin import Admin, Call
from app.cloud.bus.broker import SCOPE
from app.cloud.bus.codec import Message, encode_message
from app.cloud.bus.management import ADD_RULE, ENUMERATE_RULES, REMOVE_RULE, Management
from app.cloud.bus.nodes import CLOUD, Sender
from app.cloud.bus.rules import default_rules, matches
from app.config import Settings
from app.models import CloudFeed, CloudFeedMessage, CloudKey, CloudTopic

ATOM = "http://www.w3.org/2005/Atom"
SB = "http://schemas.microsoft.com/netservices/2010/10/servicebus/connect"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
SECRET = b"admin-test-secret"
RESOURCE = "https://namespace.servicebus.windows.net/"
EXPIRY = "4102444800"


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def unique(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


async def add_key(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, prefix: str = ""
) -> str:
    name = unique("key")
    async with sessions.begin() as session:
        session.add(
            CloudKey(
                id=name,
                cloud="azure",
                secret=box(server_secret(settings)).encrypt(SECRET),
                queue_prefix=prefix,
            )
        )
    return name


def auth_for(key: str) -> dict[str, str]:
    """A SAS token signed with the key's secret, as the client makes it."""
    digest = hmac.new(
        SECRET, (quote_plus(RESOURCE) + "\n" + EXPIRY).encode(), hashlib.sha256
    ).digest()
    signature = quote_plus(base64.b64encode(digest).decode())
    token = f"sr={quote_plus(RESOURCE)}&sig={signature}&se={EXPIRY}&skn={key}"
    return {"authorization": f"SharedAccessSignature {token}"}


def description(kind: str, *pairs: tuple[str, str]) -> bytes:
    values = "".join(f"<{name}>{value}</{name}>" for name, value in pairs)
    return wrap(f'<{kind} xmlns="{SB}">{values}</{kind}>')


def wrap(inner: str) -> bytes:
    return (
        f'<entry xmlns="{ATOM}"><content type="application/xml">{inner}</content></entry>'.encode()
    )


def rule_body(expression: str) -> bytes:
    return wrap(
        f'<RuleDescription xmlns="{SB}" xmlns:i="{XSI}"><Filter i:type="SqlFilter">'
        f"<SqlExpression>{expression}</SqlExpression></Filter>"
        '<Action i:type="EmptyRuleAction"/></RuleDescription>'
    )


def plain(**application: Any) -> bytes:
    return encode_message(
        Message(properties={"subject": "order"}, application=application, value="body")
    )


async def make_feed(sessions: async_sessionmaker[AsyncSession], name: str, **settings: Any) -> int:
    async with sessions.begin() as db:
        feed = CloudFeed(cloud=CLOUD, scope=SCOPE, name=name, settings=settings)
        db.add(feed)
        await db.flush()
        return feed.id


async def count_rows(sessions: async_sessionmaker[AsyncSession], feed_id: int) -> int:
    async with sessions.begin() as db:
        found = await db.execute(
            select(CloudFeedMessage).where(CloudFeedMessage.feed_id == feed_id)
        )
        return len(list(found.scalars()))


async def test_a_queue_is_created_read_and_deleted(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    name = unique("q")
    made = await api.answer(
        Call("PUT", f"/{name}", auth, description("QueueDescription", ("LockDuration", "PT2M")))
    )
    assert made.status == 201
    got = await api.answer(Call("GET", f"/{name}", auth))
    assert got.status == 200
    assert "<LockDuration>PT2M</LockDuration>" in got.body
    assert "<ActiveMessageCount>0</ActiveMessageCount>" in got.body
    assert (
        await api.answer(Call("PUT", f"/{name}", auth, description("QueueDescription")))
    ).status == 409
    assert (await api.answer(Call("DELETE", f"/{name}", auth))).status == 200
    assert (await api.answer(Call("GET", f"/{name}", auth))).status == 404


async def test_an_update_needs_the_current_tag(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    name = unique("tag")
    made = await api.answer(Call("PUT", f"/{name}", auth, description("QueueDescription")))
    etag = made.headers["ETag"].strip('"')
    stale = await api.answer(
        Call("PUT", f"/{name}", {**auth, "if-match": '"stale"'}, description("QueueDescription"))
    )
    assert stale.status == 412
    fresh = await api.answer(
        Call(
            "PUT",
            f"/{name}",
            {**auth, "if-match": f'"{etag}"'},
            description("QueueDescription", ("MaxDeliveryCount", "7")),
        )
    )
    assert fresh.status == 200
    assert "<MaxDeliveryCount>7</MaxDeliveryCount>" in fresh.body


async def test_a_call_without_a_good_token_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    assert (await api.answer(Call("GET", "/any", {}))).status == 401
    assert (await api.answer(Call("GET", "/any", auth_for(unique("nokey"))))).status == 401


async def test_a_key_sees_only_the_names_under_its_prefix(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings, prefix="app-"))
    outside = await api.answer(
        Call("PUT", f"/{unique('other')}", auth, description("QueueDescription"))
    )
    assert outside.status == 401
    inside = await api.answer(
        Call("PUT", f"/app-{unique('in')}", auth, description("QueueDescription"))
    )
    assert inside.status == 201


async def test_a_body_with_a_dtd_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    body = b'<!DOCTYPE a [<!ENTITY x "y">]><a/>'
    assert (await api.answer(Call("PUT", f"/{unique('x')}", auth, body))).status == 400


async def test_a_subscription_starts_with_the_default_rule_and_takes_rules(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("t")
    assert (
        await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    ).status == 201
    made = await api.answer(
        Call("PUT", f"/{topic}/subscriptions/s1", auth, description("SubscriptionDescription"))
    )
    assert made.status == 201
    listed = await api.answer(Call("GET", f"/{topic}/subscriptions/s1/rules", auth))
    assert "$Default" in listed.body
    added = await api.answer(
        Call("PUT", f"/{topic}/subscriptions/s1/rules/big", auth, rule_body("size &gt; 3"))
    )
    assert added.status == 201
    got = await api.answer(Call("GET", f"/{topic}/subscriptions/s1/rules/big", auth))
    assert "size &gt; 3" in got.body
    assert (
        await api.answer(Call("DELETE", f"/{topic}/subscriptions/s1/rules/big", auth))
    ).status == 200
    assert (
        await api.answer(Call("DELETE", f"/{topic}/subscriptions/s1/rules/big", auth))
    ).status == 404


async def test_a_missing_topic_and_a_bad_path_are_not_found(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    assert (await api.answer(Call("GET", f"/{unique('none')}/subscriptions", auth))).status == 404
    assert (await api.answer(Call("GET", f"/{unique('none')}/other/x", auth))).status == 404


async def test_the_lists_page_their_entries(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    await api.answer(Call("PUT", f"/{unique('list')}", auth, description("QueueDescription")))
    one = await api.answer(Call("GET", "/$Resources/queues?$top=1", auth))
    assert one.status == 200
    assert one.body.count("<entry xmlns") == 1
    assert (await api.answer(Call("GET", "/$Resources/queues?$top=x", auth))).status == 400
    assert (await api.answer(Call("GET", "/$Resources/rules", auth))).status == 404


async def test_a_queue_that_forwards_keeps_nothing(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    target_name, source_name = unique("dst"), unique("src")
    target = await make_feed(sessions, target_name)
    source = await make_feed(sessions, source_name, forward_to=target_name)
    await Sender(sessions, feed_id=source, owner=source_name).send(plain(), True)
    assert await count_rows(sessions, source) == 0
    assert await count_rows(sessions, target) == 1


async def test_a_forward_loop_stops_after_four_hops(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    a_name, b_name = unique("a"), unique("b")
    a = await make_feed(sessions, a_name, forward_to=b_name)
    b = await make_feed(sessions, b_name, forward_to=a_name)
    await Sender(sessions, feed_id=a, owner=a_name).send(plain(), True)
    assert await count_rows(sessions, a) + await count_rows(sessions, b) == 1


async def test_a_topic_sends_to_each_subscription_whose_rules_fit(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    topic_name = unique("topic")
    async with sessions.begin() as db:
        topic = CloudTopic(cloud=CLOUD, scope=SCOPE, name=topic_name, settings={})
        db.add(topic)
        await db.flush()
        topic_id = topic.id
        yes = CloudFeed(
            cloud=CLOUD,
            scope=SCOPE,
            name=f"{topic_name}/Subscriptions/yes",
            topic_id=topic_id,
            settings={"rules": default_rules()},
        )
        no = CloudFeed(
            cloud=CLOUD,
            scope=SCOPE,
            name=f"{topic_name}/Subscriptions/no",
            topic_id=topic_id,
            settings={"rules": {"never": {"filter": {"type": "false"}, "action": None}}},
        )
        db.add_all([yes, no])
        await db.flush()
        yes_id, no_id = yes.id, no.id
    await Sender(sessions, topic_id=topic_id, owner=topic_name, matcher=matches).send(plain(), True)
    assert await count_rows(sessions, yes_id) == 1
    assert await count_rows(sessions, no_id) == 0


async def test_a_dead_letter_goes_to_the_forwarding_target(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    target_name, source_name = unique("dl"), unique("src")
    target = await make_feed(sessions, target_name)
    source = await make_feed(sessions, source_name, forward_dead_lettered_to=target_name)
    plain_feed = await make_feed(sessions, unique("plain"))
    async with sessions.begin() as db:
        forwarded = await db.get(CloudFeed, source)
        plain_row = await db.get(CloudFeed, plain_feed)
        assert forwarded is not None
        assert plain_row is not None
        assert await forwarding.dead_letter_target(db, forwarded, 999) == target
        assert await forwarding.dead_letter_target(db, plain_row, 999) == 999


async def test_rules_are_added_listed_and_removed_on_the_management_link(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    topic_name = unique("mt")
    async with sessions.begin() as db:
        topic = CloudTopic(cloud=CLOUD, scope=SCOPE, name=topic_name, settings={})
        db.add(topic)
        await db.flush()
        sub = CloudFeed(
            cloud=CLOUD,
            scope=SCOPE,
            name=f"{topic_name}/Subscriptions/s",
            topic_id=topic.id,
            settings={"rules": default_rules()},
        )
        db.add(sub)
        await db.flush()
        sub_id = sub.id
    link = Management(sessions, sub_id)
    rule = {"filter": {"type": "true"}, "action": None}
    added = await link.request(
        Message(
            application={"operation": ADD_RULE},
            value={"rule-name": "all", "rule-description": rule},
        )
    )
    assert added.application["statusCode"] == 200
    listed = await link.request(Message(application={"operation": ENUMERATE_RULES}, value={}))
    names = {item["rule-name"] for item in listed.value["rules"]}
    assert names == {"$Default", "all"}
    removed = await link.request(
        Message(application={"operation": REMOVE_RULE}, value={"rule-name": "all"})
    )
    assert removed.application["statusCode"] == 200
    gone = await link.request(
        Message(application={"operation": REMOVE_RULE}, value={"rule-name": "all"})
    )
    assert gone.application["statusCode"] == 404
