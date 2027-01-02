"""Mail and AI calls of the cloud services: email through the app's mail sender, and AI text
through the app's AI provider. Each is off until its switch is set.

The request decides the part, as for the topics: amazon, oracle, azure and google each keep their
own `matches` and `serve`. The parts are imported inside the functions, not at the top: app/config
imports this package's settings, and a part imports app/cloud/call, which imports app/config, so a
top-level import here would be a cycle. `claims` is asked before the secrets and queue calls, and
the paths of the four parts do not overlap.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud.mailai.settings_azure import AzureMailaiSettings
from app.cloud.mailai.settings_google import GoogleAiSettings
from app.cloud.mailai.settings_oracle import OracleMailaiSettings
from app.cloud.mailai.tables_amazon import CloudAiUse, CloudMailSent
from app.cloud.mailai.tables_azure import CloudMailOperation
from app.platforms.ai_text import Writer
from app.platforms.email import Sender

if TYPE_CHECKING:
    from app.config import Settings

Sessions = async_sessionmaker[AsyncSession]
# The sent-email counts older than the quota window are not read again.
SENT_KEPT = timedelta(hours=24)
# Azure's operation records are kept for this long, so an operation id can be read back (not
# confirmed).
OPERATIONS_KEPT = timedelta(days=7)


@dataclass(frozen=True)
class Options:
    """The settings of the Google, Azure and Oracle parts. Amazon reads `settings.mailai`."""

    google: GoogleAiSettings
    azure: AzureMailaiSettings
    oracle: OracleMailaiSettings


def _which(raw_path: str, query: str, headers: Mapping[str, str]) -> str | None:
    from app.cloud.mailai import amazon, azure, google, oracle

    if amazon.matches(raw_path, query, headers):
        return "amazon"
    if oracle.matches(raw_path, query, headers):
        return "oracle"
    if azure.matches(raw_path):
        return "azure"
    if google.matches(raw_path, query, headers):
        return "google"
    return None


def claims(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a mail or AI call of one of the parts."""
    return _which(raw_path, query, headers) is not None


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: "Settings",
    mailer: Sender | None,
    writer: Writer | None,
    options: Options,
) -> Response:
    """Answers one call in the shape of the cloud it belongs to. Asked only after `claims`."""
    from app.cloud.mailai import amazon, azure, google, oracle

    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    part = _which(raw_path, query, http.headers)
    if part is None:
        raise ValueError("serve is only for mail and AI calls; check claims first.")
    if part == "amazon":
        return await amazon.serve(
            http, request_id, sessions, settings, writer=writer, mailer=mailer
        )
    if part == "oracle":
        return await oracle.serve(
            http, request_id, sessions, settings, mailer, writer, options.oracle
        )
    if part == "azure":
        return await azure.serve(
            http, request_id, sessions, settings, mailer, writer, options.azure
        )
    return await google.serve(http, request_id, sessions, settings, writer, options.google)


async def expire(session: AsyncSession, now: datetime) -> None:
    """Removes the rows that no quota or operation check reads any more. The server's background
    step calls it, next to the topics' expiry, inside one transaction."""
    await session.execute(delete(CloudMailSent).where(CloudMailSent.sent_at < now - SENT_KEPT))
    await session.execute(delete(CloudAiUse).where(CloudAiUse.day < now.date()))
    await session.execute(
        delete(CloudMailOperation).where(CloudMailOperation.created_at < now - OPERATIONS_KEPT)
    )
