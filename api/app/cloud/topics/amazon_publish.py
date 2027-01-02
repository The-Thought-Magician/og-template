"""SNS publishing: Publish and PublishBatch.

A message goes to every active subscription of its topic. An SQS subscription gets it through
messages.put, in the same transaction, so the queue's own rules (dedup, size, groups) apply. An
http, https or email subscription gets it as a push, which the background sender delivers with
the retries of its delivery policy. A push that fails for good goes to the subscription's dead
letter queue, through the hook at the bottom of this file.
"""

import base64
import hashlib
import json
import logging
import re
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import messages, queues
from app.cloud.call import Refused
from app.cloud.errors import CloudError
from app.cloud.messages import Prepared
from app.cloud.topics import amazon_notice, amazon_policy, amazon_refused, push
from app.cloud.topics.amazon_common import (
    CLOUD,
    Ask,
    invalid,
    json_object,
    listing,
    mapping,
    optional,
    required,
    stamp,
    subscription_arn,
    topic_arn,
)
from app.cloud.topics.amazon_topics import DEFAULT_SIZE, fifo, topic_of
from app.config import Settings
from app.models import CloudPush, CloudSubscription, CloudTopic

log = logging.getLogger("app.cloud")
SENDER = "sns"
BATCH_MAX = 10
ATTRIBUTES_MAX = 10
ATTRIBUTE_NAME = re.compile(r"(?!(?:AWS|Amazon)\.)[A-Za-z0-9_.-]{1,256}")
ATTRIBUTE_TYPES = ("String", "String.Array", "Number", "Binary")
BATCH_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# The punctuation SNS allows in a group or deduplication id, as its Developer Guide lists it.
TOKEN = re.compile(r"[A-Za-z0-9!-/:-@\[-`{-~]{1,128}")


@dataclass(frozen=True)
class Message:
    """A message as it is accepted: its id, its text, and what each protocol gets of it."""

    id: str
    text: str
    subject: str | None
    # The text for each protocol, when MessageStructure is json; `default` is for the rest.
    structure: dict[str, str] | None
    # SQS's shape: DataType and StringValue or BinaryValue.
    attributes: dict[str, dict[str, str]]
    group: str | None
    dedup: str | None
    size: int

    def for_protocol(self, protocol: str) -> str:
        if self.structure is None:
            return self.text
        return self.structure.get(protocol, self.structure["default"])


def _refuse_targets(params: dict[str, Any]) -> None:
    if "PhoneNumber" in params:
        raise invalid(amazon_refused.SMS)
    if "TargetArn" in params:
        raise invalid(amazon_refused.MOBILE)


def _structure(params: dict[str, Any], text: str) -> dict[str, str] | None:
    kind = optional(params, "MessageStructure")
    if kind is None:
        return None
    if kind != "json":
        raise invalid("MessageStructure is json, or it is not sent.")
    found = json_object(text, "Message")
    default = found.get("default")
    if not isinstance(default, str) or not default:
        raise invalid("A JSON message needs a default text.")
    if not all(isinstance(value, str) for value in found.values()):
        raise invalid("Each protocol of a JSON message is text.")
    return {key: str(value) for key, value in found.items()}


def _token(params: dict[str, Any], name: str) -> str | None:
    value = optional(params, name)
    if value is not None and not TOKEN.fullmatch(value):
        raise invalid(f"{name} is 1 to 128 letters, digits and punctuation.")
    return value


def _payload(name: str, data_type: str, value: str) -> bytes:
    """What an attribute's value is, as bytes, after its type is checked."""
    if data_type == "Binary":
        try:
            return base64.b64decode(value, validate=True)
        except ValueError:
            raise invalid(f"The attribute {name} is not base64.") from None
    if data_type == "Number":
        try:
            float(value)
        except ValueError:
            raise invalid(f"The attribute {name} is not a number.") from None
    if data_type == "String.Array":
        try:
            data: object = json.loads(value)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, list):
            raise invalid(f"The attribute {name} is a JSON list of texts.")
    return value.encode()


