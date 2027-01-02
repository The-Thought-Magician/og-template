"""SNS topics: CreateTopic, DeleteTopic, ListTopics, the topic attributes and the tags of a topic.

A topic is one row of cloud_topics. Its attributes and tags are kept in its settings, and a
FIFO topic is one whose name ends in .fifo.
"""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.topics import amazon_policy, amazon_refused
from app.cloud.topics.amazon_common import (
    CLOUD,
    PAGE,
    TOPIC_NAME,
    Ask,
    check,
    invalid,
    listing,
    mapping,
    not_found,
    optional,
    required,
    topic_arn,
    topic_name,
    visible,
)
from app.models import CloudSubscription, CloudTopic

DEFAULT_SIZE = 262144
TOPIC_NAMES = (
    "DisplayName",
    "DeliveryPolicy",
    "MaximumMessageSize",
    "TracingConfig",
    "ContentBasedDeduplication",
    "FifoThroughputScope",
)
FIFO_ONLY = ("ContentBasedDeduplication", "FifoThroughputScope")
TAG_KEY_MAX = 128
TAG_VALUE_MAX = 256


def fifo(name: str) -> bool:
    return name.endswith(".fifo")


def _attribute_name(name: str, fifo_topic: bool) -> None:
    if name in amazon_refused.TOPIC:
        raise invalid(amazon_refused.TOPIC[name])
    if name not in TOPIC_NAMES:
        raise invalid(f"{name} is not a topic attribute.")
    if name in FIFO_ONLY and not fifo_topic:
        raise invalid(f"{name} is for FIFO topics.")


def _topic_value(name: str, value: str) -> str:
    """The value of a topic attribute, checked. It is stored as text, as SNS returns it."""
    if name == "DisplayName":
        if len(value) > 100:
            raise invalid("DisplayName is at most 100 characters.")
        return value
    if name == "DeliveryPolicy":
        return amazon_policy.delivery_policy(value)
    if name == "MaximumMessageSize":
        if not value.isdigit() or not 1024 <= int(value) <= 1048576:
            raise invalid("MaximumMessageSize is a number from 1024 to 1048576.")
        return str(int(value))
    if name == "TracingConfig":
        if value != "PassThrough":
            raise invalid(amazon_refused.XRAY)
        return value
    if name == "ContentBasedDeduplication":
        if value not in ("true", "false"):
            raise invalid("ContentBasedDeduplication is true or false.")
        return value
    if value not in ("Topic", "MessageGroup"):
        raise invalid("FifoThroughputScope is Topic or MessageGroup.")
    return value


def topic_value(name: str, value: str, fifo_topic: bool) -> str:
    _attribute_name(name, fifo_topic)
    return _topic_value(name, value)


def _tags(items: list[Any]) -> dict[str, str]:
    found: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("Key"), str):
            raise invalid("A tag needs a Key and a Value.")
        value = item.get("Value")
        if not isinstance(value, str):
            raise invalid("A tag needs a Key and a Value.")
        if not 1 <= len(item["Key"]) <= TAG_KEY_MAX or len(value) > TAG_VALUE_MAX:
            raise invalid("A tag key is 1 to 128 characters, and a value is at most 256.")
        found[item["Key"]] = value
    return found


async def find_topic(session: AsyncSession, name: str, *, lock: bool = False) -> CloudTopic | None:
    query = select(CloudTopic).where(
        CloudTopic.cloud == CLOUD, CloudTopic.scope == "", CloudTopic.name == name
    )
    return await session.scalar(query.with_for_update() if lock else query)


async def topic_of(ask: Ask, arn: str, *, lock: bool = False) -> CloudTopic:
    """The topic of an ARN, which the key must be allowed to use."""
    name = topic_name(ask.settings, arn)
    check(ask.caller, name)
    topic = await find_topic(ask.session, name, lock=lock)
    if topic is None:
        raise not_found("topic")
    return topic


async def _resource(ask: Ask, arn: str, *, lock: bool = False) -> CloudTopic:
    """The topic a tag call names. A missing one is ResourceNotFound, as SNS answers tags."""
    if len(arn) > 1011:
        raise invalid("ResourceArn is at most 1011 characters.")
    try:
        return await topic_of(ask, arn, lock=lock)
    except Refused as refused:
        if refused.code == "NotFound":
            raise Refused("ResourceNotFound", "The resource does not exist.", 404) from None
        raise


async def _counts(session: AsyncSession, topic: CloudTopic) -> dict[str, int]:
    counted = await session.execute(
        select(CloudSubscription.state, func.count())
        .where(CloudSubscription.topic_id == topic.id)
        .group_by(CloudSubscription.state)
    )
    totals = {state: count for state, count in counted.all()}
    return {
        "SubscriptionsConfirmed": totals.get("active", 0),
        "SubscriptionsPending": totals.get("pending", 0),
    }


