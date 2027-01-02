"""Queue Storage's queue and message calls. A queue is a feed of this cloud, kept under its storage
account. A message is a feed message. Its pop receipt is the receipt of its last taking, an enqueue
or an update, so an older receipt no longer works, as in Azure.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from xml.sax.saxutils import escape

from sqlalchemy import delete, func, select
from starlette.responses import Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.topics import azure_xml, feeds
from app.cloud.topics.azure_params import (
    DECLARATION,
    INT_MAX,
    META_NAME,
    META_PREFIX,
    METADATA_LIMIT,
    check_name,
    empty,
    may,
    needed_number,
    number,
    rfc1123,
    xml_response,
)
from app.cloud.topics.storage_auth import KIND
from app.models import CloudFeed, CloudFeedMessage

MESSAGE_LIMIT = 64 * 1024
VISIBILITY_MAX = 604800
DEFAULT_TIME_TO_LIVE = 604800
# A message with messagettl -1 is kept until this time, since the column cannot hold "never".
LASTING = datetime(9999, 12, 31, tzinfo=UTC)
DEQUEUE_LEASE = 30
# Not confirmed: the facts file gives no upper bound for messagettl, so the 32-bit limit is ours.
MAX_TIME_TO_LIVE = INT_MAX


async def queue(call: Call, caller: Caller, name: str, query: dict[str, str]) -> Response:
    """A call on one queue: create, delete, metadata, access policy and properties."""
    check_name(name)
    may(caller.queue_prefix, name)
    action = (call.request.method, query.get("comp"))
    if action == ("PUT", None):
        return await _create(call, caller, name)
    if action == ("DELETE", None):
        return await _delete(call, caller, name)
    if action == ("GET", "metadata"):
        return await _properties(call, caller, name)
    if action == ("PUT", "metadata"):
        return await _set_metadata(call, caller, name)
    if action == ("GET", "acl"):
        return await _get_acl(call, caller, name)
    if action == ("PUT", "acl"):
        return await _set_acl(call, caller, name)
    raise Refused("UnsupportedHttpVerb", "Queue Storage has no such call on a queue.", 405)


async def messages(call: Call, caller: Caller, name: str, query: dict[str, str]) -> Response:
    """A call on a queue's messages: enqueue, dequeue, peek and clear."""
    check_name(name)
    may(caller.queue_prefix, name)
    method = call.request.method
    if method == "POST":
        return await _enqueue(call, caller, name, query)
    if method == "GET" and query.get("peekonly") == "true":
        return await _peek(call, caller, name, query)
    if method == "GET":
        return await _dequeue(call, caller, name, query)
    if method == "DELETE":
        return await _clear(call, caller, name)
    raise Refused("UnsupportedHttpVerb", "Queue Storage has no such call on messages.", 405)


async def message(
    call: Call, caller: Caller, name: str, message_id: str, query: dict[str, str]
) -> Response:
    """A call on one message: update its text or visibility, and delete it."""
    check_name(name)
    may(caller.queue_prefix, name)
    if call.request.method == "PUT":
        return await _update(call, caller, name, message_id, query)
    if call.request.method == "DELETE":
        return await _delete_message(call, caller, name, message_id, query)
    raise Refused("UnsupportedHttpVerb", "Queue Storage has no such call on a message.", 405)


async def _feed(call: Call, caller: Caller, name: str) -> CloudFeed:
    found = await feeds.feed(call.session, KIND, caller.key_id, name)
    if found is None:
        raise Refused("QueueNotFound", "The specified queue does not exist.", 404)
    return found


def metadata_in(headers: Mapping[str, str]) -> list[list[str]]:
    """The x-ms-meta-<name> headers as [name, value] pairs. A header named only x-ms-meta is not
    metadata: the official client sends one with the dict it was given, and Azure ignores it."""
    pairs: list[list[str]] = []
    seen: set[str] = set()
    size = 0
    for header, value in headers.items():
        if not header.startswith(META_PREFIX):
            continue
        name = header[len(META_PREFIX) :]
        if not META_NAME.fullmatch(name) or name.lower() in seen:
            raise Refused("InvalidMetadata", "A metadata name is not a valid C# identifier.", 400)
        if not _clean(value):
            raise Refused("InvalidMetadata", "A metadata value holds a control character.", 400)
        seen.add(name.lower())
        size += len(name) + len(value)
        pairs.append([name, value])
    if size > METADATA_LIMIT:
        raise Refused("MetadataTooLarge", "The metadata is larger than 8 KB.", 400)
    return pairs


def _clean(value: str) -> bool:
    """A header value that can be sent back as is: printable, and Latin-1 as HTTP headers are."""
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return value.isprintable()


def _norm(pairs: list[list[str]]) -> list[tuple[str, str]]:
    return sorted((name.lower(), value) for name, value in pairs)


