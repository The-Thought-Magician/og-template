"""The work requests of container instances: read one, its log and its errors, and list them.

A key sees the work requests of the instances whose display names start with its prefix, and of no
other tenancy. The list takes the same paging as the rest of the service.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.sql.elements import ColumnElement
from starlette.responses import Response

from app.cloud.compute import oracle_containers_views as view
from app.cloud.compute.tables_oracle_containers import CloudOciWorkRequest
from app.cloud.topics.oracle_shape import (
    Req,
    after_of,
    invalid,
    limit_of,
    not_found,
    page,
    refuse_sorting,
    reply,
)

STATUSES = frozenset({"ACCEPTED", "IN_PROGRESS", "FAILED", "SUCCEEDED", "CANCELING", "CANCELED"})


async def _own(req: Req, work_ident: str) -> CloudOciWorkRequest:
    row = await req.session.get(CloudOciWorkRequest, work_ident)
    prefix = req.caller.container_prefix
    if row is None or row.scope != req.scope or prefix is None or not row.name.startswith(prefix):
        raise not_found()
    return row


async def get_work_request(req: Req) -> Response:
    return reply(req, 200, view.work(await _own(req, req.args["workRequestId"])))


async def get_work_request_logs(req: Req) -> Response:
    row = await _own(req, req.args["workRequestId"])
    return reply(req, 200, {"items": row.logs})


async def get_work_request_errors(req: Req) -> Response:
    row = await _own(req, req.args["workRequestId"])
    return reply(req, 200, {"items": row.errors})


async def list_work_requests(req: Req) -> Response:
    refuse_sorting(req)
    if "compartmentId" not in req.query:
        raise invalid("compartmentId is required.")
    if "availabilityDomain" in req.query:
        raise invalid("Work requests are not kept by availability domain on this machine.")
    prefix = req.caller.container_prefix
    if prefix is None:
        return reply(req, 200, {"items": []})
    filters: list[ColumnElement[bool]] = [
        CloudOciWorkRequest.scope == req.scope,
        CloudOciWorkRequest.compartment_id == req.query["compartmentId"],
        CloudOciWorkRequest.name.startswith(prefix, autoescape=True),
        CloudOciWorkRequest.id > after_of(req),
    ]
    if "workRequestId" in req.query:
        filters.append(CloudOciWorkRequest.id == req.query["workRequestId"])
    if "status" in req.query:
        if req.query["status"] not in STATUSES:
            raise invalid("status is not a status of a work request.")
        filters.append(CloudOciWorkRequest.status == req.query["status"])
    if "resourceId" in req.query:
        filters.append(
            CloudOciWorkRequest.resources.contains([{"identifier": req.query["resourceId"]}])
        )
    found = await req.session.execute(
        select(CloudOciWorkRequest)
        .where(*filters)
        .order_by(CloudOciWorkRequest.id)
        .limit(limit_of(req) + 1)
    )
    shown, headers = page(list(found.scalars()), lambda row: row.id, limit_of(req))
    return reply(req, 200, {"items": [view.work(row) for row in shown]}, headers)
