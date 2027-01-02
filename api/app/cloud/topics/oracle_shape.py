"""What the Oracle handlers share: the request as a handler gets it, the fields and their limits,
Oracle's refusals, receipts, times, ids, paging, and the lookups of queues, topics and
subscriptions by their OCIDs.

Oracle's names are OCIDs made here. A queue's feed is named by its OCID, so one name is unique in
a tenancy (the scope, which is the tenancy of the key). A key's prefixes limit what it sees by the
display name of a queue, the name of a topic and the display name of a consumer group.
"""

import base64
import binascii
import json
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar
from urllib.parse import unquote

from sqlalchemy import false, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.auth import Caller, public_url
from app.cloud.call import Call, Refused
from app.cloud.topics import feeds
from app.models import CloudFeed, CloudSubscription, CloudTopic

CLOUD = "oracle"
T = TypeVar("T")
# Oracle's limits. The ones marked in the docs as not confirmed are our choice.
MAX_PAGE = 1000
DEFAULT_PAGE = 100
RETENTION = (10, 7 * 86400)
DEFAULT_RETENTION = 86400
VISIBILITY = (0, 12 * 3600)
DEFAULT_VISIBILITY = 30
TIMEOUT = (0, 30)
DEFAULT_TIMEOUT = 30
DLQ_COUNT = (0, 20)
DEFAULT_DLQ_COUNT = 0
DEDUP_WINDOW = (1, 86400)
DEFAULT_DEDUP_WINDOW = 300
MAX_BATCH = 20
MAX_MESSAGE = 256 * 1024
MAX_PUT = 512 * 1024
MAX_GROUPS = 10
MAX_TOPIC_MESSAGE = 64 * 1024
MAX_DELIVERY_MS = 2 * 86400 * 1000
DEFAULT_DELIVERY_MS = 7200000
CONFIRM_DAYS = 3
BUILT_LATER = "is not built in this server"


@dataclass(frozen=True)
class Req:
    """One call, after its checks. `who` is None for the calls that are not signed."""

    call: Call
    who: Caller | None
    args: dict[str, str]
    query: dict[str, str]
    body: dict[str, Any]

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    @property
    def now(self) -> datetime:
        return self.call.now

    @property
    def caller(self) -> Caller:
        # Only a route that is signed reads its caller, so `who` is set for it.
        assert self.who is not None
        return self.who

    @property
    def scope(self) -> str:
        """The tenancy of the key: what a name is unique in."""
        return self.caller.key_id.partition("/")[0]

    @property
    def endpoint(self) -> str:
        return public_url(self.call.settings)


# Refusals ------------------------------------------------------------------------------------


def invalid(message: str) -> Refused:
    return Refused("InvalidParameter", message, 400)


def not_found() -> Refused:
    return Refused(
        "NotAuthorizedOrNotFound", "The resource does not exist, or you cannot use it.", 404
    )


def unsupported(what: str) -> Refused:
    return invalid(f"{what} {BUILT_LATER}.")


def conflict(message: str) -> Refused:
    return Refused("Conflict", message, 409)


def precondition(req: Req) -> None:
    """Conditional calls (if-match) are not built: refused, not ignored."""
    if "if-match" in req.call.request.headers:
        raise Refused("PreconditionFailed", "A conditional call (if-match) is not built.", 412)


# Replies -------------------------------------------------------------------------------------


def reply(
    req: Req, status: int, body: object = None, headers: dict[str, str] | None = None
) -> Response:
    extra = {"opc-request-id": req.call.request.request_id, **(headers or {})}
    if body is None:
        return Response(status_code=status, headers=extra)
    return Response(json.dumps(body), status, headers=extra, media_type="application/json")


def page[T](items: list[T], key: Callable[[T], str], limit: int) -> tuple[list[T], dict[str, str]]:
    """Cuts the page; the header names the last shown key when more are left."""
    if len(items) <= limit:
        return items, {}
    shown = items[:limit]
    return shown, {"opc-next-page": key(shown[-1])}


def limit_of(req: Req, default: int = DEFAULT_PAGE) -> int:
    return bounded(req.query, "limit", 1, MAX_PAGE, default)


def after_of(req: Req) -> str:
    return req.query.get("page", "")


def refuse_sorting(req: Req) -> None:
    if "sortBy" in req.query or "sortOrder" in req.query:
        raise unsupported("Sorting")


def stamp(when: datetime) -> str:
    """RFC 3339 in UTC with milliseconds, as Oracle writes its times."""
    when = when.astimezone(UTC)
    return when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"


def epoch_ms(when: datetime) -> int:
    return int(when.timestamp() * 1000)


def new_id(kind: str) -> str:
    return f"ocid1.{kind}.oc1..{secrets.token_hex(16)}"


def prefix_clause(expression: Any, prefix: str | None) -> Any:
    """A SQL test that a name starts with a key's prefix. No prefix (None) matches nothing."""
    if prefix is None:
        return false()
    return expression.startswith(prefix, autoescape=True)


# Fields --------------------------------------------------------------------------------------


