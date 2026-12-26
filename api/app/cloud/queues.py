"""Queues, their attributes and tags."""

import json
import re
from datetime import timedelta
from typing import Any, cast

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import params
from app.cloud.context import Context
from app.cloud.errors import CloudError, invalid
from app.cloud.params import Params
from app.config import Settings
from app.models import CloudDeletedQueue, CloudMessage, CloudQueue

NAME = re.compile(r"[A-Za-z0-9_-]{1,80}|[A-Za-z0-9_-]{1,75}\.fifo")
NUMBERS = {
    "VisibilityTimeout": (0, 43200, 30),
    "MaximumMessageSize": (1024, 1048576, 1048576),
    "MessageRetentionPeriod": (60, 1209600, 345600),
    "DelaySeconds": (0, 900, 0),
    "ReceiveMessageWaitTimeSeconds": (0, 20, 0),
}
CHOICES = {
    "DeduplicationScope": ("queue", "messageGroup"),
    "FifoThroughputLimit": ("perQueue", "perMessageGroupId"),
    "ContentBasedDeduplication": ("false", "true"),
}
# There is no IAM and no key service here, so these cannot be set. An empty value clears them.
MISSING = ("Policy", "KmsMasterKeyId", "KmsDataKeyReusePeriodSeconds")
# Every name the API reference has, for GetQueueAttributes.
KNOWN = (
    *NUMBERS,
    *CHOICES,
    *MISSING,
    "All",
    "FifoQueue",
    "RedrivePolicy",
    "RedriveAllowPolicy",
    "SqsManagedSseEnabled",
    "QueueArn",
    "CreatedTimestamp",
    "LastModifiedTimestamp",
    "ApproximateNumberOfMessages",
    "ApproximateNumberOfMessagesNotVisible",
    "ApproximateNumberOfMessagesDelayed",
)
# Amazon's waits after deleting and purging.
RECREATE_AFTER = timedelta(seconds=60)
PURGE_AGAIN_AFTER = timedelta(seconds=60)
MAX_TAGS = 50


def arn(settings: Settings, name: str) -> str:
    return f"arn:aws:sqs:{settings.cloud_region}:{settings.cloud_account_id}:{name}"


def name_in_arn(settings: Settings, value: str) -> str | None:
    """The queue's name, or None when the ARN is not one of this server's queues."""
    name = value.rpartition(":")[2]
    return name if value == arn(settings, name) and NAME.fullmatch(name) else None


def is_fifo(queue: CloudQueue) -> bool:
    return queue.name.endswith(".fifo")


def number_of(queue: CloudQueue, attribute: str) -> int:
    return int(queue.attributes.get(attribute, NUMBERS[attribute][2]))


def redrive_of(queue: CloudQueue) -> tuple[str, int] | None:
    """The dead letter queue's name and how often a message is received before it goes there."""
    policy = queue.attributes.get("RedrivePolicy")
    if policy is None:
        return None
    found = json.loads(policy)
    return found["deadLetterTargetArn"].rpartition(":")[2], int(found["maxReceiveCount"])


def url(context: Context, name: str) -> str:
    return f"{context.base_url}/{context.settings.cloud_account_id}/{name}"


def no_queue() -> CloudError:
    return CloudError("QueueDoesNotExist", "The specified queue does not exist.")


def allow(context: Context, name: str) -> None:
    if not context.caller.may_use_queue(name):
        raise CloudError("AccessDenied", f"This access key may not use the queue {name}.")


async def by_name(session: AsyncSession, name: str, *, lock: bool = False) -> CloudQueue | None:
    query = select(CloudQueue).where(CloudQueue.name == name)
    return await session.scalar(query.with_for_update() if lock else query)


async def find(context: Context, request: Params, *, lock: bool = False) -> CloudQueue:
    """The queue of the request's QueueUrl."""
    parts = params.text(request, "QueueUrl").rstrip("/").split("/")
    if len(parts) < 2 or parts[-2] != context.settings.cloud_account_id:
        raise no_queue()
    allow(context, parts[-1])
    queue = await by_name(context.session, parts[-1], lock=lock)
    if queue is None:
        raise no_queue()
    return queue


