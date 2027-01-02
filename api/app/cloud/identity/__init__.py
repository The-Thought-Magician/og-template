"""Identity calls of the new cloud services: Amazon Cognito, Google Identity Platform, Microsoft
Entra (Graph) and Oracle IAM, on the same server and port.

The request decides the cloud. Each part is one module here with `answer(call)`,
`render(refused, request_id)`, `INTERNAL` and `STORE`, and its own address test: `amazon.matches`,
`google.claims`, `azure.matches` and `oracle.claims`. The server asks `claims` before the secrets
calls, because Identity Platform's `/v1/projects/<p>/accounts` also fits the secrets' broad
`/v1/projects/` prefix. So this part answers first, and each address test is exact.

Each call runs in one transaction, as the topics and secrets services do. A refusal undoes it,
except a `Kept` refusal (Oracle's wrong code), which commits, so a counted wrong try stays counted.
Amazon counts its wrong tries in a second transaction, through `Call.sessions`.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from types import ModuleType
from typing import TYPE_CHECKING

from sqlalchemy import delete
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

# The parts and the tables are imported inside the functions. app/config imports this package's
# settings, and the parts import app/cloud/call, which imports app/config, so a top-level import
# here would be a cycle (as in app/cloud/mailai).
if TYPE_CHECKING:
    from app.config import Settings
    from app.platforms.email import Sender as EmailSender

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
# The sentence of every identity refusal while IDENTITY_ENABLED is off, in each cloud's own shape.
SWITCHED_OFF = (
    "The identity calls are switched off on this server. Set IDENTITY_ENABLED=true to turn them on."
)
# Codes and sessions are removed this long after they ended, so a late look still finds them.
KEEP_AFTER = timedelta(days=1)


def _cloud(raw_path: str, headers: Mapping[str, str]) -> ModuleType | None:
    """The part whose address test takes the request. The order is the one the server asks them."""
    from app.cloud.identity import amazon, azure, google, oracle

    if amazon.matches(raw_path, headers):
        return amazon
    if google.claims(raw_path, headers):
        return google
    if azure.matches(raw_path, headers):
        return azure
    if oracle.claims(raw_path, headers):
        return oracle
    return None


def claims(raw_path: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is an identity call of one of the four clouds."""
    return _cloud(raw_path, headers) is not None


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
    mailer: EmailSender | None = None,
) -> Response:
    """Answers one identity call in the shape of the cloud it belongs to. `mailer` is the app's
    mail sender, or None where mail cannot be sent; codes are refused without it."""
    from app.cloud.call import Call, Refused, Request, body_of, headers_of
    from app.cloud.identity.oracle_common import Kept

    raw_path = http.scope["raw_path"].decode("latin-1")
    cloud = _cloud(raw_path, http.headers)
    if cloud is None:
        raise ValueError("serve is only for identity calls; check claims first.")
    if not settings.identity_enabled:
        # Refused before a body is read or a count is made.
        return cloud.render(cloud.IDENTITY_OFF, request_id)
    try:
        request = Request(
            method=http.method,
            raw_path=raw_path,
            query=http.scope["query_string"].decode("latin-1"),
            headers=headers_of(http),
            body=await body_of(http),
            request_id=request_id,
        )
        async with sessions.begin() as session:
            call = Call(
                request,
                session,
                settings,
                datetime.now(UTC),
                sessions,
                mailer=mailer,
            )
            try:
                return await cloud.answer(call)
            except Kept as kept:
                # Committed, so that the wrong try it names is counted.
                return cloud.render(kept, request_id)
    except Refused as refused:
        return cloud.render(refused, request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return cloud.render(cloud.STORE, request_id)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("identity call failed: %s", type(error).__name__)
        return cloud.render(cloud.INTERNAL, request_id)


async def expire(session: AsyncSession, now: datetime) -> None:
    """Run by the background loop: removes the codes and refresh sessions that ended long ago.
    The other rows (users, groups, keys, identities) stay until their own calls remove them."""
    from app.cloud.identity import azure_signin
    from app.cloud.identity.tables_amazon import CognitoCode, CognitoSession
    from app.cloud.identity.tables_google import CloudIdentityCode

    cutoff = now - KEEP_AFTER
    await session.execute(delete(CognitoCode).where(CognitoCode.expires_at < cutoff))
    await session.execute(delete(CognitoSession).where(CognitoSession.expires_at < cutoff))
    await session.execute(delete(CloudIdentityCode).where(CloudIdentityCode.expires_at < cutoff))
    # The Entra sign-in's codes, sessions and deleted directory objects (azure_signin.expire).
    await azure_signin.expire(session, now)
