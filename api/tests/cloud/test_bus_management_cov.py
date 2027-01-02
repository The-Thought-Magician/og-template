"""The management calls that the other management tests do not reach: an unknown operation is not
implemented, a disposition settles a locked message (completed, abandoned, deferred or suspended),
a deferred message is received by its sequence number, scheduling and cancelling refuse bad
arguments, rules are kept on subscriptions only, and a renewal is refused when its lock was taken
over before the renewal."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.bus import management as management_module
from app.cloud.bus.codec import Message, Timestamp, encode_message
from app.cloud.bus.management import (
    ADD_RULE,
    CANCEL,
    DISPOSITION,
    ENUMERATE_RULES,
    PEEK,
    RECEIVE_BY_SEQUENCE,
    REMOVE_RULE,
    RENEW,
    SCHEDULE,
    Management,
)
from app.cloud.bus.nodes import DEFAULT_POLICY, PROPERTY, REASON, SCHEDULED
from app.config import Settings
from app.models import CloudFeedMessage

from .test_bus_fixes import topic_with_subscriptions
from .test_bus_management_calls import call, encoded, lock_one, make_queue, send, status
from .test_bus_messages import make_feed

UNKNOWN = "com.microsoft:no-such-operation"


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def ask(node: Management, operation: str, value: dict[str, Any]) -> Message:
    return await node.request(Message(application={"operation": operation}, value=value))


async def one_message_id(sessions: async_sessionmaker[AsyncSession], feed_id: int) -> int:
    async with sessions.begin() as db:
        found = await db.scalars(
            select(CloudFeedMessage.id).where(CloudFeedMessage.feed_id == feed_id)
        )
        [message_id] = list(found.all())
    return message_id


async def peek_status(sessions: async_sessionmaker[AsyncSession], feed_id: int) -> int:
    reply = await call(sessions, feed_id, PEEK, {"from-sequence-number": 0, "message-count": 5})
    return status(reply)


async def test_an_operation_nobody_wrote_is_not_implemented(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    reply = await call(sessions, feed_id, UNKNOWN, {})
    assert status(reply) == 501
    assert reply.application["error-condition"] == "amqp:not-implemented"


async def test_a_completed_disposition_takes_the_locked_message_out_of_the_queue(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    # The lock token may come as a uuid value, as the wire sends it.
    reply = await call(
        sessions,
        feed_id,
        DISPOSITION,
        {"disposition-status": "completed", "lock-tokens": [receipt]},
    )
    assert status(reply) == 200
    assert await peek_status(sessions, feed_id) == 204


async def test_an_abandoned_disposition_makes_the_locked_message_ready_again(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    reply = await call(
        sessions,
        feed_id,
        DISPOSITION,
        {"disposition-status": "abandoned", "lock-tokens": [str(receipt)]},
    )
    assert status(reply) == 200
    assert await peek_status(sessions, feed_id) == 200


async def test_a_suspended_disposition_dead_letters_the_message_with_its_reason(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, dead_id = await make_feed(sessions, f"susp{uuid4().hex[:8]}")
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    node = Management(sessions, feed_id, dead_id, DEFAULT_POLICY)
    reply = await ask(
        node,
        DISPOSITION,
        {
            "disposition-status": "suspended",
            "lock-tokens": [str(receipt)],
            "deadletter-reason": "Broken",
        },
    )
    assert status(reply) == 200
    async with sessions.begin() as db:
        found = await db.scalars(
            select(CloudFeedMessage).where(CloudFeedMessage.feed_id == dead_id)
        )
        [dead] = list(found.all())
    assert dead.attributes[PROPERTY + REASON] == "Broken"


async def test_a_deferred_disposition_keeps_the_message_for_receiving_by_its_number(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, f"defer{uuid4().hex[:8]}")
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    reply = await call(
        sessions,
        feed_id,
        DISPOSITION,
        {"disposition-status": "defered", "lock-tokens": [str(receipt)]},
    )
    assert status(reply) == 200
    number = await one_message_id(sessions, feed_id)
    received = await call(
        sessions,
        feed_id,
        RECEIVE_BY_SEQUENCE,
        {"sequence-numbers": [number], "receiver-settle-mode": 0},
    )
    assert status(received) == 200
    assert len(received.value["messages"]) == 1


async def test_a_disposition_that_is_not_known_or_whose_lock_is_gone_is_refused(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    await send(sessions, feed_id, encoded("one"))
    await lock_one(sessions, feed_id)
    unknown = await call(
        sessions,
        feed_id,
        DISPOSITION,
        {"disposition-status": "nonsense", "lock-tokens": [str(uuid4())]},
    )
    assert status(unknown) == 400
    not_a_token = await call(
        sessions,
        feed_id,
        DISPOSITION,
        {"disposition-status": "completed", "lock-tokens": ["not-a-uuid"]},
    )
    assert status(not_a_token) == 400
    not_a_text = await call(
        sessions,
        feed_id,
        DISPOSITION,
        {"disposition-status": "completed", "lock-tokens": [7]},
    )
    assert status(not_a_text) == 400
    lost = await call(
        sessions,
        feed_id,
        DISPOSITION,
        {"disposition-status": "completed", "lock-tokens": [str(uuid4())]},
    )
    assert status(lost) == 410


async def test_receive_by_sequence_needs_a_list_of_numbers_and_a_whole_settle_mode(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    bad_numbers = await call(sessions, feed_id, RECEIVE_BY_SEQUENCE, {"sequence-numbers": "7"})
    assert status(bad_numbers) == 400
    bad_mode = await call(
        sessions,
        feed_id,
        RECEIVE_BY_SEQUENCE,
        {"sequence-numbers": [7], "receiver-settle-mode": "first"},
    )
    assert status(bad_mode) == 400


async def test_receiving_by_a_number_that_is_not_deferred_has_no_content(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    await send(sessions, feed_id, encoded("one"))
    number = await one_message_id(sessions, feed_id)
    reply = await call(sessions, feed_id, RECEIVE_BY_SEQUENCE, {"sequence-numbers": [number]})
    assert status(reply) == 204


async def test_receive_and_delete_takes_the_deferred_message_out_as_it_is_handed_out(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id, _ = await make_feed(sessions, f"rcvdel{uuid4().hex[:8]}")
    await send(sessions, feed_id, encoded("one"))
    receipt = await lock_one(sessions, feed_id)
    await call(
        sessions,
        feed_id,
        DISPOSITION,
        {"disposition-status": "defered", "lock-tokens": [str(receipt)]},
    )
    number = await one_message_id(sessions, feed_id)
    reply = await call(
        sessions,
        feed_id,
        RECEIVE_BY_SEQUENCE,
        {"sequence-numbers": [number], "receiver-settle-mode": 1},
    )
    assert status(reply) == 200
    assert await peek_status(sessions, feed_id) == 204


async def test_a_schedule_or_cancel_with_bad_arguments_is_refused(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    topic_id, _ = await topic_with_subscriptions(sessions, f"bad{uuid4().hex[:8]}", ["a"])
    node = Management(sessions, None, topic_id=topic_id)
    not_a_list = await ask(node, SCHEDULE, {"messages": "one"})
    assert not_a_list.application["statusCode"] == 400
    no_message = await ask(node, SCHEDULE, {"messages": [{"message": 5}]})
    assert no_message.application["statusCode"] == 400
    cancel_not_a_list = await ask(node, CANCEL, {"sequence-numbers": "7"})
    assert cancel_not_a_list.application["statusCode"] == 400
    cancel_not_numbers = await ask(node, CANCEL, {"sequence-numbers": ["seven"]})
    assert cancel_not_numbers.application["statusCode"] == 400


async def test_a_scheduled_message_no_subscription_takes_is_answered_and_stored_nowhere(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    topic_id, subscriptions = await topic_with_subscriptions(
        sessions, f"empty{uuid4().hex[:8]}", []
    )
    assert subscriptions == []
    node = Management(sessions, None, topic_id=topic_id)
    raw = encode_message(Message(annotations={SCHEDULED: Timestamp(4102444800000)}, value="body"))
    reply = await ask(node, SCHEDULE, {"messages": [{"message": raw}]})
    assert reply.application["statusCode"] == 200
    assert len(reply.value["sequence-numbers"].items) == 1


async def test_rules_are_kept_on_subscriptions_and_their_names_and_descriptions_are_checked(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    topic_name = f"rules{uuid4().hex[:8]}"
    _, [subscription] = await topic_with_subscriptions(sessions, topic_name, ["s"])
    queue = await make_queue(sessions)
    on_queue = Management(sessions, queue, None, DEFAULT_POLICY)
    sub_node = Management(sessions, subscription, None, DEFAULT_POLICY)
    description = {"filter": {"type": "true"}, "action": None}

    assert (
        await ask(sub_node, ADD_RULE, {"rule-name": 5, "rule-description": description})
    ).application["statusCode"] == 400
    not_a_description = await ask(
        sub_node, ADD_RULE, {"rule-name": "r", "rule-description": "not a dict"}
    )
    assert not_a_description.application["statusCode"] == 400
    assert (
        await ask(on_queue, ADD_RULE, {"rule-name": "r", "rule-description": description})
    ).application["statusCode"] == 403
    added = await ask(sub_node, ADD_RULE, {"rule-name": "r", "rule-description": description})
    assert added.application["statusCode"] == 200
    again = await ask(sub_node, ADD_RULE, {"rule-name": "r", "rule-description": description})
    assert again.application["statusCode"] == 409
    assert (await ask(sub_node, REMOVE_RULE, {"rule-name": 5})).application["statusCode"] == 400
    assert (await ask(on_queue, REMOVE_RULE, {"rule-name": "r"})).application["statusCode"] == 403
    assert (await ask(on_queue, ENUMERATE_RULES, {})).application["statusCode"] == 403


async def test_a_renewal_whose_lock_is_taken_over_before_it_runs_is_lost(
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed_id = await make_queue(sessions)
    await send(sessions, feed_id, encoded("one"))
    receipt: UUID = await lock_one(sessions, feed_id)
    real_holds = management_module.holds

    async def seen_then_taken(session: AsyncSession, feed: int, token: UUID, now: Any) -> bool:
        # The check sees the lock, then another reader takes the message before the renewal runs.
        assert await real_holds(session, feed, token, now)
        await session.execute(
            update(CloudFeedMessage)
            .where(CloudFeedMessage.receipt == token)
            .values(receipt=uuid4())
        )
        return True

    monkeypatch.setattr(management_module, "holds", seen_then_taken)
    reply = await call(sessions, feed_id, RENEW, {"lock-tokens": [str(receipt)]})
    assert status(reply) == 410
    assert reply.application["error-condition"] == "com.microsoft:message-lock-lost"


async def test_a_cancel_leaves_a_message_that_was_not_scheduled(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    await send(sessions, feed_id, encoded("one"))
    async with sessions.begin() as db:
        await db.execute(
            update(CloudFeedMessage)
            .where(CloudFeedMessage.feed_id == feed_id)
            .values(visible_at=datetime.now(UTC) + timedelta(hours=1))
        )
    number = await one_message_id(sessions, feed_id)
    reply = await call(sessions, feed_id, CANCEL, {"sequence-numbers": [number]})
    assert status(reply) == 200
    assert await one_message_id(sessions, feed_id) == number


async def test_a_scheduled_message_on_a_queue_is_cancelled_and_leaves_the_feed(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    feed_id = await make_queue(sessions)
    queue = Management(sessions, feed_id, None, DEFAULT_POLICY)
    raw = encode_message(Message(annotations={SCHEDULED: Timestamp(4102444800000)}, value="body"))
    scheduled = await ask(queue, SCHEDULE, {"messages": [{"message": raw}]})
    assert scheduled.application["statusCode"] == 200
    [number] = list(scheduled.value["sequence-numbers"].items)
    cancelled = await ask(queue, CANCEL, {"sequence-numbers": [number]})
    assert cancelled.application["statusCode"] == 200
    async with sessions.begin() as db:
        left = await db.scalars(
            select(CloudFeedMessage.id).where(CloudFeedMessage.feed_id == feed_id)
        )
        assert list(left.all()) == []


async def test_a_rule_is_removed_once_and_a_second_removal_is_not_found(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _, [subscription] = await topic_with_subscriptions(sessions, f"drop{uuid4().hex[:8]}", ["s"])
    node = Management(sessions, subscription, None, DEFAULT_POLICY)
    description = {"filter": {"type": "true"}, "action": None}
    missing = await ask(node, REMOVE_RULE, {"rule-name": "r"})
    assert missing.application["statusCode"] == 404
    added = await ask(node, ADD_RULE, {"rule-name": "r", "rule-description": description})
    assert added.application["statusCode"] == 200
    removed = await ask(node, REMOVE_RULE, {"rule-name": "r"})
    assert removed.application["statusCode"] == 200
    again = await ask(node, REMOVE_RULE, {"rule-name": "r"})
    assert again.application["statusCode"] == 404


async def test_enumerating_the_rules_of_a_subscription_lists_each_name_and_description(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _, [subscription] = await topic_with_subscriptions(sessions, f"list{uuid4().hex[:8]}", ["s"])
    node = Management(sessions, subscription, None, DEFAULT_POLICY)
    description = {"filter": {"type": "true"}, "action": None}
    await ask(node, ADD_RULE, {"rule-name": "keep", "rule-description": description})
    listed = await ask(node, ENUMERATE_RULES, {})
    assert listed.application["statusCode"] == 200
    assert [rule["rule-name"] for rule in listed.value["rules"]] == ["keep"]