async def _json(value: str, attribute: str) -> dict[str, Any]:
    try:
        loaded: object = json.loads(value)
    except ValueError:
        loaded = None
    if not isinstance(loaded, dict):
        raise CloudError("InvalidAttributeValue", f"{attribute} must be a JSON object.")
    return cast("dict[str, Any]", loaded)


def _bad(attribute: str, why: str = "") -> CloudError:
    return CloudError(
        "InvalidAttributeValue", f"Invalid value for the parameter {attribute}. {why}"
    )


async def _check_redrive(context: Context, name: str, value: str) -> str:
    policy = await _json(value, "RedrivePolicy")
    target = policy.get("deadLetterTargetArn")
    target_name = name_in_arn(context.settings, target) if isinstance(target, str) else None
    try:
        receives = int(policy["maxReceiveCount"])
    except (KeyError, TypeError, ValueError):
        raise _bad("RedrivePolicy", "maxReceiveCount is a number.") from None
    if target_name is None or target_name == name or not 1 <= receives <= 1000:
        raise _bad("RedrivePolicy", "It names another queue and receives from 1 to 1000.")
    allow(context, target_name)
    dead = await by_name(context.session, target_name)
    if dead is None:
        raise _bad("RedrivePolicy", "The dead letter queue does not exist.")
    if is_fifo(dead) != name.endswith(".fifo"):
        raise _bad("RedrivePolicy", "A queue and its dead letter queue are of the same type.")
    allowed = json.loads(dead.attributes.get("RedriveAllowPolicy", "{}"))
    permission = allowed.get("redrivePermission", "allowAll")
    if permission == "denyAll" or (
        permission == "byQueue" and arn(context.settings, name) not in allowed["sourceQueueArns"]
    ):
        raise _bad("RedrivePolicy", "The dead letter queue does not allow this source queue.")
    return json.dumps({"deadLetterTargetArn": target, "maxReceiveCount": receives})


async def _check_allow_policy(context: Context, value: str) -> str:
    policy = await _json(value, "RedriveAllowPolicy")
    permission = policy.get("redrivePermission")
    sources: object = policy.get("sourceQueueArns")
    if permission == "byQueue":
        good = isinstance(sources, list) and 1 <= len(cast("list[object]", sources)) <= 10
    else:
        good = permission in ("allowAll", "denyAll") and sources is None
    if not good:
        raise _bad("RedriveAllowPolicy")
    return value


async def checked_attributes(
    context: Context, name: str, given: dict[str, str], current: dict[str, Any]
) -> dict[str, Any]:
    """The queue's attributes after `given` is applied to `current`."""
    result = dict(current)
    fifo = name.endswith(".fifo")
    for attribute, value in given.items():
        if attribute in NUMBERS:
            low, high, _ = NUMBERS[attribute]
            try:
                number = int(value)
            except ValueError:
                raise _bad(attribute) from None
            if not low <= number <= high:
                raise _bad(attribute, f"It is from {low} to {high}.")
            result[attribute] = str(number)
        elif attribute in CHOICES:
            if not fifo or value not in CHOICES[attribute]:
                raise _bad(attribute, "It is for FIFO queues.")
            result[attribute] = value
        elif attribute in ("RedrivePolicy", "RedriveAllowPolicy"):
            if not value:
                result.pop(attribute, None)
            elif attribute == "RedrivePolicy":
                result[attribute] = await _check_redrive(context, name, value)
            else:
                result[attribute] = await _check_allow_policy(context, value)
        elif attribute == "SqsManagedSseEnabled" and value.lower() == "false":
            continue
        elif attribute in (*MISSING, "SqsManagedSseEnabled"):
            if value:
                raise CloudError(
                    "InvalidAttributeName",
                    f"This server has no access policies or encryption keys: {attribute}.",
                )
        else:
            raise CloudError("InvalidAttributeName", f"Unknown Attribute {attribute}.")
    if (
        result.get("FifoThroughputLimit") == "perMessageGroupId"
        and result.get("DeduplicationScope") != "messageGroup"
    ):
        raise _bad("FifoThroughputLimit", "It needs DeduplicationScope messageGroup.")
    return result


def checked_tags(current: dict[str, Any], given: dict[str, str]) -> dict[str, Any]:
    tags = current | given
    for key, value in given.items():
        if not 1 <= len(key) <= 128 or len(value) > 256 or key.lower().startswith("aws:"):
            raise invalid("A tag key is 1 to 128 characters, its value at most 256, without aws:.")
        if "\0" in key + value:
            raise invalid("A tag cannot hold a NUL character.")
    if len(tags) > MAX_TAGS:
        raise invalid(f"A queue can have at most {MAX_TAGS} tags.")
    return tags