def _attributes(given: dict[str, Any]) -> tuple[dict[str, dict[str, str]], int]:
    """The message attributes in SQS's shape, and their size in bytes."""
    if len(given) > ATTRIBUTES_MAX:
        raise invalid(f"A message has at most {ATTRIBUTES_MAX} attributes.")
    found: dict[str, dict[str, str]] = {}
    size = 0
    for name, entry in given.items():
        if not ATTRIBUTE_NAME.fullmatch(name):
            raise invalid(f"{name} is not a message attribute name.")
        if not isinstance(entry, dict) or entry.get("DataType") not in ATTRIBUTE_TYPES:
            raise invalid(f"The attribute {name} is String, String.Array, Number or Binary.")
        data_type: str = entry["DataType"]
        field = "BinaryValue" if data_type == "Binary" else "StringValue"
        value = entry.get(field)
        if not isinstance(value, str) or not value:
            raise invalid(f"The attribute {name} needs a {field}.")
        size += len(name.encode()) + len(data_type) + len(_payload(name, data_type, value))
        found[name] = {"DataType": data_type, field: value}
    return found, size


def _limit(topic: CloudTopic) -> int:
    return int(topic.settings.get("attributes", {}).get("MaximumMessageSize", DEFAULT_SIZE))


def _settle(message: Message, topic: CloudTopic) -> Message:
    """Fills in the FIFO rules: a group, and a deduplication id (the text's SHA-256 when the topic
    is content based). A standard topic takes no group or deduplication id."""
    if not fifo(topic.name):
        if message.dedup is not None:
            raise invalid("MessageDeduplicationId is for FIFO topics.")
        return replace(message, group=None)
    if message.group is None:
        raise invalid("MessageGroupId is required for FIFO topics.")
    if message.dedup is not None:
        return message
    if topic.settings.get("attributes", {}).get("ContentBasedDeduplication") != "true":
        raise invalid("MessageDeduplicationId is required unless ContentBasedDeduplication is on.")
    return replace(message, dedup=hashlib.sha256(message.text.encode()).hexdigest())


def prepare(params: dict[str, Any], topic: CloudTopic) -> Message:
    """A message as the request gives it, checked against its topic."""
    text = required(params, "Message")
    subject = optional(params, "Subject")
    if subject is not None and (len(subject) > 100 or CONTROL.search(subject)):
        raise invalid("Subject is under 100 characters, with no line breaks or control characters.")
    attributes, attribute_size = _attributes(mapping(params, "MessageAttributes"))
    size = len(text.encode()) + attribute_size
    limit = _limit(topic)
    if size > limit:
        raise invalid(f"The message and its attributes are larger than {limit} bytes.")
    message = Message(
        id=str(uuid4()),
        text=text,
        subject=subject,
        structure=_structure(params, text),
        attributes=attributes,
        group=_token(params, "MessageGroupId"),
        dedup=_token(params, "MessageDeduplicationId"),
        size=size,
    )
    return _settle(message, topic)


def _wanted(cfg: dict[str, Any], protocol: str, message: Message) -> bool:
    """Whether the subscription's filter policy lets the message through."""
    raw = cfg.get("filter")
    if raw is None:
        return True
    policy = json_object(raw, "FilterPolicy")
    if cfg.get("scope") == "MessageBody":
        node = amazon_policy.body_node(message.for_protocol(protocol))
        return node is not None and amazon_policy.matches(policy, node)
    return amazon_policy.matches(policy, amazon_policy.attribute_node(message.attributes))


def _envelope_attributes(attributes: dict[str, dict[str, str]]) -> dict[str, Any]:
    return {
        name: {"Type": entry["DataType"], "Value": _value_of(entry)}
        for name, entry in attributes.items()
    }


def _value_of(entry: dict[str, str]) -> str:
    return entry.get("StringValue") or entry.get("BinaryValue") or ""


async def _envelope(
    session: AsyncSession,
    settings: Settings,
    topic: CloudTopic,
    sub: CloudSubscription,
    message: Message,
    protocol: str,
    now: datetime,
) -> dict[str, Any]:
    sub_arn = subscription_arn(settings, topic.name, sub.id)
    return await amazon_notice.notification(
        session,
        settings,
        topic_arn=topic_arn(settings, topic.name),
        message_id=message.id,
        timestamp=stamp(now),
        subject=message.subject,
        message=message.for_protocol(protocol),
        attributes=_envelope_attributes(message.attributes),
        unsubscribe=amazon_notice.link(settings, "Unsubscribe", SubscriptionArn=sub_arn),
    )


