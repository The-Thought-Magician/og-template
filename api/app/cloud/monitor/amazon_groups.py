"""CloudWatch Logs group names and the groups they name, for the Logs handlers. A name may be a
plain name or a log group ARN; a key that may not use the name is refused by `Ctx.allow`."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor import logs
from app.cloud.monitor.amazon_base import NAME, Ctx
from app.cloud.monitor.common import Problem
from app.models import CloudLogGroup, CloudLogStream


def group_name(body: dict[str, Any], member: str = "logGroupName") -> str:
    """The name of the group a request names, by its name or its ARN."""
    value = body.get(member) or body.get("logGroupIdentifier") or body.get("logGroupName")
    if not isinstance(value, str) or not value:
        raise Problem("invalid", "A log group is required.")
    if value.startswith("arn:"):
        after = value.split("log-group:", 1)
        # A group name has no colon, so the name ends at the first one (as in `...:*`).
        name = after[1].split(":", 1)[0] if len(after) == 2 else ""
        if not name:
            raise Problem("invalid", "The log group ARN is not one of ours.")
        return name
    return value


async def group_of(ctx: Ctx, name: str) -> CloudLogGroup:
    ctx.allow(name)
    group = await logs.find_group(ctx.session, NAME, ctx.region, name)
    if group is None:
        raise Problem("missing", "The specified log group does not exist.")
    return group


async def stream_of(
    session: AsyncSession, group: CloudLogGroup, name: str
) -> CloudLogStream | None:
    statement = select(CloudLogStream).where(
        CloudLogStream.group_id == group.id, CloudLogStream.name == name
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def streams_of(session: AsyncSession, group: CloudLogGroup) -> dict[int, str]:
    found = await session.execute(select(CloudLogStream).where(CloudLogStream.group_id == group.id))
    return {stream.id: stream.name for stream in found.scalars().all()}
