"""Oracle Queue's work requests. Each admin call that changes something leaves one, already done,
so a client can read its id back. Oracle's own service makes them; here the call makes the row.
"""

from typing import Any

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.topics.oracle_shape import (
    Req,
    after_of,
    limit_of,
    new_id,
    not_found,
    page,
    reply,
    stamp,
)
from app.models import CloudWorkRequest

# The API path of each entity type, for the entity URI a work request lists.
PATHS = {"queue": "queues", "consumerGroup": "consumerGroups"}


async def record(
    req: Req, operation: str, entity: str, ocid: str, action: str, compartment: str | None
) -> str:
    """Leaves one finished work request for this change, and returns its id."""
    work_id = new_id("queueworkrequest")
    resource = {
        "entityType": entity,
        "actionType": action,
        "identifier": ocid,
        "entityUri": f"/20210201/{PATHS[entity]}/{ocid}",
    }
    req.session.add(
        CloudWorkRequest(
            id=work_id,
            scope=req.scope,
            operation=operation,
            compartment_id=compartment,
            resources=[resource],
            logs=[{"message": "The work request succeeded.", "timestamp": stamp(req.now)}],
            created_at=req.now,
        )
    )
    await req.session.flush()
    return work_id


def view(row: CloudWorkRequest) -> dict[str, Any]:
    accepted = stamp(row.created_at)
    return {
        "id": row.id,
        "operationType": row.operation,
        "status": "SUCCEEDED",
        "compartmentId": row.compartment_id,
        "resources": row.resources,
        "percentComplete": 100.0,
        "timeAccepted": accepted,
        "timeStarted": accepted,
        "timeFinished": accepted,
    }


async def _own(req: Req) -> CloudWorkRequest:
    row = await req.session.get(CloudWorkRequest, req.args["workRequestId"])
    if row is None or row.scope != req.scope:
        raise not_found()
    return row


async def get_work_request(req: Req) -> Response:
    return reply(req, 200, view(await _own(req)))


async def get_work_request_logs(req: Req) -> Response:
    return reply(req, 200, {"items": (await _own(req)).logs})


async def get_work_request_errors(req: Req) -> Response:
    await _own(req)
    return reply(req, 200, {"items": []})


async def list_work_requests(req: Req) -> Response:
    limit = limit_of(req)
    query = select(CloudWorkRequest).where(
        CloudWorkRequest.scope == req.scope, CloudWorkRequest.id > after_of(req)
    )
    if "compartmentId" in req.query:
        query = query.where(CloudWorkRequest.compartment_id == req.query["compartmentId"])
    if "workRequestId" in req.query:
        query = query.where(CloudWorkRequest.id == req.query["workRequestId"])
    found = await req.session.execute(query.order_by(CloudWorkRequest.id).limit(limit + 1))
    shown, headers = page(list(found.scalars()), lambda row: row.id, limit)
    return reply(req, 200, {"items": [view(row) for row in shown]}, headers)
