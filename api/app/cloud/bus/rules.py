"""Subscription rules: the filter that decides which messages a subscription takes, and the action
that changes each copy.

A subscription keeps its rules in its settings under "rules", as plain dicts, so no table is
needed. Each rule that fits gives one copy of the message, after its action, and a message that
no rule fits is not taken by that subscription. A new subscription has one rule, "$Default", whose
filter is TRUE.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.bus.codec import Message, decode_message, restamp
from app.cloud.bus.filters import Bag, FilterError, FilterException, assign, parse, parse_action
from app.cloud.bus.filters import matches as filter_matches
from app.models import CloudFeed

__all__ = [
    "CORRELATION_FIELDS",
    "DEFAULT_RULE",
    "RULES",
    "RuleError",
    "all_rules",
    "bag_of",
    "checked",
    "default_rules",
    "drop_rule",
    "matches",
    "rule_of_feed",
    "set_rule",
]

DEFAULT_RULE = "$Default"
RULES = "rules"
MAX_NAME = 50
# A correlation filter's field, as the rule's XML names it, and the system name the bag keeps
# it under.
CORRELATION_FIELDS = {
    "CorrelationId": "correlationid",
    "MessageId": "messageid",
    "To": "to",
    "ReplyTo": "replyto",
    "Label": "label",
    "SessionId": "sessionid",
    "ReplyToSessionId": "replytosessionid",
    "ContentType": "contenttype",
}
# The system names a filter can read, and the AMQP property each one comes from.
TEXT_SYSTEM = {
    "messageid": "message-id",
    "correlationid": "correlation-id",
    "sessionid": "group-id",
    "replytosessionid": "reply-to-group-id",
    "replyto": "reply-to",
    "to": "to",
    "label": "subject",
    "contenttype": "content-type",
}
SCHEDULED = "x-opt-scheduled-enqueue-time"
SCALARS = (str, int, float, bool)


class RuleError(ValueError):
    """A rule the client sent that is not right. The text goes back to the client."""


def default_rules() -> dict[str, dict[str, Any]]:
    """The rules a new subscription starts with: one rule that takes everything."""
    return {DEFAULT_RULE: {"filter": {"type": "true"}, "action": None}}


def rules_of(feed: CloudFeed) -> dict[str, dict[str, Any]]:
    return dict((feed.settings or {}).get(RULES) or {})


def checked(description: Any) -> dict[str, Any]:
    """Checks a rule as the client described it, and returns it in the stored form.

    The description is a dict with `filter` and `action`. The filter is one of: {"type": "sql",
    "expression": text}, {"type": "correlation", "fields": {...}, "properties": {...}}, {"type":
    "true"} or {"type": "false"}. The action is None or {"type": "sql", "expression": text}.
    """
    if not isinstance(description, dict):
        raise RuleError("The rule is not a description.")
    flt = description.get("filter")
    if not isinstance(flt, dict):
        raise RuleError("The rule has no filter.")
    kind = flt.get("type")
    if kind in ("true", "false"):
        stored: dict[str, Any] = {"type": kind}
    elif kind == "sql":
        stored = {"type": "sql", "expression": _sql(flt.get("expression"), parse)}
    elif kind == "correlation":
        stored = {
            "type": "correlation",
            "fields": _fields(flt.get("fields")),
            "properties": _properties(flt.get("properties")),
        }
    else:
        raise RuleError("The filter type is not known.")
    return {"filter": stored, "action": _action(description.get("action"))}


def _sql(text: Any, check: Any) -> str:
    if not isinstance(text, str) or not text.strip():
        raise RuleError("The SQL text is missing.")
    try:
        check(text)
    except FilterError as error:
        raise RuleError(str(error)) from error
    return text


def _fields(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        key in CORRELATION_FIELDS and isinstance(item, str) for key, item in value.items()
    ):
        raise RuleError("A correlation filter has a field it does not know.")
    return dict(value)


def _properties(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        isinstance(name, str) and isinstance(item, SCALARS) for name, item in value.items()
    ):
        raise RuleError("A correlation property is not a name and a plain value.")
    return dict(value)


def _action(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("type") != "sql":
        raise RuleError("The action is not an SQL action.")
    return {"type": "sql", "expression": _sql(value.get("expression"), parse_action)}


def bag_of(message: Message, now: datetime) -> Bag:
    """What a filter reads from a message: its system properties, and its application ones."""
    system: dict[str, Any] = {}
    for key, field in TEXT_SYSTEM.items():
        value = message.properties.get(field)
        if value is not None:
            system[key] = value.decode(errors="replace") if isinstance(value, bytes) else str(value)
    if message.header.get("ttl") is not None:
        system["timetolive"] = int(message.header["ttl"])
    if message.annotations.get(SCHEDULED) is not None:
        system["scheduledenqueuetimeutc"] = int(message.annotations[SCHEDULED])
    system["enqueuedtimeutc"] = int(now.timestamp() * 1000)
    user = {str(name).lower(): _plain(value) for name, value in message.application.items()}
    return Bag(system=system, user=user)


def _plain(value: Any) -> Any:
    if isinstance(value, SCALARS + (bytes,)) or value is None:
        return value
    return str(value)


def fits(rule: dict[str, Any], bag: Bag) -> bool:
    flt = rule["filter"]
    kind = flt["type"]
    if kind == "true":
        return True
    if kind == "false":
        return False
    if kind == "correlation":
        return _correlated(flt, bag)
    return filter_matches(parse(flt["expression"]), bag)


def _correlated(flt: dict[str, Any], bag: Bag) -> bool:
    """A correlation filter fits when every field and property it names is equal."""
    for field, wanted in flt.get("fields", {}).items():
        if bag.system.get(CORRELATION_FIELDS[field]) != wanted:
            return False
    for name, wanted in flt.get("properties", {}).items():
        if bag.user.get(name.lower()) != wanted:
            return False
    return True


def changes_of(rule: dict[str, Any], bag: Bag, names: dict[str, str]) -> dict[str, Any]:
    """The application properties an action sets, under the names the message already has."""
    action = rule.get("action")
    if not action:
        return {}
    assigned = assign(parse_action(action["expression"]), bag)
    return {names.get(name.lower(), name): value for name, value in assigned}


async def matches(session: AsyncSession, subscription: CloudFeed, raw: bytes) -> list[bytes]:
    """The copies of a message that a subscription takes: one for each rule that fits, after its
    action. A rule whose filter reads a missing system property does not fit.

    This is the matcher the sender calls for each subscription of a topic. The session is not
    needed, because the rules are in the subscription row the sender already has.
    """
    del session
    message = decode_message(raw)
    bag = bag_of(message, datetime.now(UTC))
    names = {str(name).lower(): str(name) for name in message.application}
    copies: list[bytes] = []
    for rule in rules_of(subscription).values():
        try:
            if not fits(rule, bag):
                continue
            changes = changes_of(rule, bag, names)
        except FilterException:
            continue
        copies.append(restamp(raw, application=changes) if changes else raw)
    return copies


async def _locked(session: AsyncSession, feed_id: int) -> CloudFeed:
    found = await session.execute(
        select(CloudFeed).where(CloudFeed.id == feed_id).with_for_update()
    )
    return found.scalar_one()


async def rule_of_feed(session: AsyncSession, feed_id: int, name: str) -> dict[str, Any] | None:
    feed = await session.get(CloudFeed, feed_id)
    return None if feed is None else rules_of(feed).get(name)


async def all_rules(session: AsyncSession, feed_id: int) -> dict[str, dict[str, Any]]:
    feed = await session.get(CloudFeed, feed_id)
    return {} if feed is None else rules_of(feed)


async def set_rule(session: AsyncSession, feed_id: int, name: str, stored: dict[str, Any]) -> None:
    """Puts a checked rule under its name, replacing any rule of that name."""
    if not name or len(name) > MAX_NAME:
        raise RuleError("A rule name is 1 to 50 characters.")
    feed = await _locked(session, feed_id)
    feed.settings = {**(feed.settings or {}), RULES: {**rules_of(feed), name: stored}}


async def drop_rule(session: AsyncSession, feed_id: int, name: str) -> bool:
    """Removes a rule. False when there is no rule of that name."""
    feed = await _locked(session, feed_id)
    rules = rules_of(feed)
    if name not in rules:
        return False
    del rules[name]
    feed.settings = {**(feed.settings or {}), RULES: rules}
    return True
