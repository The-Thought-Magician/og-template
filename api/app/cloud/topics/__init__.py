"""Topics, subscriptions, feeds and pushes of the new cloud services: Amazon SNS, Google Pub/Sub
and Cloud Tasks, Azure Queue Storage, and Oracle Queue and Notifications.

The request decides the cloud, as for the secrets service. Each cloud's part is one file here
(amazon.py, google.py, azure.py, oracle.py) with `matches(raw_path, query, headers)`, `answer`,
`render`, `INTERNAL` and `STORE`. The server asks `claims` before the secrets and queue calls, so
each part's `matches` must be exact. The base gives each part the same pieces:

- `auth` (app/cloud): the sign-in of each cloud. `storage_auth` is Azure's Shared Key and SAS.
- `feeds`: put, take with a lease and a receipt, ack and change, with the ordering key, channel,
  delay, expiry, attempt limit and dead letter as the part passes them in.
- `waiting`: a long poll of a feed that holds no connection while it waits.
- `push`: one sender for all clouds, with the part's `Retry` and `Answers`.
- `signing`: the server's own keys for signed pushes, and their certificate.

A part keeps its own names and numbers. For example, Amazon's part takes from a feed like this:

    async def receive(call: Call, feed_id: int) -> list[CloudFeedMessage]:
        await auth.amazon_caller(call, "sns")  # the base sign-in; raises Refused when it fails
        taking = feeds.Taking(lease=timedelta(seconds=30), limit=10, max_attempts=5)
        return await feeds.take(call.session, feed_id, taking, call.now)
"""

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from types import ModuleType

from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.topics import amazon, azure, google, oracle
from app.cloud.topics.waiting import Watch
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
CLOUDS: tuple[ModuleType, ...] = (amazon, google, azure, oracle)


def _cloud(raw_path: str, query: str, headers: Mapping[str, str]) -> ModuleType | None:
    return next((cloud for cloud in CLOUDS if cloud.matches(raw_path, query, headers)), None)


def claims(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a call of one of the new services."""
    return _cloud(raw_path, query, headers) is not None


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
    watch: Watch | None = None,
) -> Response:
    """Answers one call in the shape of the cloud it belongs to."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    cloud = _cloud(raw_path, query, http.headers)
    if cloud is None:
        raise ValueError("serve is only for topic calls; check claims first.")
    try:
        request = Request(
            method=http.method,
            raw_path=raw_path,
            query=query,
            headers=headers_of(http),
            body=await body_of(http),
            request_id=request_id,
        )
        async with sessions.begin() as session:
            call = Call(request, session, settings, datetime.now(UTC), sessions, watch)
            return await cloud.answer(call)
    except Refused as refused:
        return cloud.render(refused, request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return cloud.render(cloud.STORE, request_id)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("topic call failed: %s", type(error).__name__)
        return cloud.render(cloud.INTERNAL, request_id)
