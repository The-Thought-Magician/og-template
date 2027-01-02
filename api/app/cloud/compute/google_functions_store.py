"""Reads and writes of the functions, builds, operations and uploads tables.

Every query takes its names as bound values, never as text in the SQL. Each call runs inside the
one transaction of the request, so a refusal undoes what it wrote.
"""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute.tables_google_functions import (
    CloudFunctionUpload,
    CloudOperation,
    GoogleBuild,
    GoogleFunction,
)

ACTIVE_BUILDS = ("QUEUED", "WORKING")


async def function_row(
    session: AsyncSession, project: str, location: str, function_id: str
) -> GoogleFunction | None:
    query = select(GoogleFunction).where(
        GoogleFunction.project == project,
        GoogleFunction.location == location,
        GoogleFunction.function_id == function_id,
    )
    return (await session.execute(query)).scalar_one_or_none()


async def function_count(session: AsyncSession, project: str, location: str) -> int:
    query = (
        select(func.count())
        .select_from(GoogleFunction)
        .where(GoogleFunction.project == project, GoogleFunction.location == location)
    )
    return int((await session.execute(query)).scalar_one())


async def function_page(
    session: AsyncSession, project: str, location: str, prefix: str, after: str, limit: int
) -> list[GoogleFunction]:
    """The rows after the token, by name, starting with the key's prefix. `limit` is one more than a
    page."""
    query = (
        select(GoogleFunction)
        .where(GoogleFunction.project == project, GoogleFunction.location == location)
        .where(GoogleFunction.function_id.startswith(prefix, autoescape=True))
        .where(GoogleFunction.function_id > after)
        .order_by(GoogleFunction.function_id)
        .limit(limit)
    )
    return list((await session.execute(query)).scalars())


async def new_function(
    session: AsyncSession,
    project: str,
    location: str,
    function_id: str,
    body: dict[str, Any],
    now: datetime,
) -> GoogleFunction:
    row = GoogleFunction(
        project=project,
        location=location,
        function_id=function_id,
        state="DEPLOYING",
        body=body,
        build_id="",
        create_time=now,
        update_time=now,
    )
    session.add(row)
    await session.flush()
    return row


async def build_row(
    session: AsyncSession, project: str, location: str, build_id: str, *, lock: bool = False
) -> GoogleBuild | None:
    query = select(GoogleBuild).where(
        GoogleBuild.project == project,
        GoogleBuild.location == location,
        GoogleBuild.build_id == build_id,
    )
    if lock:
        # A cancel and the runner's start both write the row, so one of them waits for the other.
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


async def build_page(
    session: AsyncSession, project: str, location: str, after: datetime | None, limit: int
) -> list[GoogleBuild]:
    """Builds newest first. `after` is the create time of the last row of the page before."""
    query = select(GoogleBuild).where(
        GoogleBuild.project == project, GoogleBuild.location == location
    )
    if after is not None:
        query = query.where(GoogleBuild.create_time < after)
    query = query.order_by(GoogleBuild.create_time.desc(), GoogleBuild.id.desc()).limit(limit)
    return list((await session.execute(query)).scalars())


async def running_builds(session: AsyncSession) -> int:
    query = (
        select(func.count()).select_from(GoogleBuild).where(GoogleBuild.status.in_(ACTIVE_BUILDS))
    )
    return int((await session.execute(query)).scalar_one())


async def new_build(
    session: AsyncSession,
    project: str,
    location: str,
    build_id: str,
    body: dict[str, Any],
    now: datetime,
    *,
    function_id: str = "",
    owner_prefix: str = "",
) -> GoogleBuild:
    row = GoogleBuild(
        project=project,
        location=location,
        build_id=build_id,
        status="QUEUED",
        function_id=function_id,
        owner_prefix=owner_prefix,
        body=body,
        cancel_requested=False,
        create_time=now,
        start_time=None,
        finish_time=None,
    )
    session.add(row)
    await session.flush()
    return row


async def operation_row(session: AsyncSession, api: str, name: str) -> CloudOperation | None:
    query = select(CloudOperation).where(CloudOperation.api == api, CloudOperation.name == name)
    return (await session.execute(query)).scalar_one_or_none()


async def new_operation(
    session: AsyncSession, api: str, name: str, metadata: dict[str, Any], now: datetime
) -> CloudOperation:
    row = CloudOperation(
        api=api,
        name=name,
        done=False,
        metadata_json=metadata,
        response=None,
        error=None,
        create_time=now,
    )
    session.add(row)
    await session.flush()
    return row


async def operation_page(
    session: AsyncSession, api: str, project: str, location: str, after: str, limit: int
) -> list[CloudOperation]:
    """The operations of one project and location, by name, after the token. The path is a bound
    value."""
    path = f"projects/{project}/locations/{location}/operations/"
    query = (
        select(CloudOperation)
        .where(CloudOperation.api == api, CloudOperation.name.startswith(path, autoescape=True))
        .where(CloudOperation.name > after)
        .order_by(CloudOperation.name)
        .limit(limit)
    )
    return list((await session.execute(query)).scalars())


async def new_upload(
    session: AsyncSession, token: str, project: str, location: str, expires: datetime
) -> CloudFunctionUpload:
    row = CloudFunctionUpload(
        token=token, project=project, location=location, data=None, size=0, expires_at=expires
    )
    session.add(row)
    await session.flush()
    return row


async def upload_row(session: AsyncSession, token: str) -> CloudFunctionUpload | None:
    return await session.get(CloudFunctionUpload, token)


async def drop_expired(session: AsyncSession, now: datetime) -> None:
    """Uploads past their time are removed. A kept upload has no time, so it stays."""
    await session.execute(delete(CloudFunctionUpload).where(CloudFunctionUpload.expires_at < now))


async def keep_upload(session: AsyncSession, token: str) -> None:
    """A function or build uses this source now, so it is kept until that thing is removed."""
    await session.execute(
        update(CloudFunctionUpload)
        .where(CloudFunctionUpload.token == token)
        .values(expires_at=None)
    )


async def drop_upload(session: AsyncSession, token: str) -> None:
    await session.execute(delete(CloudFunctionUpload).where(CloudFunctionUpload.token == token))


def expiry(now: datetime, minutes: int) -> datetime:
    return now + timedelta(minutes=minutes)


async def set_upload_data(session: AsyncSession, token: str, data: bytes) -> None:
    await session.execute(
        update(CloudFunctionUpload)
        .where(CloudFunctionUpload.token == token)
        .values(data=data, size=len(data))
    )