async def _create(call: Call, caller: Caller, name: str) -> Response:
    pairs = metadata_in(call.request.headers)
    found = await feeds.feed(call.session, KIND, caller.key_id, name)
    if found is None:
        call.session.add(
            CloudFeed(cloud=KIND, scope=caller.key_id, name=name, settings={"metadata": pairs})
        )
        return empty(call, 201)
    # Azure: the same metadata is a success with no change; different metadata is a conflict.
    if _norm(found.settings.get("metadata", [])) == _norm(pairs):
        return empty(call, 204)
    raise Refused("QueueAlreadyExists", "The specified queue already exists.", 409)


async def _delete(call: Call, caller: Caller, name: str) -> Response:
    found = await _feed(call, caller, name)
    # The messages go with the queue, by the foreign key's cascade.
    await call.session.execute(delete(CloudFeed).where(CloudFeed.id == found.id))
    return empty(call, 204)


async def _properties(call: Call, caller: Caller, name: str) -> Response:
    found = await _feed(call, caller, name)
    count = await call.session.scalar(
        select(func.count(CloudFeedMessage.id)).where(
            CloudFeedMessage.feed_id == found.id, CloudFeedMessage.expires_at > call.now
        )
    )
    meta: dict[str, str] = {
        META_PREFIX + name_: value for name_, value in found.settings.get("metadata", [])
    }
    return empty(call, 200, meta | {"x-ms-approximate-messages-count": str(count or 0)})


async def _set_metadata(call: Call, caller: Caller, name: str) -> Response:
    found = await _feed(call, caller, name)
    found.settings = {**found.settings, "metadata": metadata_in(call.request.headers)}
    return empty(call, 204)


async def _get_acl(call: Call, caller: Caller, name: str) -> Response:
    found = await _feed(call, caller, name)
    body = "".join(_policy_xml(item) for item in found.settings.get("acl", []))
    return xml_response(call, 200, f"{DECLARATION}<SignedIdentifiers>{body}</SignedIdentifiers>")


def _policy_xml(item: dict[str, Any]) -> str:
    return (
        "<SignedIdentifier>"
        f"<Id>{escape(item['id'])}</Id>"
        "<AccessPolicy>"
        f"<Start>{escape(item['start'])}</Start>"
        f"<Expiry>{escape(item['expiry'])}</Expiry>"
        f"<Permission>{escape(item['permission'])}</Permission>"
        "</AccessPolicy>"
        "</SignedIdentifier>"
    )


async def _set_acl(call: Call, caller: Caller, name: str) -> Response:
    found = await _feed(call, caller, name)
    node = azure_xml.parse(call.request.body, "SignedIdentifiers")
    policies = [] if node is None else [_policy(item) for item in node.findall("SignedIdentifier")]
    found.settings = {**found.settings, "acl": policies}
    return empty(call, 204)


def _policy(item: Any) -> dict[str, str]:
    """One stored access policy. The server keeps it; a SAS that names it is refused."""
    identifier = azure_xml.value_of(azure_xml.required(item, "Id"))
    if len(identifier) > 64 or "\x00" in identifier:
        raise Refused("InvalidXmlNodeValue", "An Id is longer than 64 characters.", 400)
    policy = azure_xml.required(item, "AccessPolicy")
    start = azure_xml.value_of(azure_xml.required(policy, "Start"))
    expiry = azure_xml.value_of(azure_xml.required(policy, "Expiry"))
    permission = azure_xml.value_of(azure_xml.required(policy, "Permission"))
    for when in (start, expiry):
        try:
            datetime.fromisoformat(when.replace("Z", "+00:00"))
        except ValueError:
            raise Refused("InvalidXmlNodeValue", "A date is not an ISO 8601 date.", 400) from None
    if not set(permission) <= set("raup"):
        raise Refused("InvalidXmlNodeValue", "A Permission letter is not r, a, u or p.", 400)
    return {"id": identifier, "start": start, "expiry": expiry, "permission": permission}


def _message(row: CloudFeedMessage, *, receipt: bool, count: bool) -> str:
    """One message in Azure's element order. `receipt` adds the pop receipt and the next time it
    shows; `count` adds the delivery count and the text, which a peek also gives."""
    parts = [
        f"<MessageId>{row.message_id}</MessageId>",
        f"<InsertionTime>{rfc1123(row.sent_at)}</InsertionTime>",
        f"<ExpirationTime>{rfc1123(row.expires_at)}</ExpirationTime>",
    ]
    if receipt:
        parts.append(f"<PopReceipt>{row.receipt}</PopReceipt>")
        parts.append(f"<TimeNextVisible>{rfc1123(row.visible_at)}</TimeNextVisible>")
    if count:
        parts.append(f"<DequeueCount>{row.attempts}</DequeueCount>")
        parts.append(f"<MessageText>{escape(row.body.decode())}</MessageText>")
    return "<QueueMessage>" + "".join(parts) + "</QueueMessage>"


def _list(items: str) -> str:
    return f"{DECLARATION}<QueueMessagesList>{items}</QueueMessagesList>"


