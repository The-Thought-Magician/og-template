"""The $management link of a queue or subscription: the operations the client sends on it.

Written here: peek, lock renewal, every disposition (complete, abandon, defer, dead letter),
receive by sequence number (deferred messages), scheduled send and cancel, and the session
calls (renewal, get and set of the state, and the list of session ids). Every other operation
answers 501. Status codes and
reply shapes are from the client's source, not from a Microsoft page, so they are marked as
unconfirmed in the docs.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, TypeGuard
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.bus import ABANDON, ACCEPTED, DEFER, Outcome, forwarding
from app.cloud.bus.codec import Array, Message
from app.cloud.bus.nodes import (
    DEFAULT_POLICY,
    DEFERRED_AT,
    REASON,
    REASON_DESCRIPTION,
    Policy,
    Prepared,
    Timed,
    apply,
    holds,
    ms_time,
    prepare,
    stamped,
    store,
    touch_feed,
    touch_topic,
)
from app.cloud.bus.replies import reply_to
from app.cloud.bus.rules import RuleError, all_rules, checked, drop_rule, rule_of_feed, set_rule
from app.cloud.bus.sessions import get_state, renew, session_ids, set_state
from app.cloud.topics import feeds
from app.models import CloudFeed, CloudFeedMessage

PEEK = "com.microsoft:peek-message"
RENEW = "com.microsoft:renew-lock"
RENEW_SESSION = "com.microsoft:renew-session-lock"
DISPOSITION = "com.microsoft:update-disposition"
GET_STATE = "com.microsoft:get-session-state"
LIST_SESSIONS = "com.microsoft:get-message-sessions"
# The listing's sentinel for "no time given": the largest .NET date, in milliseconds.
LISTING_SINCE_MS = 253402300800000
LIST_PAGE = 100
# The key in a message's settings that holds the sequence number of its topic's scheduled copies.
TOPIC_SEQUENCE = "topic_sequence"
SET_STATE = "com.microsoft:set-session-state"
SCHEDULE = "com.microsoft:schedule-message"
CANCEL = "com.microsoft:cancel-scheduled-message"
TOPIC_OPERATIONS = frozenset({SCHEDULE, CANCEL})
RECEIVE_BY_SEQUENCE = "com.microsoft:receive-by-sequence-number"
ADD_RULE = "com.microsoft:add-rule"
REMOVE_RULE = "com.microsoft:remove-rule"
ENUMERATE_RULES = "com.microsoft:enumerate-rules"
NOT_ALLOWED = 403
EXISTS = 409
OK = 200
NO_CONTENT = 204
BAD_REQUEST = 400
LOCK_LOST = 410
NOT_IMPLEMENTED = 501
NOT_FOUND = 404
PEEK_LIMIT = 256
LOCK_LOST_CONDITION = "com.microsoft:message-lock-lost"
SESSION_LOST_CONDITION = "com.microsoft:session-lock-lost"
ARGUMENT_ERROR = "com.microsoft:argument-error"
# The type code of a long, for the array of sequence numbers in a reply.
LONG = 0x81


class Management(Timed):
    """Answers the management requests of one queue or subscription."""

    requests = True

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        feed_id: int | None,
        dead_feed_id: int | None = None,
        policy: Policy = DEFAULT_POLICY,
        *,
        topic_id: int | None = None,
        matcher: forwarding.Matcher | None = None,
        allowed: forwarding.Allowed | None = None,
    ) -> None:
        super().__init__()
        self._sessions = sessions
        self._feed_id = feed_id
        self._dead_feed_id = dead_feed_id
        self._policy = policy
        # A topic keeps only scheduled messages: they are copied into its subscriptions.
        self._topic_id = topic_id
        self._matcher = matcher
        self._allowed: forwarding.Allowed = allowed or (lambda name: True)

    @property
    def _feed(self) -> int:
        """The queue or subscription of a call that needs one. Only a topic has none, and it
        takes just the topic operations, which do not reach here."""
        assert self._feed_id is not None
        return self._feed_id

    async def request(self, message: Message) -> Message:
        return _azure_status(await self._answer(message))

    async def _answer(self, message: Message) -> Message:
        operation = str(message.application.get("operation", ""))
        body = message.value if isinstance(message.value, dict) else {}
        handler = _HANDLERS.get(operation)
        await self._touch()
        if self._topic_id is not None and operation not in TOPIC_OPERATIONS:
            return reply_to(
                message,
                NOT_ALLOWED,
                "A topic keeps only scheduled messages.",
                error="amqp:not-allowed",
            )
        if handler is None:
            return reply_to(
                message,
                NOT_IMPLEMENTED,
                "This operation is not written yet.",
                error="amqp:not-implemented",
            )
        return await handler(self, message, body)

    async def _touch(self) -> None:
        """A call on the link is activity, so it moves the entity's idle clock on."""
        now = datetime.now(UTC)
        async with self._sessions.begin() as session:
            if self._feed_id is not None:
                await touch_feed(session, self._feed_id, now)
            if self._topic_id is not None:
                await touch_topic(session, self._topic_id, now)

    async def _peek(self, message: Message, body: dict[str, Any]) -> Message:
        start, count = body.get("from-sequence-number"), body.get("message-count")
        if not _is_int(start) or not _is_int(count):
            return _argument_error(message, "A peek needs a sequence and a count.")
        async with self._sessions.begin() as session:
            found = await session.execute(
                select(CloudFeedMessage)
                .where(
                    CloudFeedMessage.feed_id == self._feed,
                    CloudFeedMessage.acked_at.is_(None),
                    CloudFeedMessage.id >= start,
                )
                .order_by(CloudFeedMessage.id)
                .limit(max(1, min(count, PEEK_LIMIT)))
            )
            rows = list(found.scalars())
        if not rows:
            return reply_to(message, NO_CONTENT, "No messages.")
        peeked = [{"message": stamped(row, counted=False)} for row in rows]
        return reply_to(message, OK, "OK.", value={"messages": peeked})

    async def _renew(self, message: Message, body: dict[str, Any]) -> Message:
        lock_tokens = _uuids(body.get("lock-tokens"))
        if lock_tokens is None:
            return _argument_error(message, "The lock tokens are not a list.")
        expirations = []
        async with self._sessions.begin() as session:
            now = datetime.now(UTC)
            for token in lock_tokens:
                # A lock that ran out cannot be renewed, even if nobody has taken the message since.
                if not await holds(session, self._feed, token, now):
                    return _lock_lost(message)
                row = await feeds.change(
                    session, self._feed, token, wait=self._policy.lease, now=now
                )
                if row is None:
                    return _lock_lost(message)
                expirations.append(ms_time(row.visible_at))
        return reply_to(message, OK, "OK.", value={"expirations": expirations})

    async def _renew_session(self, message: Message, body: dict[str, Any]) -> Message:
        session_id = body.get("session-id")
        if not isinstance(session_id, str):
            return _argument_error(message, "The session id is not text.")
        async with self._sessions.begin() as session:
            until = await renew(
                session, self._feed, session_id, self._policy.lease, datetime.now(UTC)
            )
        if until is None:
            return reply_to(
                message,
                LOCK_LOST,
                "The session lock is lost.",
                error=SESSION_LOST_CONDITION,
            )
        return reply_to(message, OK, "OK.", value={"expiration": ms_time(until)})

    async def _get_state(self, message: Message, body: dict[str, Any]) -> Message:
        session_id = body.get("session-id")
        if not isinstance(session_id, str):
            return _argument_error(message, "The session id is not text.")
        async with self._sessions.begin() as session:
            state = await get_state(session, self._feed, session_id)
        return reply_to(message, OK, "OK.", value={"session-state": state})

    async def _list_sessions(self, message: Message, body: dict[str, Any]) -> Message:
        since, skip, top = body.get("last-updated-time"), body.get("skip"), body.get("top")
        if not _is_int(skip) or not _is_int(top) or skip < 0 or top < 1:
            return _argument_error(message, "A session list needs a skip and a top.")
        if since is not None and (not _is_int(since) or since < 0):
            return _argument_error(message, "The last-updated time is not a time.")
        # The client asks for a listing with the largest date, which means no time at all.
        moment = None
        if since is not None and since < LISTING_SINCE_MS:
            moment = datetime.fromtimestamp(since / 1000, UTC)
        now = datetime.now(UTC)
        async with self._sessions.begin() as session:
            ids = await session_ids(session, self._feed, moment, skip, min(top, LIST_PAGE), now)
        return reply_to(message, OK, "OK.", value={"sessions-ids": [text.encode() for text in ids]})

    async def _set_state(self, message: Message, body: dict[str, Any]) -> Message:
        session_id = body.get("session-id")
        state = body.get("session-state")
        if not isinstance(session_id, str) or not (state is None or isinstance(state, bytes)):
            return _argument_error(message, "The session id or its state is not right.")
        async with self._sessions.begin() as session:
            await set_state(session, self._feed, session_id, state)
        return reply_to(message, OK, "OK.")

    async def _schedule(self, message: Message, body: dict[str, Any]) -> Message:
        items = _items(body.get("messages"))
        if items is None:
            return _argument_error(message, "The messages are not a list.")
        now = datetime.now(UTC)
        try:
            prepared = [prepare(_raw_of(item), now) for item in items]
        except (KeyError, TypeError, ValueError) as error:
            return _argument_error(message, f"A message is not right: {type(error).__name__}.")
        numbers: list[int] = []
        async with self._sessions.begin() as session:
            for item in prepared:
                if self._topic_id is None:
                    row = await store(session, self._feed, item, now)
                    numbers.append(row.id)
                else:
                    numbers.append(await self._store_copies(session, self._topic_id, item, now))
        return reply_to(message, OK, "OK.", value={"sequence-numbers": Array(numbers, LONG)})

    async def _store_copies(
        self, session: AsyncSession, topic_id: int, item: Prepared, now: datetime
    ) -> int:
        """Stores a scheduled message in each subscription it fits. Its sequence number is the
        first copy's id, and every copy keeps that number, so a cancel finds all of them."""
        targets = await forwarding.fan_out(
            session, topic_id, item.raw, self._matcher, allowed=self._allowed
        )
        rows = [await store(session, feed_id, item, now, payload) for feed_id, payload in targets]
        if not rows:
            return 0
        first = rows[0].id
        # The settings are set, not read: a row that was not delayed has none loaded yet.
        for row in rows:
            row.settings = {"scheduled": True, TOPIC_SEQUENCE: first}
        return first

    async def _cancel(self, message: Message, body: dict[str, Any]) -> Message:
        numbers = _ints(body.get("sequence-numbers"))
        if numbers is None:
            return _argument_error(message, "The sequence numbers are not a list.")
        if self._topic_id is not None:
            return await self._cancel_topic(message, numbers)
        async with self._sessions.begin() as session:
            now = datetime.now(UTC)
            found = await session.execute(
                select(CloudFeedMessage).where(
                    CloudFeedMessage.feed_id == self._feed,
                    CloudFeedMessage.id.in_(numbers),
                    CloudFeedMessage.visible_at > now,
                    CloudFeedMessage.visible_at < DEFERRED_AT,
                    CloudFeedMessage.receipt.is_(None),
                )
            )
            for row in list(found.scalars()):
                # Only a scheduled message can be cancelled: a deferred one is not scheduled.
                if (row.settings or {}).get("scheduled") is True:
                    await session.delete(row)
        return reply_to(message, OK, "OK.")

    async def _cancel_topic(self, message: Message, numbers: list[int]) -> Message:
        """Cancels the copies that carry each number, in every subscription of the topic."""
        subscriptions = select(CloudFeed.id).where(CloudFeed.topic_id == self._topic_id)
        async with self._sessions.begin() as session:
            now = datetime.now(UTC)
            for number in numbers:
                found = await session.execute(
                    select(CloudFeedMessage).where(
                        CloudFeedMessage.feed_id.in_(subscriptions),
                        CloudFeedMessage.settings[TOPIC_SEQUENCE].as_string() == str(number),
                        CloudFeedMessage.visible_at > now,
                        CloudFeedMessage.visible_at < DEFERRED_AT,
                        CloudFeedMessage.receipt.is_(None),
                    )
                )
                for row in list(found.scalars()):
                    await session.delete(row)
        return reply_to(message, OK, "OK.")

    async def _receive_by_sequence(self, message: Message, body: dict[str, Any]) -> Message:
        numbers = _ints(body.get("sequence-numbers"))
        settle = body.get("receiver-settle-mode", 0)
        if numbers is None or not _is_int(settle):
            return _argument_error(
                message, "The sequence numbers or the settle mode are not right."
            )
        async with self._sessions.begin() as session:
            now = datetime.now(UTC)
            found = await session.execute(
                select(CloudFeedMessage)
                .where(
                    CloudFeedMessage.feed_id == self._feed,
                    CloudFeedMessage.id.in_(numbers),
                    CloudFeedMessage.visible_at == DEFERRED_AT,
                    CloudFeedMessage.acked_at.is_(None),
                    CloudFeedMessage.expires_at > now,
                )
                .order_by(CloudFeedMessage.id)
                .with_for_update()
            )
            rows = list(found.scalars())
            if not rows:
                return reply_to(message, NO_CONTENT, "No messages.")
            delivered = []
            for row in rows:
                token = uuid4()
                row.visible_at = now + self._policy.lease
                row.receipt = token
                row.attempts += 1
                if settle == 1:
                    # Receive and delete: the message leaves the feed as it is handed out.
                    await feeds.ack(session, self._feed, token, now)
                delivered.append({"message": stamped(row), "lock-token": token})
        return reply_to(message, OK, "OK.", value={"messages": delivered})

    async def _add_rule(self, message: Message, body: dict[str, Any]) -> Message:
        name = body.get("rule-name")
        if not isinstance(name, str):
            return _argument_error(message, "The rule name is not text.")
        try:
            stored = checked(body.get("rule-description"))
        except RuleError as error:
            return _argument_error(message, str(error))
        async with self._sessions.begin() as session:
            if not await self._is_subscription(session):
                return reply_to(
                    message,
                    NOT_ALLOWED,
                    "Rules are on subscriptions only.",
                    error=ARGUMENT_ERROR,
                )
            if await rule_of_feed(session, self._feed, name) is not None:
                return reply_to(
                    message,
                    EXISTS,
                    "The rule exists.",
                    error="com.microsoft:entity-already-exists",
                )
            await set_rule(session, self._feed, name, stored)
        return reply_to(message, OK, "OK.")

    async def _remove_rule(self, message: Message, body: dict[str, Any]) -> Message:
        name = body.get("rule-name")
        if not isinstance(name, str):
            return _argument_error(message, "The rule name is not text.")
        async with self._sessions.begin() as session:
            if not await self._is_subscription(session):
                return reply_to(
                    message,
                    NOT_ALLOWED,
                    "Rules are on subscriptions only.",
                    error=ARGUMENT_ERROR,
                )
            if not await drop_rule(session, self._feed, name):
                return reply_to(
                    message,
                    NOT_FOUND,
                    "The rule is not found.",
                    error="com.microsoft:message-not-found",
                )
        return reply_to(message, OK, "OK.")

    async def _enumerate_rules(self, message: Message, body: dict[str, Any]) -> Message:
        async with self._sessions.begin() as session:
            if not await self._is_subscription(session):
                return reply_to(
                    message,
                    NOT_ALLOWED,
                    "Rules are on subscriptions only.",
                    error=ARGUMENT_ERROR,
                )
            rules = await all_rules(session, self._feed)
        listed = [{"rule-name": name, "rule-description": stored} for name, stored in rules.items()]
        return reply_to(message, OK, "OK.", value={"rules": listed})

    async def _is_subscription(self, session: AsyncSession) -> bool:
        feed = await session.get(CloudFeed, self._feed)
        return feed is not None and feed.topic_id is not None

    async def _dispose(self, message: Message, body: dict[str, Any]) -> Message:
        status = body.get("disposition-status")
        lock_tokens = _uuids(body.get("lock-tokens"))
        outcome = _outcome_for(status, body)
        if lock_tokens is None or outcome is None:
            return _argument_error(message, "The disposition is not known.")
        async with self._sessions.begin() as session:
            now = datetime.now(UTC)
            for token in lock_tokens:
                if not await holds(session, self._feed, token, now):
                    return _lock_lost(message)
                await apply(session, self._feed, self._dead_feed_id, token, outcome, now)
        return reply_to(message, OK, "OK.")


