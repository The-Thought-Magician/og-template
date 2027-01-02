"""The rows of container instances and their work requests: finding them for a key, listing them in
pages, and leaving one work request per change.

Every read goes through the tenancy of the key and the key's name prefix, so a row of another
tenancy or another prefix reads as not found, the cloud's own answer for a thing one may not use.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.sql.elements import ColumnElement

from app.cloud.compute.oracle_containers_common import may, resource
from app.cloud.compute.tables_oracle_containers import (
    CloudOciContainerInstance,
    CloudOciWorkRequest,
)
from app.cloud.topics.oracle_shape import Req, after_of, limit_of, not_found, page, stamp

# A retry token is kept for a day, as the cloud keeps it.
RETRY_SECONDS = 86400


async def instance_of(req: Req, ocid: str) -> CloudOciContainerInstance:
    row = await req.session.get(CloudOciContainerInstance, ocid)
    if row is None or row.scope != req.scope or not may(req.caller, row.display_name):
        raise not_found()
    return row


async def container_of(req: Req, container_id: str) -> CloudOciContainerInstance:
    found = await req.session.execute(
        select(CloudOciContainerInstance).where(
            CloudOciContainerInstance.container_id == container_id
        )
    )
    row = found.scalar_one_or_none()
    if row is None or row.scope != req.scope or not may(req.caller, row.display_name):
        raise not_found()
    return row


async def live_count(req: Req) -> int:
    """Instances of this tenancy that are not deleted: the ones the machine keeps at once."""
    count = await req.session.scalar(
        select(func.count())
        .select_from(CloudOciContainerInstance)
        .where(
            CloudOciContainerInstance.scope == req.scope,
            CloudOciContainerInstance.lifecycle_state != "DELETED",
        )
    )
    return int(count or 0)


async def replay_of(req: Req, token: str) -> CloudOciContainerInstance | None:
    """The instance a create with this retry token made within the last day, the newest if several
    did.

    A token can be reused after a day, so several rows may hold it; only the recent ones count.
    """
    found = await req.session.execute(
        select(CloudOciContainerInstance)
        .where(
            CloudOciContainerInstance.scope == req.scope,
            CloudOciContainerInstance.retry_token == token,
            CloudOciContainerInstance.retry_at >= req.now - timedelta(seconds=RETRY_SECONDS),
        )
        .order_by(CloudOciContainerInstance.retry_at.desc())
        .limit(1)
    )
    return found.scalars().first()


async def list_instances(
    req: Req, filters: list[ColumnElement[bool]]
) -> tuple[list[CloudOciContainerInstance], dict[str, str]]:
    """One page of instances of this tenancy that the key may use, in id order, with the filters
    given."""
    prefix = req.caller.container_prefix
    if prefix is None:
        return [], {}
    query = select(CloudOciContainerInstance).where(
        CloudOciContainerInstance.scope == req.scope,
        CloudOciContainerInstance.id > after_of(req),
        CloudOciContainerInstance.display_name.startswith(prefix, autoescape=True),
        *filters,
    )
    found = await req.session.execute(
        query.order_by(CloudOciContainerInstance.id).limit(limit_of(req) + 1)
    )
    return page(list(found.scalars()), lambda row: row.id, limit_of(req))


def new_work(
    req: Req,
    operation: str,
    name: str,
    compartment: str,
    kind: str,
    action: str,
    ident: str,
    work_ident: str,
) -> CloudOciWorkRequest:
    """One work request, accepted now. `name` is the display name of the instance it is about.

    The caller finishes it with `finish_work` before it answers.
    """
    row = CloudOciWorkRequest(
        id=work_ident,
        scope=req.scope,
        name=name,
        operation=operation,
        compartment_id=compartment,
        status="ACCEPTED",
        percent_complete=0.0,
        resources=[resource(kind, action, ident)],
        logs=[{"message": "The work request was accepted.", "timestamp": stamp(req.now)}],
        errors=[],
        time_accepted=req.now,
    )
    req.session.add(row)
    return row


def finish_work(
    row: CloudOciWorkRequest, now: datetime, error: str | None, code: str = "InternalServerError"
) -> None:
    """Ends a work request: succeeded, or failed with the cloud's code and the plain sentence."""
    row.time_started = row.time_started or now
    row.time_finished = now
    if error is None:
        row.status = "SUCCEEDED"
        row.percent_complete = 100.0
        row.logs = [*row.logs, {"message": "The work request succeeded.", "timestamp": stamp(now)}]
        return
    row.status = "FAILED"
    row.errors = [*row.errors, {"code": code, "message": error, "timestamp": stamp(now)}]
    row.logs = [*row.logs, {"message": error, "timestamp": stamp(now)}]
