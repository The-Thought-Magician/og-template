"""Helpers the Cloud SQL handlers share: the caller's name prefix, the instance lookup, and the
operations whose target is still starting."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.sql import google_engine as engine
from app.cloud.sql.tables_google import SqlInstance, SqlOperation
from app.config import Settings

SERVICE = engine.CLOUD_SQL
NOT_FOUND = Refused("NOT_FOUND", "The Cloud SQL instance does not exist.", 404)


def may_use(caller: auth.Caller, name: str) -> bool:
    """A key with a name prefix sees and changes only the names that start with it."""
    return caller.sql_prefix is not None and name.startswith(caller.sql_prefix)


def require(caller: auth.Caller, name: str) -> None:
    if not may_use(caller, name):
        raise Refused("PERMISSION_DENIED", "This key may not use that instance.", 403)


def dict_of(value: object, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Refused("INVALID_ARGUMENT", f"{what} must be an object.", 400)
    return value


async def fetch(session: AsyncSession, project: str, name: str) -> SqlInstance:
    """The instance of that name in the project, in any region; names are unique per project."""
    # Locked until the call ends, so two changes of one instance run one after the other.
    row = await session.scalar(
        select(SqlInstance)
        .where(
            SqlInstance.service == SERVICE, SqlInstance.project == project, SqlInstance.name == name
        )
        .with_for_update()
    )
    if row is None:
        raise NOT_FOUND
    return row


async def exists(session: AsyncSession, project: str, name: str) -> bool:
    found = await session.scalar(
        select(SqlInstance.id).where(
            SqlInstance.service == SERVICE, SqlInstance.project == project, SqlInstance.name == name
        )
    )
    return found is not None


async def refresh_operation(session: AsyncSession, settings: Settings, op: SqlOperation) -> None:
    """An operation still running waits on its target instance: it is done when that instance is
    no longer starting, and failed when the instance failed. An instance that was deleted has
    nothing left to wait for, so its operation is done too."""
    if op.status == "DONE":
        return
    row = await session.scalar(
        select(SqlInstance).where(
            SqlInstance.service == SERVICE,
            SqlInstance.project == op.project,
            SqlInstance.name == op.target,
        )
    )
    if row is not None:
        await engine.settle(session, settings, row)
        if row.phase in engine.STARTING:
            return
    op.status = "DONE"
    op.ended_at = datetime.now(UTC)
    if row is not None and row.phase == "failed":
        op.error = row.error