async def create_queue(context: Context, request: Params) -> dict[str, Any]:
    name = params.text(request, "QueueName")
    if not NAME.fullmatch(name):
        raise invalid("A queue name is up to 80 letters, digits, - and _, and .fifo for FIFO.")
    allow(context, name)
    given = params.text_map(request, "Attributes")
    fifo = given.pop("FifoQueue", None)
    if fifo not in (None, "true" if name.endswith(".fifo") else "false") or (
        fifo is None and name.endswith(".fifo")
    ):
        raise invalid("A FIFO queue has FifoQueue true and a name that ends in .fifo.")
    tags = checked_tags({}, params.text_map(request, "tags"))
    existing = await by_name(context.session, name)
    if existing is None:
        gone = await context.session.get(CloudDeletedQueue, name)
        if gone and context.now - gone.deleted_at < RECREATE_AFTER:
            raise CloudError(
                "QueueDeletedRecently",
                "You must wait 60 seconds after deleting a queue before you can create another "
                "with the same name.",
            )
        attributes = await checked_attributes(context, name, given, {})
        await context.session.execute(
            insert(CloudQueue)
            .values(name=name, attributes=attributes, tags=tags, created_at=context.now)
            .on_conflict_do_nothing()
        )
    else:
        wanted = await checked_attributes(context, name, given, existing.attributes)
        if any(_value(existing.attributes, a) != _value(wanted, a) for a in given):
            raise CloudError(
                "QueueNameExists", "A queue already exists with the same name and other attributes."
            )
    return {"QueueUrl": url(context, name)}


def _value(attributes: dict[str, Any], attribute: str) -> object:
    default = NUMBERS.get(attribute)
    if default:
        return attributes.get(attribute, str(default[2]))
    return attributes.get(attribute, CHOICES[attribute][0] if attribute in CHOICES else None)


async def delete_queue(context: Context, request: Params) -> dict[str, Any]:
    queue = await find(context, request, lock=True)
    await context.session.execute(
        insert(CloudDeletedQueue)
        .values(name=queue.name, deleted_at=context.now)
        .on_conflict_do_update(index_elements=["name"], set_={"deleted_at": context.now})
    )
    await context.session.delete(queue)
    return {}


def page(request: Params) -> tuple[int | None, str]:
    """MaxResults, and the name after which this page starts."""
    size = params.number(request, "MaxResults", 1, 1000, None)
    return size, params.optional_text(request, "NextToken") or ""


def paged(found: list[str], size: int | None) -> tuple[list[str], str | None]:
    if size is None or len(found) <= size:
        return found[: size or 1000], None
    return found[:size], found[size - 1]


async def list_queues(context: Context, request: Params) -> dict[str, Any]:
    size, after = page(request)
    prefix = params.optional_text(request, "QueueNamePrefix") or ""
    mine = context.caller.queue_prefix
    if mine is None:
        return {}
    names = await context.session.scalars(
        select(CloudQueue.name)
        .where(
            CloudQueue.name.startswith(prefix, autoescape=True),
            CloudQueue.name.startswith(mine, autoescape=True),
            CloudQueue.name > after,
        )
        .order_by(CloudQueue.name)
        .limit((size or 1000) + 1)
    )
    found, token = paged(list(names), size)
    answer: dict[str, Any] = {}
    if found:
        answer["QueueUrls"] = [url(context, name) for name in found]
    if token:
        answer["NextToken"] = token
    return answer


async def get_queue_url(context: Context, request: Params) -> dict[str, Any]:
    name = params.text(request, "QueueName")
    owner = params.optional_text(request, "QueueOwnerAWSAccountId")
    allow(context, name)
    if owner not in (None, context.settings.cloud_account_id):
        raise no_queue()
    if await by_name(context.session, name) is None:
        raise no_queue()
    return {"QueueUrl": url(context, name)}