def _text_of(raw: bytes) -> str:
    """The MessageText of a QueueMessage document, refused when it is over 64 KB."""
    node = azure_xml.parse(raw, "QueueMessage")
    if node is None:
        raise Refused("MissingRequiredXmlNode", "The message body is required.", 400)
    text = azure_xml.value_of(azure_xml.required(node, "MessageText"))
    if len(text.encode()) > MESSAGE_LIMIT:
        raise Refused("MessageTooLarge", "The message is larger than 64 KB.", 400)
    return text


def _time_to_live(query: dict[str, str]) -> int:
    ttl = number(query, "messagettl", -1, MAX_TIME_TO_LIVE, DEFAULT_TIME_TO_LIVE)
    if ttl == 0:
        raise Refused("OutOfRangeQueryParameterValue", "The messagettl parameter is 0.", 400)
    return ttl


async def _enqueue(call: Call, caller: Caller, name: str, query: dict[str, str]) -> Response:
    found = await _feed(call, caller, name)
    visible = number(query, "visibilitytimeout", 0, VISIBILITY_MAX, 0)
    ttl = _time_to_live(query)
    if ttl != -1 and visible > ttl:
        raise Refused("OutOfRangeQueryParameterValue", "visibilitytimeout is over messagettl.", 400)
    now = call.now
    lasting = LASTING - now
    retention = lasting if ttl == -1 else min(timedelta(seconds=ttl), lasting)
    row = await feeds.put(
        call.session,
        found.id,
        _text_of(call.request.body).encode(),
        now=now,
        retention=retention,
        delay=timedelta(seconds=visible),
    )
    # The enqueue's pop receipt works for an update or a delete, as Azure's does.
    row.receipt = uuid4()
    return xml_response(call, 201, _list(_message(row, receipt=True, count=False)))


async def _dequeue(call: Call, caller: Caller, name: str, query: dict[str, str]) -> Response:
    found = await _feed(call, caller, name)
    count = number(query, "numofmessages", 1, 32, 1)
    lease = number(query, "visibilitytimeout", 1, VISIBILITY_MAX, DEQUEUE_LEASE)
    taking = feeds.Taking(lease=timedelta(seconds=lease), limit=count)
    rows = await feeds.take(call.session, found.id, taking, call.now)
    items = "".join(_message(row, receipt=True, count=True) for row in rows)
    return xml_response(call, 200, _list(items))


async def _peek(call: Call, caller: Caller, name: str, query: dict[str, str]) -> Response:
    """Looks at the oldest messages without hiding them or counting a delivery."""
    found = await _feed(call, caller, name)
    count = number(query, "numofmessages", 1, 32, 1)
    rows = await call.session.scalars(
        select(CloudFeedMessage)
        .where(CloudFeedMessage.feed_id == found.id, CloudFeedMessage.expires_at > call.now)
        .order_by(CloudFeedMessage.id)
        .limit(count)
    )
    items = "".join(_message(row, receipt=False, count=True) for row in rows)
    return xml_response(call, 200, _list(items))


async def _clear(call: Call, caller: Caller, name: str) -> Response:
    found = await _feed(call, caller, name)
    await call.session.execute(delete(CloudFeedMessage).where(CloudFeedMessage.feed_id == found.id))
    return empty(call, 204)


async def _owned(
    call: Call, feed_id: int, message_id: str, receipt_text: str | None
) -> CloudFeedMessage:
    """The message, locked, when the pop receipt is the one its last taking or update gave."""
    if receipt_text is None:
        raise Refused("MissingRequiredQueryParameter", "The popreceipt parameter is required.", 400)
    try:
        identifier = UUID(message_id)
    except ValueError:
        raise Refused("MessageNotFound", "The specified message does not exist.", 404) from None
    row = await call.session.scalar(
        select(CloudFeedMessage)
        .where(CloudFeedMessage.feed_id == feed_id, CloudFeedMessage.message_id == identifier)
        .with_for_update()
    )
    if row is None or row.expires_at <= call.now:
        raise Refused("MessageNotFound", "The specified message does not exist.", 404)
    try:
        given: UUID | None = UUID(receipt_text)
    except ValueError:
        given = None
    if given is None or row.receipt != given:
        raise Refused("PopReceiptMismatch", "The pop receipt does not match the message.", 400)
    return row


async def _update(
    call: Call, caller: Caller, name: str, message_id: str, query: dict[str, str]
) -> Response:
    found = await _feed(call, caller, name)
    lease = needed_number(query, "visibilitytimeout", 0, VISIBILITY_MAX)
    row = await _owned(call, found.id, message_id, query.get("popreceipt"))
    if call.request.body.strip():
        row.body = _text_of(call.request.body).encode()
    row.visible_at = call.now + timedelta(seconds=lease)
    row.receipt = uuid4()
    shown = rfc1123(row.visible_at)
    return empty(call, 204, {"x-ms-popreceipt": str(row.receipt), "x-ms-time-next-visible": shown})


async def _delete_message(
    call: Call, caller: Caller, name: str, message_id: str, query: dict[str, str]
) -> Response:
    found = await _feed(call, caller, name)
    row = await _owned(call, found.id, message_id, query.get("popreceipt"))
    await call.session.delete(row)
    return empty(call, 204)