def _azure_status(reply: Message) -> Message:
    """Azure's management reply names its status statusCode and statusDescription. The CBS reply
    keeps status-code, as its own draft names it."""
    names = {"status-code": "statusCode", "status-description": "statusDescription"}
    application = {names.get(name, name): value for name, value in reply.application.items()}
    return replace(reply, application=application)


def _outcome_for(status: Any, body: dict[str, Any]) -> Outcome | None:
    """The settlement a disposition status asks for. Unknown statuses give None."""
    if status == "completed":
        return ACCEPTED
    if status == "abandoned":
        return ABANDON
    if status == "defered":
        return DEFER
    if status == "suspended":
        info = {
            REASON: str(body.get("deadletter-reason") or ""),
            REASON_DESCRIPTION: str(body.get("deadletter-description") or ""),
        }
        return Outcome("rejected", info=info)
    return None


_HANDLERS: dict[str, Any] = {
    PEEK: Management._peek,
    RENEW: Management._renew,
    RENEW_SESSION: Management._renew_session,
    DISPOSITION: Management._dispose,
    GET_STATE: Management._get_state,
    LIST_SESSIONS: Management._list_sessions,
    SET_STATE: Management._set_state,
    SCHEDULE: Management._schedule,
    CANCEL: Management._cancel,
    RECEIVE_BY_SEQUENCE: Management._receive_by_sequence,
    ADD_RULE: Management._add_rule,
    REMOVE_RULE: Management._remove_rule,
    ENUMERATE_RULES: Management._enumerate_rules,
}


