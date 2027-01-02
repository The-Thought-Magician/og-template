"""The broker's address rules: which entity a link may reach, which node it gets, and the refusals
for a missing, disabled or forbidden entity. Each name is unique to its test."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.bus import Link, LinkRefused, Peer
from app.cloud.bus.broker import (
    CBS_ADDRESS,
    ENTITY_DISABLED,
    NOT_ALLOWED,
    NOT_FOUND,
    SCOPE,
    UNAUTHORIZED,
    Broker,
)
from app.cloud.bus.cbs import CbsNode, Grant, Identity, anonymous
from app.cloud.bus.forwarding import FORWARD_DEAD
from app.cloud.bus.management import Management
from app.cloud.bus.nodes import CLOUD, Receiver, Sender
from app.cloud.bus.sessions import SESSION_FILTER, SessionReceiver
from app.config import Settings
from app.models import CloudFeed, CloudTopic

DEAD_LETTER = "/$DeadLetterQueue"
HOUR = timedelta(hours=1)


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def watch(key: object) -> contextlib.AbstractContextManager[asyncio.Event]:
    return contextlib.nullcontext(asyncio.Event())


def unique(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


def signed_in(*grants: Grant) -> Identity:
    return Identity(grants=list(grants))


def grant(entity: str = "", prefix: str | None = "", expires: timedelta = HOUR) -> Grant:
    return Grant(entity=entity, prefix=prefix, expires=datetime.now(UTC) + expires)


def link(
    address: str,
    role: str = "send",
    identity: object = None,
    filters: dict[str, Any] | None = None,
    snd_settle_mode: int = 2,
) -> Link:
    if identity is None:
        identity = signed_in(grant())
    return Link(
        name=unique("link"),
        address=address,
        role=role,
        filters=filters or {},
        peer=Peer(identity=identity),
        snd_settle_mode=snd_settle_mode,
    )


def unsigned(address: str) -> Link:
    """A link from a peer that has not signed in."""
    return Link(name=unique("link"), address=address, role="send", filters={}, peer=Peer())


async def make_feed(
    sessions: async_sessionmaker[AsyncSession],
    name: str,
    *,
    topic_id: int | None = None,
    state: str = "active",
    settings: dict[str, Any] | None = None,
) -> int:
    async with sessions.begin() as db:
        feed = CloudFeed(
            cloud=CLOUD,
            scope=SCOPE,
            name=name,
            topic_id=topic_id,
            state=state,
            settings=settings or {},
        )
        db.add(feed)
        await db.flush()
        return feed.id


async def make_topic(sessions: async_sessionmaker[AsyncSession], name: str, **settings: Any) -> int:
    async with sessions.begin() as db:
        topic = CloudTopic(cloud=CLOUD, scope=SCOPE, name=name, settings=settings)
        db.add(topic)
        await db.flush()
        return topic.id


async def test_the_cbs_address_gets_the_token_node(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    node = await Broker(cloud_settings, sessions, watch).attach(
        link(CBS_ADDRESS, identity=anonymous())
    )
    assert isinstance(node, CbsNode)
    await node.close()


async def test_a_link_before_sign_in_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    with pytest.raises(LinkRefused) as refused:
        await Broker(cloud_settings, sessions, watch).attach(unsigned(unique("q")))
    assert refused.value.condition == UNAUTHORIZED
    assert refused.value.description == "Sign in first."


async def test_a_token_for_another_entity_does_not_open_this_one(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("q")
    await make_feed(sessions, name)
    other = signed_in(grant(entity=unique("other")))
    with pytest.raises(LinkRefused) as refused:
        await Broker(cloud_settings, sessions, watch).attach(link(name, identity=other))
    assert refused.value.condition == UNAUTHORIZED


async def test_an_ended_token_does_not_open_the_entity(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("q")
    await make_feed(sessions, name)
    ended = signed_in(grant(expires=-HOUR))
    with pytest.raises(LinkRefused) as refused:
        await Broker(cloud_settings, sessions, watch).attach(link(name, identity=ended))
    assert refused.value.condition == UNAUTHORIZED


async def test_a_missing_entity_is_not_found_for_any_role(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    broker = Broker(cloud_settings, sessions, watch)
    name = unique("missing")
    for address, role in [
        (f"{name}/$management", "send"),
        (name, "send"),
        (name, "receive"),
    ]:
        with pytest.raises(LinkRefused) as refused:
            await broker.attach(link(address, role=role))
        assert refused.value.condition == NOT_FOUND


async def test_a_queue_gives_a_sender_and_a_receiver(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("q")
    feed_id = await make_feed(sessions, name)
    broker = Broker(cloud_settings, sessions, watch)
    sender = await broker.attach(link(name, role="send"))
    receiver = await broker.attach(link(name, role="receive"))
    assert isinstance(sender, Sender)
    assert isinstance(receiver, Receiver)
    assert receiver._feed_id == feed_id
    assert receiver._dead_feed_id is None
    await sender.close()
    await receiver.close()


async def test_a_queue_management_link_gets_the_management_node(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("q")
    await make_feed(sessions, name)
    node = await Broker(cloud_settings, sessions, watch).attach(
        link(f"{name}/$management", role="receive")
    )
    assert isinstance(node, Management)
    await node.close()


async def test_a_topic_management_link_gets_the_topic_node(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("t")
    await make_topic(sessions, name)
    node = await Broker(cloud_settings, sessions, watch).attach(
        link(f"{name}/$management", role="send")
    )
    assert isinstance(node, Management)
    await node.close()


async def test_a_topic_takes_sends_and_no_receive(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("t")
    topic_id = await make_topic(sessions, name)
    broker = Broker(cloud_settings, sessions, watch)
    sender = await broker.attach(link(name, role="send"))
    assert isinstance(sender, Sender)
    assert sender._topic_id == topic_id
    await sender.close()
    with pytest.raises(LinkRefused) as refused:
        await broker.attach(link(name, role="receive"))
    assert refused.value.condition == NOT_ALLOWED


async def test_a_subscription_takes_receives_and_no_sends(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    topic_id = await make_topic(sessions, unique("t"))
    name = unique("t") + "/Subscriptions/s1"
    await make_feed(sessions, name, topic_id=topic_id)
    broker = Broker(cloud_settings, sessions, watch)
    with pytest.raises(LinkRefused) as refused:
        await broker.attach(link(name, role="send"))
    assert refused.value.condition == NOT_ALLOWED
    receiver = await broker.attach(link(name, role="receive"))
    assert isinstance(receiver, Receiver)
    await receiver.close()


async def test_a_dead_letter_queue_is_passed_to_the_receiver(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("q")
    await make_feed(sessions, name)
    dead_id = await make_feed(sessions, name + DEAD_LETTER)
    receiver = await Broker(cloud_settings, sessions, watch).attach(link(name, role="receive"))
    assert isinstance(receiver, Receiver)
    assert receiver._dead_feed_id == dead_id
    await receiver.close()


async def test_a_dead_letter_is_forwarded_to_its_target(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("q")
    target = unique("target")
    await make_feed(sessions, name, settings={FORWARD_DEAD: target})
    await make_feed(sessions, name + DEAD_LETTER)
    target_id = await make_feed(sessions, target)
    receiver = await Broker(cloud_settings, sessions, watch).attach(link(name, role="receive"))
    assert isinstance(receiver, Receiver)
    assert receiver._dead_feed_id == target_id
    await receiver.close()


async def test_a_settled_receiver_takes_messages_settled(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("q")
    await make_feed(sessions, name)
    broker = Broker(cloud_settings, sessions, watch)
    unsettled = await broker.attach(link(name, role="receive", snd_settle_mode=2))
    settled = await broker.attach(link(name, role="receive", snd_settle_mode=1))
    assert isinstance(unsettled, Receiver)
    assert isinstance(settled, Receiver)
    assert not unsettled._policy.settled
    assert settled._policy.settled
    await unsettled.close()
    await settled.close()


async def test_a_session_filter_gets_the_session_receiver(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("q")
    await make_feed(sessions, name)
    broker = Broker(cloud_settings, sessions, watch)
    wanted = await broker.attach(link(name, role="receive", filters={SESSION_FILTER: "s1"}))
    anyone = await broker.attach(link(name, role="receive", filters={SESSION_FILTER: None}))
    assert isinstance(wanted, SessionReceiver)
    assert isinstance(anyone, SessionReceiver)
    await wanted.close()
    await anyone.close()


@pytest.mark.parametrize(
    ("state", "role", "refused"),
    [
        pytest.param("disabled", "send", True, id="disabled-send"),
        pytest.param("disabled", "receive", True, id="disabled-receive"),
        pytest.param("sendDisabled", "send", True, id="send-off-send"),
        pytest.param("sendDisabled", "receive", False, id="send-off-receive"),
        pytest.param("receiveDisabled", "send", False, id="receive-off-send"),
        pytest.param("receiveDisabled", "receive", True, id="receive-off-receive"),
    ],
)
async def test_a_disabled_queue_refuses_the_direction_it_is_off_for(
    sessions: async_sessionmaker[AsyncSession],
    cloud_settings: Settings,
    state: str,
    role: str,
    refused: bool,
) -> None:
    name = unique("q")
    await make_feed(sessions, name, state=state)
    broker = Broker(cloud_settings, sessions, watch)
    if refused:
        with pytest.raises(LinkRefused) as error:
            await broker.attach(link(name, role=role))
        assert error.value.condition == ENTITY_DISABLED
    else:
        node = await broker.attach(link(name, role=role))
        await node.close()


async def test_a_disabled_topic_refuses_sends_but_not_management(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    name = unique("t")
    await make_topic(sessions, name, status="disabled")
    broker = Broker(cloud_settings, sessions, watch)
    with pytest.raises(LinkRefused) as error:
        await broker.attach(link(name, role="send"))
    assert error.value.condition == ENTITY_DISABLED
    node = await broker.attach(link(f"{name}/$management", role="send"))
    assert isinstance(node, Management)
    await node.close()


async def test_sign_in_refuses_plain_without_a_token_and_unknown_mechanisms(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    broker = Broker(cloud_settings, sessions, watch)
    assert await broker.sign_in("PLAIN", b"") is None
    assert await broker.sign_in("EXTERNAL", None) is None
    assert isinstance(await broker.sign_in("ANONYMOUS", None), Identity)