def _attribute_size(attributes: dict[str, dict[str, str]]) -> int:
    return sum(
        len(name.encode()) + len(entry["DataType"]) + len(_value_of(entry).encode())
        for name, entry in attributes.items()
    )


async def _to_queue(
    session: AsyncSession,
    settings: Settings,
    topic: CloudTopic,
    sub: CloudSubscription,
    message: Message,
    now: datetime,
) -> str | None:
    """Puts the message into the subscribed queue. Returns the queue's sequence number, if any."""
    name = queues.name_in_arn(settings, sub.endpoint)
    queue = None if name is None else await queues.by_name(session, name)
    if queue is None:
        log.info("topic message not sent: the subscribed queue is gone")
        return None
    if sub.settings.get("raw"):
        body, attributes = message.for_protocol("sqs"), message.attributes
    else:
        envelope = await _envelope(session, settings, topic, sub, message, "sqs", now)
        body, attributes = json.dumps(envelope), {}
    fifo_queue = queues.is_fifo(queue)
    prepared = Prepared(
        body=body,
        attributes=attributes,
        system_attributes={},
        delay=None,
        group=message.group if fifo_queue else None,
        dedup=message.dedup if fifo_queue else None,
        size=len(body.encode()) + _attribute_size(attributes),
    )
    answer = await messages.put(session, queue, prepared, sender=SENDER, now=now)
    return answer.get("SequenceNumber")


def _dead_letter(settings: Settings, raw: Any) -> str | None:
    """The name of the dead letter queue a RedrivePolicy names, if any."""
    if not isinstance(raw, str):
        return None
    target = json_object(raw, "RedrivePolicy").get("deadLetterTargetArn")
    return queues.name_in_arn(settings, target) if isinstance(target, str) else None


async def _to_push(
    session: AsyncSession,
    settings: Settings,
    topic: CloudTopic,
    sub: CloudSubscription,
    message: Message,
    now: datetime,
) -> None:
    """Waits a push to the subscriber. The background sender does the rest."""
    policy: str | None = sub.settings.get("delivery") or topic.settings.get("attributes", {}).get(
        "DeliveryPolicy"
    )
    retry = amazon_policy.retry_of(policy)
    if sub.protocol == "email":
        body = message.for_protocol("email")
        subject = message.subject or "Notification"
        request: dict[str, Any] = {"email": sub.endpoint, "subject": subject}
    elif sub.protocol == "email-json":
        envelope = await _envelope(session, settings, topic, sub, message, "email-json", now)
        body = json.dumps(envelope)
        request = {"email": sub.endpoint, "subject": message.subject or "Notification"}
    else:
        if sub.settings.get("raw"):
            body = message.for_protocol(sub.protocol)
        else:
            envelope = await _envelope(session, settings, topic, sub, message, sub.protocol, now)
            body = json.dumps(envelope)
        headers = amazon_notice.headers(
            "Notification",
            message.id,
            topic_arn(settings, topic.name),
            subscription_arn(settings, topic.name, sub.id),
            amazon_policy.content_type(policy),
        )
        request = {"method": "POST", "url": sub.endpoint, "headers": headers}
        dead = _dead_letter(settings, sub.settings.get("redrive"))
        if dead is not None:
            request["dead_letter"] = dead
    await push.enqueue(
        session,
        cloud=CLOUD,
        request=request,
        body=body.encode(),
        retry=retry,
        answers=amazon_policy.ANSWERS,
        settings=settings,
        now=now,
        subscription_id=sub.id,
    )


async def _deliver(
    session: AsyncSession,
    settings: Settings,
    topic: CloudTopic,
    sub: CloudSubscription,
    message: Message,
    now: datetime,
) -> str | None:
    if not _wanted(sub.settings, sub.protocol, message):
        return None
    if sub.protocol == "sqs":
        return await _to_queue(session, settings, topic, sub, message, now)
    await _to_push(session, settings, topic, sub, message, now)
    return None


