"""Subscription rules that the other rule tests do not reach: a correlation filter may leave out its
properties, a message's time to live is read as a system property, an application property that
is not a plain value is read as its text, and a rule name must be 1 to 50 characters."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.bus.codec import Message, decode_message, encode_message
from app.cloud.bus.rules import RuleError, bag_of, checked, matches, set_rule
from app.models import CloudFeed

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def subscription(rules: dict[str, dict[str, Any]]) -> CloudFeed:
    return CloudFeed(
        cloud="azure-servicebus", scope="", name="t/Subscriptions/s", settings={"rules": rules}
    )


async def test_a_correlation_filter_without_properties_is_checked_on_its_fields_alone() -> None:
    stored = checked(
        {"filter": {"type": "correlation", "fields": {"Label": "order"}}, "action": None}
    )
    assert stored["filter"] == {
        "type": "correlation",
        "fields": {"Label": "order"},
        "properties": {},
    }

    rules = {"c": stored}
    raw = encode_message(Message(properties={"subject": "order"}, value="body"))
    assert await matches(cast(AsyncSession, None), subscription(rules), raw) == [raw]


async def test_a_time_to_live_in_the_header_is_read_as_the_timetolive_system_property() -> None:
    raw = encode_message(Message(header={"ttl": 5000}, value="body"))
    bag = bag_of(decode_message(raw), NOW)
    assert bag.system["timetolive"] == 5000


async def test_an_application_property_that_is_not_a_plain_value_is_read_as_its_text() -> None:
    bag = bag_of(Message(application={"Tags": [1, 2]}, value="body"), NOW)
    assert bag.user == {"tags": "[1, 2]"}


@pytest.mark.parametrize("name", ["", "x" * 51])
async def test_a_rule_name_outside_1_to_50_characters_is_refused_before_anything_is_written(
    name: str,
) -> None:
    with pytest.raises(RuleError):
        await set_rule(cast(AsyncSession, None), 1, name, {})