async def _view(ask: Ask, topic: CloudTopic) -> dict[str, str]:
    stored: dict[str, str] = topic.settings.get("attributes", {})
    view: dict[str, str] = {
        "TopicArn": topic_arn(ask.settings, topic.name),
        "Owner": ask.settings.cloud_account_id,
        "DisplayName": stored.get("DisplayName", ""),
        "MaximumMessageSize": stored.get("MaximumMessageSize", str(DEFAULT_SIZE)),
        "TracingConfig": "PassThrough",
        "SubscriptionsDeleted": "0",
    }
    for key, count in (await _counts(ask.session, topic)).items():
        view[key] = str(count)
    if "DeliveryPolicy" in stored:
        view["DeliveryPolicy"] = stored["DeliveryPolicy"]
    if fifo(topic.name):
        view["FifoTopic"] = "true"
        view["ContentBasedDeduplication"] = stored.get("ContentBasedDeduplication", "false")
        view["FifoThroughputScope"] = stored.get("FifoThroughputScope", "Topic")
    return view


async def create_topic(ask: Ask) -> dict[str, Any]:
    name = required(ask.params, "Name")
    if not TOPIC_NAME.fullmatch(name):
        raise invalid("Topic names are 1 to 256 letters, digits, _ and -; FIFO ones end in .fifo.")
    check(ask.caller, name)
    if "DataProtectionPolicy" in ask.params:
        raise invalid(amazon_refused.DATA)
    attributes: dict[str, str] = {}
    for key, value in mapping(ask.params, "Attributes").items():
        if not isinstance(value, str):
            raise invalid(f"{key} must be text.")
        attributes[key] = topic_value(key, value, fifo(name))
    tags = _tags(listing(ask.params, "Tags"))
    arn = topic_arn(ask.settings, name)
    existing = await find_topic(ask.session, name)
    if existing is not None:
        # Asking again for the same topic is fine; other attributes are not.
        stored = existing.settings.get("attributes", {})
        if any(stored.get(key) != value for key, value in attributes.items()):
            raise invalid("The topic already exists with other attributes.")
        return {"TopicArn": arn}
    settings = {"attributes": attributes, "tags": tags}
    ask.session.add(CloudTopic(cloud=CLOUD, scope="", name=name, settings=settings))
    return {"TopicArn": arn}


async def delete_topic(ask: Ask) -> None:
    name = topic_name(ask.settings, required(ask.params, "TopicArn"))
    check(ask.caller, name)
    topic = await find_topic(ask.session, name)
    if topic is not None:
        await ask.session.delete(topic)
    return None


async def list_topics(ask: Ask) -> dict[str, Any]:
    after = optional(ask.params, "NextToken") or ""
    query = (
        select(CloudTopic.name)
        .where(
            CloudTopic.cloud == CLOUD,
            CloudTopic.scope == "",
            CloudTopic.name > after,
            visible(ask.caller, CloudTopic.name),
        )
        .order_by(CloudTopic.name)
        .limit(PAGE + 1)
    )
    names = list((await ask.session.scalars(query)).all())
    more = len(names) > PAGE
    names = names[:PAGE]
    result: dict[str, Any] = {
        "Topics": [{"TopicArn": topic_arn(ask.settings, name)} for name in names]
    }
    if more:
        result["NextToken"] = names[-1]
    return result


async def get_topic_attributes(ask: Ask) -> dict[str, Any]:
    topic = await topic_of(ask, required(ask.params, "TopicArn"))
    return {"Attributes": await _view(ask, topic)}


async def set_topic_attributes(ask: Ask) -> None:
    topic = await topic_of(ask, required(ask.params, "TopicArn"), lock=True)
    name = required(ask.params, "AttributeName")
    value = optional(ask.params, "AttributeValue") or ""
    _attribute_name(name, fifo(topic.name))
    stored = dict(topic.settings.get("attributes", {}))
    if value:
        stored[name] = _topic_value(name, value)
    else:
        stored.pop(name, None)
    topic.settings = {**topic.settings, "attributes": stored}
    return None


async def tag_resource(ask: Ask) -> dict[str, Any]:
    topic = await _resource(ask, required(ask.params, "ResourceArn"), lock=True)
    tags = _tags(listing(ask.params, "Tags"))
    topic.settings = {**topic.settings, "tags": {**topic.settings.get("tags", {}), **tags}}
    # An empty result: the official model wraps this answer in TagResourceResult.
    return {}


async def untag_resource(ask: Ask) -> dict[str, Any]:
    topic = await _resource(ask, required(ask.params, "ResourceArn"), lock=True)
    keys = listing(ask.params, "TagKeys")
    if not all(isinstance(key, str) for key in keys):
        raise invalid("TagKeys is a list of text.")
    current = dict(topic.settings.get("tags", {}))
    for key in keys:
        current.pop(key, None)
    topic.settings = {**topic.settings, "tags": current}
    # An empty result: the official model wraps this answer in UntagResourceResult.
    return {}


async def list_tags_for_resource(ask: Ask) -> dict[str, Any]:
    topic = await _resource(ask, required(ask.params, "ResourceArn"))
    tags = topic.settings.get("tags", {})
    return {"Tags": [{"Key": key, "Value": value} for key, value in tags.items()]}