async def fan_out(
    session: AsyncSession, settings: Settings, topic: CloudTopic, message: Message, now: datetime
) -> str | None:
    """Sends the message to every active subscription. One that cannot take it is skipped, so
    the others still get it. Returns the first queue's sequence number, for a FIFO topic."""
    subs = await session.scalars(
        select(CloudSubscription)
        .where(CloudSubscription.topic_id == topic.id, CloudSubscription.state == "active")
        .order_by(CloudSubscription.id)
    )
    sequence: str | None = None
    for sub in list(subs):
        try:
            found = await _deliver(session, settings, topic, sub, message, now)
        except (push.PushRefused, CloudError) as error:
            log.info("topic message not sent to one subscriber: %s", type(error).__name__)
            continue
        sequence = sequence or found
    return sequence


def _published(topic: CloudTopic, message: Message, sequence: str | None) -> dict[str, str]:
    result = {"MessageId": message.id}
    if fifo(topic.name):
        result["SequenceNumber"] = sequence or "0"
    return result


async def publish(ask: Ask) -> dict[str, Any]:
    _refuse_targets(ask.params)
    topic = await topic_of(ask, required(ask.params, "TopicArn"))
    message = prepare(ask.params, topic)
    sequence = await fan_out(ask.session, ask.settings, topic, message, ask.now)
    return _published(topic, message, sequence)


def _check_batch(entries: list[Any]) -> None:
    if not entries:
        raise Refused("EmptyBatchRequest", "The batch has no entries.", 400)
    if len(entries) > BATCH_MAX:
        raise Refused("TooManyEntriesInBatchRequest", "A batch has at most 10 entries.", 400)
    ids: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise invalid("Each batch entry is a map.")
        entry_id = entry.get("Id")
        if not isinstance(entry_id, str) or not BATCH_ID.fullmatch(entry_id):
            raise Refused(
                "InvalidBatchEntryId", "An entry Id is 1 to 80 letters, digits, _ or -.", 400
            )
        ids.append(entry_id)
    if len(set(ids)) != len(ids):
        raise Refused("BatchEntryIdsNotDistinct", "Two entries have the same Id.", 400)


async def publish_batch(ask: Ask) -> dict[str, Any]:
    topic = await topic_of(ask, required(ask.params, "TopicArn"))
    entries = listing(ask.params, "PublishBatchRequestEntries")
    _check_batch(entries)
    failed: list[dict[str, Any]] = []
    ready: list[tuple[str, Message]] = []
    for entry in entries:
        entry_id: str = entry["Id"]
        try:
            ready.append((entry_id, prepare(entry, topic)))
        except Refused as refused:
            failed.append(
                {
                    "Id": entry_id,
                    "Code": refused.code,
                    "Message": refused.message,
                    "SenderFault": True,
                }
            )
    if sum(message.size for _, message in ready) > _limit(topic):
        raise Refused("BatchRequestTooLong", "The batch is larger than the topic allows.", 400)
    successful: list[dict[str, Any]] = []
    for entry_id, message in ready:
        sequence = await fan_out(ask.session, ask.settings, topic, message, ask.now)
        successful.append({"Id": entry_id, **_published(topic, message, sequence)})
    return {"Successful": successful, "Failed": failed}


async def dead_letter(session: AsyncSession, row: CloudPush, now: datetime) -> None:
    """Moves a push that failed for good into its subscription's dead letter queue, if it has
    one. A FIFO queue is not used here: only standard topics have push subscribers."""
    name = row.request.get("dead_letter")
    if not isinstance(name, str):
        return
    queue = await queues.by_name(session, name)
    if queue is None or queues.is_fifo(queue):
        log.info("push has no usable dead letter queue")
        return
    prepared = Prepared(
        body=row.body.decode(),
        attributes={},
        system_attributes={},
        delay=None,
        group=None,
        dedup=None,
        size=len(row.body),
    )
    try:
        await messages.put(session, queue, prepared, sender=SENDER, now=now)
    except CloudError:
        log.info("push could not be put in its dead letter queue")


push.DEAD_HOOKS["amazon"] = dead_letter