async def _counts(context: Context, queue: CloudQueue) -> tuple[int, int, int]:
    """Messages that can be received, are in flight and are delayed."""
    visible = CloudMessage.visible_at <= context.now
    received = CloudMessage.receipt.is_not(None)
    kept = context.now - timedelta(seconds=number_of(queue, "MessageRetentionPeriod"))
    row = (
        await context.session.execute(
            select(
                func.count().filter(visible),
                func.count().filter(~visible, received),
                func.count().filter(~visible, ~received),
            ).where(CloudMessage.queue_id == queue.id, CloudMessage.sent_at > kept)
        )
    ).one()
    return row[0], row[1], row[2]


async def get_queue_attributes(context: Context, request: Params) -> dict[str, Any]:
    queue = await find(context, request)
    asked = params.texts(request, "AttributeNames")
    for name in asked:
        if name not in KNOWN:
            raise CloudError("InvalidAttributeName", f"Unknown Attribute {name}.")
    visible, in_flight, delayed = await _counts(context, queue)
    values = {name: str(number_of(queue, name)) for name in NUMBERS} | {
        "QueueArn": arn(context.settings, queue.name),
        "CreatedTimestamp": str(int(queue.created_at.timestamp())),
        "LastModifiedTimestamp": str(int(queue.modified_at.timestamp())),
        "ApproximateNumberOfMessages": str(visible),
        "ApproximateNumberOfMessagesNotVisible": str(in_flight),
        "ApproximateNumberOfMessagesDelayed": str(delayed),
        "SqsManagedSseEnabled": "false",
    }
    if is_fifo(queue):
        values |= {
            "FifoQueue": "true",
            "ContentBasedDeduplication": "false",
            "DeduplicationScope": "queue",
            "FifoThroughputLimit": "perQueue",
        }
    values |= queue.attributes
    if "All" not in asked:
        values = {name: value for name, value in values.items() if name in asked}
    return {"Attributes": values} if values else {}


async def set_queue_attributes(context: Context, request: Params) -> dict[str, Any]:
    queue = await find(context, request, lock=True)
    given = params.text_map(request, "Attributes")
    queue.attributes = await checked_attributes(context, queue.name, given, queue.attributes)
    queue.modified_at = context.now
    return {}


async def purge_queue(context: Context, request: Params) -> dict[str, Any]:
    queue = await find(context, request, lock=True)
    if queue.purged_at and context.now - queue.purged_at < PURGE_AGAIN_AFTER:
        raise CloudError(
            "PurgeQueueInProgress", f"Only one PurgeQueue on {queue.name} is allowed in 60 seconds."
        )
    queue.purged_at = context.now
    await context.session.execute(delete(CloudMessage).where(CloudMessage.queue_id == queue.id))
    return {}


async def tag_queue(context: Context, request: Params) -> dict[str, Any]:
    queue = await find(context, request, lock=True)
    queue.tags = checked_tags(queue.tags, params.text_map(request, "Tags"))
    return {}


async def untag_queue(context: Context, request: Params) -> dict[str, Any]:
    queue = await find(context, request, lock=True)
    keys = params.texts(request, "TagKeys")
    queue.tags = {key: value for key, value in queue.tags.items() if key not in keys}
    return {}


async def list_queue_tags(context: Context, request: Params) -> dict[str, Any]:
    queue = await find(context, request)
    return {"Tags": queue.tags} if queue.tags else {}


async def list_dead_letter_source_queues(context: Context, request: Params) -> dict[str, Any]:
    queue = await find(context, request)
    size, after = page(request)
    found = [name for name in await sources_of(context, queue.name) if name > after]
    found = [name for name in found if context.caller.may_use_queue(name)]
    found, token = paged(found, size)
    answer: dict[str, Any] = {"queueUrls": [url(context, name) for name in found]}
    if token:
        answer["NextToken"] = token
    return answer


async def sources_of(context: Context, dead: str) -> list[str]:
    """The queues whose dead letter queue is `dead`, by name."""
    queues = await context.session.scalars(
        select(CloudQueue)
        .where(CloudQueue.attributes.has_key("RedrivePolicy"))
        .order_by(CloudQueue.name)
    )
    return [queue.name for queue in queues if (redrive_of(queue) or ("", 0))[0] == dead]


async def no_permissions(context: Context, request: Params) -> dict[str, Any]:
    await find(context, request)
    raise CloudError(
        "UnsupportedOperation",
        "This server has no AWS accounts or policies. Give each caller its own access key.",
    )
