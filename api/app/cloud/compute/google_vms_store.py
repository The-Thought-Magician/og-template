"""Rows of Compute Engine instances and zone operations: finding, counting and paging them, and the
JSON of an
operation. Every call runs in its caller's transaction, so a refusal leaves no row behind.
"""

import hashlib
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute.google_vms_spec import BASE
from app.cloud.compute.tables_google_vms import CloudGceInstance, CloudGceOperation
from app.cloud.topics import google_values as v

DEFAULT_PAGE = 500
MAX_PAGE = 500


async def instance_of(
    session: AsyncSession, project: str, zone: str, name: str
) -> CloudGceInstance | None:
    return await session.scalar(
        select(CloudGceInstance).where(
            CloudGceInstance.project == project,
            CloudGceInstance.zone == zone,
            CloudGceInstance.name == name,
        )
    )


async def instances_in(
    session: AsyncSession, project: str, zone: str | None
) -> list[CloudGceInstance]:
    """Every instance of a project, or of one zone, in zone and name order."""
    query = select(CloudGceInstance).where(CloudGceInstance.project == project)
    if zone is not None:
        query = query.where(CloudGceInstance.zone == zone)
    rows = await session.scalars(query.order_by(CloudGceInstance.zone, CloudGceInstance.name))
    return list(rows)


async def count_instances(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(CloudGceInstance)) or 0)


def page_of(items: list[Any], key: Any, query: dict[str, str]) -> tuple[list[Any], dict[str, str]]:
    """Cuts one page after `pageToken`. The token is the last key shown, so a page never repeats or
    skips."""
    token = query.get("pageToken", "")
    if token:
        items = [item for item in items if key(item) > token]
    size = DEFAULT_PAGE
    if "maxResults" in query:
        try:
            size = v.whole(int(query["maxResults"]), "maxResults", 1, MAX_PAGE, DEFAULT_PAGE)
        except ValueError:
            raise v.bad("maxResults is a whole number.") from None
    if len(items) <= size:
        return items, {}
    shown = items[:size]
    return shown, {"nextPageToken": key(shown[-1])}


def _numeric_id(name: str) -> str:
    return str(int(hashlib.sha256(name.encode()).hexdigest()[:15], 16))


def new_operation(
    session: AsyncSession,
    project: str,
    zone: str,
    operation_type: str,
    target_name: str,
    target_link: str,
) -> CloudGceOperation:
    """A zone operation that is DONE when written: every call on this machine finishes before it
    answers."""
    row = CloudGceOperation(
        name=f"operation-{uuid.uuid4().hex}",
        project=project,
        zone=zone,
        operation_type=operation_type,
        target_link=target_link,
        target_name=target_name,
        status="DONE",
    )
    session.add(row)
    return row


def operation_json(row: CloudGceOperation, now: datetime) -> dict[str, Any]:
    stamp = v.stamp(now)
    zone_link = f"{BASE}/projects/{row.project}/zones/{row.zone}"
    return {
        "kind": "compute#operation",
        "id": _numeric_id(row.name),
        "name": row.name,
        "zone": zone_link,
        "operationType": row.operation_type,
        "targetLink": row.target_link,
        "targetId": _numeric_id(row.target_link or row.name),
        "status": row.status,
        "statusMessage": "",
        "user": "",
        "progress": 100,
        "insertTime": stamp,
        "startTime": stamp,
        "endTime": stamp,
        "selfLink": f"{zone_link}/operations/{row.name}",
    }


async def operation_of(
    session: AsyncSession, project: str, zone: str, name: str
) -> CloudGceOperation | None:
    row = await session.get(CloudGceOperation, name)
    if row is None or row.project != project or row.zone != zone:
        return None
    return row


async def operations_in(session: AsyncSession, project: str, zone: str) -> list[CloudGceOperation]:
    rows = await session.scalars(
        select(CloudGceOperation)
        .where(CloudGceOperation.project == project, CloudGceOperation.zone == zone)
        .order_by(CloudGceOperation.name)
    )
    return list(rows)
