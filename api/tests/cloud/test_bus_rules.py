"""Subscription rules: checking them, reading a message for them, and the copies they give. No
database is used: a subscription is a feed row that the test makes in memory."""

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.bus.codec import Message, decode_message, encode_message
from app.cloud.bus.rules import RuleError, bag_of, checked, default_rules, matches
from app.models import CloudFeed


def encoded(**parts: Any) -> bytes:
    message = Message(
        properties=parts.get("properties", {}),
        application=parts.get("application", {}),
        annotations=parts.get("annotations", {}),
        value="body",
    )
    return encode_message(message)


def subscription(rules: dict[str, Any] | None = None) -> CloudFeed:
    wanted = default_rules() if rules is None else rules
    return CloudFeed(
        cloud="azure-servicebus", scope="", name="t/Subscriptions/s", settings={"rules": wanted}
    )


def no_session() -> AsyncSession:
    return cast(AsyncSession, None)


async def copies(rules: dict[str, Any], raw: bytes) -> list[bytes]:
    return await matches(no_session(), subscription(rules), raw)


async def test_the_default_rule_takes_every_message_as_it_was_sent() -> None:
    raw = encoded(application={"size": 3})
    assert await matches(no_session(), subscription(), raw) == [raw]


async def test_a_rule_that_does_not_fit_gives_no_copy() -> None:
    rules = {"big": {"filter": {"type": "sql", "expression": "size > 10"}, "action": None}}
    assert await copies(rules, encoded(application={"size": 3})) == []


async def test_each_rule_that_fits_gives_its_own_copy() -> None:
    rules = {
        "a": {"filter": {"type": "true"}, "action": None},
        "b": {"filter": {"type": "sql", "expression": "size = 3"}, "action": None},
        "c": {"filter": {"type": "false"}, "action": None},
    }
    raw = encoded(application={"size": 3})
    assert await copies(rules, raw) == [raw, raw]


async def test_the_action_changes_the_copy_and_keeps_the_body() -> None:
    rules = {
        "halve": {
            "filter": {"type": "true"},
            "action": {"type": "sql", "expression": "SET Size = size / 2"},
        }
    }
    raw = encoded(application={"Size": 8})
    [copy] = await copies(rules, raw)
    decoded = decode_message(copy)
    assert decoded.application == {"Size": 4}
    assert decoded.value == "body"


async def test_a_filter_that_reads_a_missing_system_property_does_not_fit() -> None:
    rules = {"label": {"filter": {"type": "sql", "expression": "sys.Label = 'x'"}, "action": None}}
    assert await copies(rules, encoded()) == []
    assert await copies(rules, encoded(properties={"subject": "x"})) != []


async def test_a_correlation_filter_needs_every_field_and_property() -> None:
    rules = {
        "c": {
            "filter": {
                "type": "correlation",
                "fields": {"Label": "order"},
                "properties": {"region": "eu"},
            },
            "action": None,
        }
    }
    assert (
        await copies(rules, encoded(properties={"subject": "order"}, application={"region": "eu"}))
        != []
    )
    assert (
        await copies(rules, encoded(properties={"subject": "order"}, application={"region": "us"}))
        == []
    )
    assert await copies(rules, encoded(application={"region": "eu"})) == []


def test_a_rule_is_checked_in_its_stored_form() -> None:
    assert checked({"filter": {"type": "true"}}) == {"filter": {"type": "true"}, "action": None}
    assert checked({"filter": {"type": "false"}}) == {"filter": {"type": "false"}, "action": None}
    stored = checked(
        {
            "filter": {"type": "sql", "expression": "a = 1"},
            "action": {"type": "sql", "expression": "SET a = 2"},
        }
    )
    assert stored == {
        "filter": {"type": "sql", "expression": "a = 1"},
        "action": {"type": "sql", "expression": "SET a = 2"},
    }
    correlated = checked(
        {"filter": {"type": "correlation", "fields": {"To": "x"}, "properties": {"k": 1}}}
    )
    assert correlated["filter"] == {
        "type": "correlation",
        "fields": {"To": "x"},
        "properties": {"k": 1},
    }


@pytest.mark.parametrize(
    "description",
    [
        "not a dict",
        {},
        {"filter": {"type": "sql", "expression": "size >"}},
        {"filter": {"type": "sql", "expression": ""}},
        {"filter": {"type": "sql"}},
        {"filter": {"type": "other"}},
        {"filter": {"type": "correlation", "fields": {"Nope": "x"}}},
        {"filter": {"type": "correlation", "fields": {"To": 1}}},
        {"filter": {"type": "correlation", "properties": {"k": [1]}}},
        {"filter": {"type": "true"}, "action": {"type": "other"}},
        {"filter": {"type": "true"}, "action": {"type": "sql", "expression": "x = 1"}},
    ],
)
def test_a_rule_that_is_not_right_is_refused(description: Any) -> None:
    with pytest.raises(RuleError):
        checked(description)


def test_the_bag_reads_the_system_and_the_application_properties() -> None:
    from datetime import UTC, datetime

    raw = encoded(
        properties={"subject": "order", "message-id": "m-1", "correlation-id": b"c-1"},
        application={"Region": "eu"},
        annotations={"x-opt-scheduled-enqueue-time": 5},
    )
    bag = bag_of(decode_message(raw), datetime(2027, 1, 1, tzinfo=UTC))
    assert bag.system["label"] == "order"
    assert bag.system["messageid"] == "m-1"
    assert bag.system["correlationid"] == "c-1"
    assert bag.system["scheduledenqueuetimeutc"] == 5
    assert bag.user == {"region": "eu"}


def test_the_default_rule_is_a_true_filter() -> None:
    assert default_rules() == {"$Default": {"filter": {"type": "true"}, "action": None}}