def present(body: dict[str, Any], name: str) -> bool:
    return body.get(name) not in (None, "", [], {})


def refuse_field(body: dict[str, Any], name: str, message: str) -> None:
    if present(body, name):
        raise invalid(message)


def text_of(body: dict[str, Any], name: str, *, required: bool = False) -> str | None:
    value = body.get(name)
    if value is None:
        if required:
            raise invalid(f"{name} is required.")
        return None
    if not isinstance(value, str):
        raise invalid(f"{name} must be a string.")
    if required and not value:
        raise invalid(f"{name} must not be empty.")
    return value


def number_of(value: object, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise invalid(f"{name} must be a whole number.")
    if not low <= value <= high:
        raise invalid(f"{name} must be from {low} to {high}.")
    return value


def int_field(body: dict[str, Any], name: str, low: int, high: int, default: int | None) -> int:
    if body.get(name) is None:
        if default is None:
            raise invalid(f"{name} is required.")
        return default
    return number_of(body[name], name, low, high)


def bounded(params: dict[str, str], name: str, low: int, high: int, default: int) -> int:
    """A query number, read as Oracle reads it: a whole number within the range."""
    if name not in params:
        return default
    try:
        value = int(params[name])
    except ValueError:
        raise invalid(f"{name} must be a whole number.") from None
    return number_of(value, name, low, high)


def flag_of(body: dict[str, Any], name: str, default: bool) -> bool:
    value = body.get(name, default)
    if not isinstance(value, bool):
        raise invalid(f"{name} must be true or false.")
    return value


def dict_of(body: dict[str, Any], name: str) -> dict[str, Any]:
    value = body.get(name, {})
    if not isinstance(value, dict):
        raise invalid(f"{name} must be an object.")
    return value


def tags_of(body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Freeform and defined tags, stored as given: the tag namespaces are the cloud's."""
    return dict_of(body, "freeformTags"), dict_of(body, "definedTags")


# Receipts ------------------------------------------------------------------------------------


def receipt_token(receipt: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(receipt.bytes).decode().rstrip("=")


def receipt_of(text: str) -> uuid.UUID:
    """The receipt a client sent back. Padding is optional; anything else is refused."""
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        return uuid.UUID(bytes=raw)
    except (binascii.Error, ValueError):
        raise invalid("The receipt is not valid.") from None


def stale_receipt() -> Refused:
    return invalid("The receipt is not the latest one of its message, or the message is gone.")


# Lookups -------------------------------------------------------------------------------------


async def feed_named(req: Req, name: str, kind: str) -> CloudFeed:
    """A feed of this tenancy with this name and kind. The caller's prefix is checked by the
    caller, who knows which display name it means."""
    found = await feeds.feed(req.session, CLOUD, req.scope, name)
    if found is None or found.settings.get("kind") != kind:
        raise not_found()
    return found


async def queue_feed(req: Req, queue_id: str) -> CloudFeed:
    feed = await feed_named(req, queue_id, "queue")
    if not req.caller.may_use_queue(str(feed.settings["displayName"])):
        raise not_found()
    return feed


async def dead_feed(session: AsyncSession, feed: CloudFeed) -> CloudFeed | None:
    dead = feed.settings.get("dead")
    return None if dead is None else await session.get(CloudFeed, int(dead))


async def topic_row(req: Req, topic_id: str) -> CloudTopic:
    found = await req.session.execute(
        select(CloudTopic).where(
            CloudTopic.cloud == CLOUD,
            CloudTopic.scope == req.scope,
            CloudTopic.settings["ocid"].astext == topic_id,
        )
    )
    topic = found.scalar_one_or_none()
    if topic is None or not req.caller.may_use_queue(topic.name):
        raise not_found()
    return topic


async def subscription_row(
    session: AsyncSession, subscription_id: str, scope: str | None
) -> tuple[CloudSubscription, CloudTopic] | None:
    """The subscription and its topic. With a scope, only a topic of that tenancy is found."""
    query = (
        select(CloudSubscription, CloudTopic)
        .join(CloudTopic, CloudSubscription.topic_id == CloudTopic.id)
        .where(
            CloudSubscription.cloud == CLOUD,
            CloudSubscription.settings["ocid"].astext == subscription_id,
        )
    )
    if scope is not None:
        query = query.where(CloudTopic.scope == scope)
    row = (await session.execute(query)).first()
    if row is None:
        return None
    return row[0], row[1]


def decode_json(raw: bytes) -> dict[str, Any]:
    """The request body as a JSON object. An empty body is an empty object."""
    if not raw:
        return {}
    try:
        loaded: object = json.loads(raw)
    except (ValueError, RecursionError):
        raise invalid("The request body is not a JSON object.") from None
    if not isinstance(loaded, dict):
        raise invalid("The request body is not a JSON object.")
    return loaded


def args_of(values: dict[str, str]) -> dict[str, str]:
    return {name: unquote(value) for name, value in values.items()}


def new_token() -> str:
    """A confirmation or unsubscription token: random, and not a cloud's."""
    return secrets.token_urlsafe(24)
