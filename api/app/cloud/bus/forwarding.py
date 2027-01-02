"""Auto forwarding and dead letter forwarding: where a message goes after the entity it was sent to.

A queue or subscription with `forward_to` passes each message on to that entity instead of
keeping it. A target that is a topic fans the message out to its subscriptions, and each of those
may forward again. A queue or subscription with `forward_dead_lettered_to` sends its dead letters
to that entity, not to its own dead letter queue.

Azure follows at most 4 hops, and a forward loop stops there. The message is then kept in the
entity where the last hop stopped (not confirmed against Azure).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.topics import feeds
from app.models import CloudFeed, CloudTopic

__all__ = [
    "Allowed",
    "FORWARD_DEAD",
    "FORWARD_TO",
    "MAX_HOPS",
    "Matcher",
    "dead_letter_target",
    "fan_out",
    "route",
]

FORWARD_TO = "forward_to"
FORWARD_DEAD = "forward_dead_lettered_to"
MAX_HOPS = 4
# What the sender calls for each subscription: the copies that subscription takes.
Matcher = Callable[[AsyncSession, CloudFeed, bytes], Awaitable[list[bytes]]]
# Whether a name may be a target. A key's prefix decides it, so a forward cannot reach past a key.
Allowed = Callable[[str], bool]


def _anyone(name: str) -> bool:
    return True


async def route(
    session: AsyncSession,
    feed: CloudFeed,
    payload: bytes,
    matcher: Matcher | None,
    hops: int = 0,
    allowed: Allowed = _anyone,
) -> list[tuple[int, bytes]]:
    """The feeds a message ends up in when it is sent to `feed`, with the payload for each. A
    target the key may not name is treated like one that does not exist."""
    target = (feed.settings or {}).get(FORWARD_TO)
    if not target or hops >= MAX_HOPS or not allowed(str(target)):
        return [(feed.id, payload)]
    named = await feeds.feed(session, feed.cloud, feed.scope, str(target))
    if named is not None:
        return await route(session, named, payload, matcher, hops + 1, allowed)
    topic = await _topic(session, feed, str(target))
    if topic is None:
        # A target that does not exist keeps the message where it is.
        return [(feed.id, payload)]
    return await fan_out(session, topic.id, payload, matcher, hops + 1, allowed)


async def fan_out(
    session: AsyncSession,
    topic_id: int,
    payload: bytes,
    matcher: Matcher | None,
    hops: int = 0,
    allowed: Allowed = _anyone,
) -> list[tuple[int, bytes]]:
    """Sends a message to every active subscription of a topic, as the rules let it through."""
    found = await session.execute(
        select(CloudFeed).where(CloudFeed.topic_id == topic_id, CloudFeed.state == "active")
    )
    targets: list[tuple[int, bytes]] = []
    for subscription in list(found.scalars()):
        copies = [payload] if matcher is None else await matcher(session, subscription, payload)
        for copy in copies:
            targets.extend(await route(session, subscription, copy, matcher, hops, allowed))
    return targets


async def dead_letter_target(
    session: AsyncSession, feed: CloudFeed, dead_id: int | None, allowed: Allowed = _anyone
) -> int | None:
    """Where a dead letter of `feed` goes: the forwarding target's final feed, or the feed's own
    dead letter queue when it has no forwarding, or when the key may not name the target."""
    target = (feed.settings or {}).get(FORWARD_DEAD)
    if not target or not allowed(str(target)):
        return dead_id
    current = await feeds.feed(session, feed.cloud, feed.scope, str(target))
    if current is None:
        return dead_id
    for _ in range(MAX_HOPS):
        next_name = (current.settings or {}).get(FORWARD_TO)
        if not next_name or not allowed(str(next_name)):
            break
        following = await feeds.feed(session, current.cloud, current.scope, str(next_name))
        if following is None:
            break
        current = following
    return current.id


async def _topic(session: AsyncSession, feed: CloudFeed, name: str) -> CloudTopic | None:
    found = await session.execute(
        select(CloudTopic).where(
            CloudTopic.cloud == feed.cloud, CloudTopic.scope == feed.scope, CloudTopic.name == name
        )
    )
    return found.scalar_one_or_none()
