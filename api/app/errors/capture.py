"""Keeps the app's own crashes as events, without going through HTTP. See docs/deploy/errors.md.

A crash goes to the oldest project that is not revoked. With no project, nothing is kept and
nothing is raised: the error screen must never cause another error.
"""

import logging
import traceback
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.errors import store
from app.errors.grouping import normalize
from app.errors.settings_errors import ErrorsSettings
from app.errors.tables_errors import ErrorProject

log = logging.getLogger("app.errors")
# The frames of a crash. The last ones are where it happened.
FRAMES = 30


def _payload(error: BaseException, route: str, now: datetime) -> dict[str, Any]:
    frames = [
        {"filename": frame.filename, "function": frame.name, "lineno": frame.lineno}
        for frame in traceback.extract_tb(error.__traceback__)[-FRAMES:]
    ]
    return {
        "event_id": uuid.uuid4().hex,
        "timestamp": now.isoformat(),
        "level": "error",
        "platform": "python",
        "exception": {
            "values": [
                {
                    "type": type(error).__name__,
                    "value": str(error),
                    "stacktrace": {"frames": frames},
                }
            ]
        },
        "tags": {"route": route[:200]},
    }


async def capture_crash(
    sessions: async_sessionmaker,
    settings: ErrorsSettings,
    route: str,
    error: BaseException,
) -> None:
    """Stores one crash. Any failure here is logged and dropped."""
    now = datetime.now(UTC)
    try:
        async with sessions() as session:
            project = await session.scalar(
                select(ErrorProject)
                .where(ErrorProject.revoked_at.is_(None))
                .order_by(ErrorProject.created_at)
                .limit(1)
            )
            if project is None:
                return
            record = normalize(_payload(error, route, now), now)
            await store.save(session, project.id, record, settings.errors_keep_per_group, now)
    except Exception:
        log.exception("A crash could not be kept as an error event")
