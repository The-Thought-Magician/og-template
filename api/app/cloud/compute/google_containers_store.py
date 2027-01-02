"""Reads and writes of the Cloud Run rows. Each call runs in one transaction, as the server gives
it.

Names are passed as values, never put into the text of a query, so a name cannot change a query.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute.tables_google_containers import (
    CloudRunOperation,
    CloudRunResource,
    CloudRunRevision,
)


async def resource(
    session: AsyncSession, kind: str, project: str, location: str, rid: str
) -> CloudRunResource | None:
    return await session.scalar(
        select(CloudRunResource).where(
            CloudRunResource.kind == kind,
            CloudRunResource.project == project,
            CloudRunResource.location == location,
            CloudRunResource.resource_id == rid,
        )
    )


async def resources(
    session: AsyncSession,
    kind: str,
    project: str,
    location: str,
    after: str,
    prefix: str,
    size: int,
) -> list[CloudRunResource]:
    """Up to size + 1 rows after the token, in name order, that start with the key's prefix."""
    query = select(CloudRunResource).where(
        CloudRunResource.kind == kind,
        CloudRunResource.project == project,
        CloudRunResource.location == location,
        CloudRunResource.resource_id > after,
        CloudRunResource.resource_id.startswith(prefix, autoescape=True),
    )
    query = query.order_by(CloudRunResource.resource_id).limit(size + 1)
    return list((await session.scalars(query)).all())


async def resource_count(session: AsyncSession) -> int:
    """Every service, worker pool and job, across all projects, for the server's total."""
    return int(await session.scalar(select(func.count()).select_from(CloudRunResource)) or 0)


async def revisions(
    session: AsyncSession, kind: str, project: str, location: str, rid: str
) -> list[CloudRunRevision]:
    query = select(CloudRunRevision).where(
        CloudRunRevision.kind == kind,
        CloudRunRevision.project == project,
        CloudRunRevision.location == location,
        CloudRunRevision.resource_id == rid,
    )
    return list((await session.scalars(query.order_by(CloudRunRevision.number))).all())


async def revision(
    session: AsyncSession, kind: str, project: str, location: str, rid: str, revision_id: str
) -> CloudRunRevision | None:
    return await session.scalar(
        select(CloudRunRevision).where(
            CloudRunRevision.kind == kind,
            CloudRunRevision.project == project,
            CloudRunRevision.location == location,
            CloudRunRevision.resource_id == rid,
            CloudRunRevision.revision_id == revision_id,
        )
    )


async def used_ports(session: AsyncSession) -> set[int]:
    """The host ports that running revisions hold, across all services and worker pools."""
    found = await session.scalars(
        select(CloudRunRevision.host_port).where(CloudRunRevision.host_port.is_not(None))
    )
    return {port for port in found.all() if port is not None}


async def operation(
    session: AsyncSession, project: str, location: str, op_id: str
) -> CloudRunOperation | None:
    return await session.scalar(
        select(CloudRunOperation).where(
            CloudRunOperation.project == project,
            CloudRunOperation.location == location,
            CloudRunOperation.op_id == op_id,
        )
    )


async def operations(
    session: AsyncSession, project: str, location: str, owner: str, after: str, size: int
) -> list[CloudRunOperation]:
    """The operations a key made, by ID, up to size + 1 of them after the token."""
    query = select(CloudRunOperation).where(
        CloudRunOperation.project == project,
        CloudRunOperation.location == location,
        CloudRunOperation.owner_prefix == owner,
        CloudRunOperation.op_id > after,
    )
    query = query.order_by(CloudRunOperation.op_id).limit(size + 1)
    return list((await session.scalars(query)).all())


def new_resource(
    *,
    kind: str,
    project: str,
    location: str,
    resource_id: str,
    uid: str,
    body: dict[str, Any],
    etag: str,
    owner: str,
    latest: str,
    when: datetime,
) -> CloudRunResource:
    return CloudRunResource(
        kind=kind,
        project=project,
        location=location,
        resource_id=resource_id,
        uid=uid,
        body=body,
        generation=1,
        etag=etag,
        owner_prefix=owner,
        latest_revision=latest,
        create_time=when,
        update_time=when,
    )


def new_revision(
    *,
    kind: str,
    project: str,
    location: str,
    resource_id: str,
    revision_id: str,
    uid: str,
    number: int,
    body: dict[str, Any],
    extra: dict[str, Any],
    when: datetime,
) -> CloudRunRevision:
    return CloudRunRevision(
        kind=kind,
        project=project,
        location=location,
        resource_id=resource_id,
        revision_id=revision_id,
        uid=uid,
        number=number,
        body=body,
        extra=extra,
        running=False,
        container="",
        host_port=None,
        create_time=when,
    )


def new_operation(
    *,
    project: str,
    location: str,
    op_id: str,
    target: str,
    owner: str,
    body: dict[str, Any],
    when: datetime,
) -> CloudRunOperation:
    return CloudRunOperation(
        project=project,
        location=location,
        op_id=op_id,
        target=target,
        owner_prefix=owner,
        body=body,
        create_time=when,
    )
