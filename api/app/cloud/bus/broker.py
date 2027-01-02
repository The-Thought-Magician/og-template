"""The broker: decides what each address of the bus does, for the wire's links.

Addresses: `$cbs` takes tokens. `{entity}` takes sends to a queue or a topic, and receives from a
queue or a subscription. `{entity}/$management` takes the management operations. A subscription
is `{topic}/Subscriptions/{name}`, and its dead letter queue is that address plus
`/$DeadLetterQueue`. Every entity needs a token whose key's name prefix allows it.

The `$coordinator` address is not here: the wire answers it, because a transaction spans the
links of one connection.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Hashable
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.bus import Link, LinkRefused, Node, forwarding
from app.cloud.bus.cbs import (
    CBS_ADDRESS,
    CbsNode,
    Identity,
    TokenRefused,
    anonymous,
    plain_identity,
)
from app.cloud.bus.management import Management
from app.cloud.bus.nodes import CLOUD, Receiver, Sender, Timed, duplicate_window, policy_of, ttl_of
from app.cloud.bus.rules import matches
from app.cloud.bus.sessions import SESSION_FILTER, SessionReceiver
from app.cloud.topics import feeds
from app.config import Settings
from app.models import CloudFeed, CloudTopic

# Queue Storage's feeds use their own name. SCOPE is the bus's scope, which is empty.
SCOPE = ""
MANAGEMENT_SUFFIX = "/$management"
DEAD_LETTER_SUFFIX = "/$DeadLetterQueue"
# ANONYMOUS and MSSBCBS sign in with nothing, and the token comes next on $cbs. PLAIN carries a SAS
# token as its password, so it needs no $cbs.
PLAIN = "PLAIN"
ANONYMOUS_MECHANISMS = frozenset({"ANONYMOUS", "MSSBCBS"})
NOT_FOUND = "amqp:not-found"
ENTITY_DISABLED = "com.microsoft:entity-disabled"
# The states in which an entity takes no sends, and in which it gives no messages.
SEND_OFF = frozenset({"disabled", "sendDisabled"})
RECEIVE_OFF = frozenset({"disabled", "receiveDisabled"})
NOT_ALLOWED = "amqp:not-allowed"
UNAUTHORIZED = "amqp:unauthorized-access"


class Broker:
    """The broker the wire calls. It keeps nothing but the database and the server's signals,
    so one instance serves every connection."""

    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        watch: Callable[[Hashable], AbstractContextManager[asyncio.Event]],
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._watch = watch

    async def sign_in(self, mechanism: str, response: bytes | None) -> object | None:
        if mechanism in ANONYMOUS_MECHANISMS:
            return anonymous()
        if mechanism != PLAIN:
            return None
        try:
            async with self._sessions.begin() as session:
                return await plain_identity(session, self._settings, response, datetime.now(UTC))
        except TokenRefused:
            return None

    async def attach(self, link: Link) -> Node:
        identity = _identity(link)
        if link.address == CBS_ADDRESS:
            return cast(Node, CbsNode(identity, self._sessions, self._settings))
        entity = link.address.removesuffix(MANAGEMENT_SUFFIX)
        now = datetime.now(UTC)
        grant = identity.grant_for(entity, now)
        if grant is None:
            raise LinkRefused(UNAUTHORIZED, "No token covers this entity.")
        # The key's prefix decides which names a forward or a dead letter may reach.
        allowed: forwarding.Allowed = partial(feeds.allowed, grant.prefix)
        async with self._sessions.begin() as session:
            feed = await feeds.feed(session, CLOUD, SCOPE, entity)
            topic = await _topic(session, entity)
            dead_id = None
            if feed is not None:
                dead = await feeds.feed(session, CLOUD, SCOPE, entity + DEAD_LETTER_SUFFIX)
                if dead is not None:
                    # A dead letter goes to the forwarding target when the entity has one.
                    dead_id = await forwarding.dead_letter_target(session, feed, dead.id, allowed)
        _refuse_if_off(link, feed, topic)
        node = self._node_for(link, entity, feed, topic, dead_id, allowed)
        # The link ends when the token that opened it ends, so the node arms a timer for it.
        node.arm(link, grant.expires)
        # The wire calls only what the kind of the link allows, so a node has only those methods.
        return cast(Node, node)

    def _node_for(
        self,
        link: Link,
        entity: str,
        feed: CloudFeed | None,
        topic: CloudTopic | None,
        dead_id: int | None,
        allowed: forwarding.Allowed,
    ) -> Timed:
        if link.address.endswith(MANAGEMENT_SUFFIX):
            if feed is None and topic is None:
                raise LinkRefused(NOT_FOUND, "The entity is not found.")
            if feed is None:
                assert topic is not None
                return Management(
                    self._sessions, None, topic_id=topic.id, matcher=matches, allowed=allowed
                )
            return Management(
                self._sessions, feed.id, dead_id, policy_of(feed.settings), allowed=allowed
            )
        if link.role == "send":
            if topic is not None:
                return Sender(
                    self._sessions,
                    topic_id=topic.id,
                    owner=topic.name,
                    window=duplicate_window(topic.settings),
                    matcher=matches,
                    default_ttl=ttl_of(topic.settings),
                    allowed=allowed,
                )
            if feed is None:
                raise LinkRefused(NOT_FOUND, "The entity is not found.")
            if feed.topic_id is not None:
                raise LinkRefused(NOT_ALLOWED, "A subscription takes no sends.")
            return Sender(
                self._sessions,
                feed_id=feed.id,
                owner=feed.name,
                window=duplicate_window(feed.settings),
                matcher=matches,
                default_ttl=ttl_of(feed.settings),
                allowed=allowed,
            )
        if feed is None:
            condition = NOT_ALLOWED if topic is not None else NOT_FOUND
            raise LinkRefused(condition, f"Receive from {entity} is not allowed.")
        # A client that takes messages settled gets receive and delete, as the client asks.
        policy = replace(policy_of(feed.settings), settled=link.snd_settle_mode == 1)
        if SESSION_FILTER in link.filters:
            wanted = link.filters[SESSION_FILTER]
            return SessionReceiver(
                self._sessions,
                self._watch,
                feed.id,
                dead_id,
                wanted if isinstance(wanted, str) else None,
                policy,
            )
        return Receiver(self._sessions, self._watch, feed.id, dead_id, policy)


def _refuse_if_off(link: Link, feed: CloudFeed | None, topic: CloudTopic | None) -> None:
    """A disabled entity takes no link of the kind it is switched off for."""
    if link.address.endswith(MANAGEMENT_SUFFIX):
        return
    if feed is not None:
        state = feed.state
    elif topic is not None:
        state = str((topic.settings or {}).get("status", "active"))
    else:
        return
    off = SEND_OFF if link.role == "send" else RECEIVE_OFF
    if state in off:
        raise LinkRefused(ENTITY_DISABLED, "The entity is switched off for this.")


def _identity(link: Link) -> Identity:
    identity = link.peer.identity
    if not isinstance(identity, Identity):
        raise LinkRefused(UNAUTHORIZED, "Sign in first.")
    return identity


async def _topic(session: AsyncSession, name: str) -> CloudTopic | None:
    found = await session.execute(
        select(CloudTopic).where(
            CloudTopic.cloud == CLOUD, CloudTopic.scope == SCOPE, CloudTopic.name == name
        )
    )
    return found.scalar_one_or_none()


__all__ = ["CLOUD", "Broker"]