def _argument_error(message: Message, text: str) -> Message:
    return reply_to(message, BAD_REQUEST, text, error=ARGUMENT_ERROR)


def _lock_lost(message: Message) -> Message:
    return reply_to(message, LOCK_LOST, "The lock is lost.", error=LOCK_LOST_CONDITION)


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _items(value: Any) -> list[Any] | None:
    items = value.items if isinstance(value, Array) else value
    return items if isinstance(items, list) else None


def _ints(value: Any) -> list[int] | None:
    items = _items(value)
    if items is None or not all(_is_int(item) for item in items):
        return None
    return list(items)


def _raw_of(item: Any) -> bytes:
    """The encoded message inside one item of a schedule request."""
    if not isinstance(item, dict) or not isinstance(item.get("message"), bytes | bytearray):
        raise ValueError("A scheduled item has no message.")
    return bytes(item["message"])


def _uuids(value: Any) -> list[UUID] | None:
    """The lock tokens of a request, or None when the value is not a list of them."""
    items = _items(value)
    if items is None:
        return None
    tokens: list[UUID] = []
    for item in items:
        if isinstance(item, UUID):
            tokens.append(item)
        elif isinstance(item, str):
            try:
                tokens.append(UUID(item))
            except ValueError:
                return None
        else:
            return None
    return tokens


__all__ = [
    "CANCEL",
    "DISPOSITION",
    "Management",
    "PEEK",
    "RECEIVE_BY_SEQUENCE",
    "RENEW",
    "RENEW_SESSION",
    "SCHEDULE",
]
