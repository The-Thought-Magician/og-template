"""Work requests of the gateway and load balancer changes, as Oracle's calls shape them. Each change
writes its work request as SUCCEEDED when it is done, so a work request is never running, has no
errors, and has its log lines empty. A finished work request cannot be cancelled.

The same handlers answer the gateway's calls (`/workRequests`) and the balancer's calls
(`/loadBalancerWorkRequests` and `/loadBalancers/{id}/workRequests`)."""

from typing import Any

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.network import oracle_common as common
from app.cloud.network.tables_oracle import NetworkOracleWork
from app.cloud.topics.oracle_shape import Req, conflict, refuse_sorting, reply

SWITCH_GATEWAYS = ("oracle_network_gateways_enabled", "ORACLE_NETWORK_GATEWAYS_ENABLED")
SWITCH_BALANCERS = ("oracle_network_balancers_enabled", "ORACLE_NETWORK_BALANCERS_ENABLED")
Doc = dict[str, Any]


def _doc(row: Any) -> Doc:
    """A work request as Oracle shows it: its operation, its state and the resource it changed."""
    logs = row.doc.get("logs", [])
    return {
        "id": row.id,
        "operationType": row.operation,
        "status": row.status,
        "percentComplete": 100.0,
        "timeAccepted": row.doc.get("timeAccepted"),
        "timeStarted": row.doc.get("timeAccepted"),
        "timeFinished": row.doc.get("timeAccepted"),
        "resources": [
            {
                "entityType": row.operation.split("_", 1)[-1].lower(),
                "identifier": row.resource_id,
                "actionType": "UPDATED",
            }
        ],
        "logCount": len(logs),
    }


async def _row(req: Req, work_id: str) -> Any:
    return await common.find(req.session, NetworkOracleWork, req.scope, work_id, req.who)


async def get_work_request(req: Req) -> Response:
    common.switched_on(*SWITCH_GATEWAYS)
    return reply(req, 200, _doc(await _row(req, req.args["workRequestId"])))


async def list_work_requests(req: Req) -> Response:
    common.switched_on(*SWITCH_GATEWAYS)
    return await _list(req, None)


async def get_balancer_work_request(req: Req) -> Response:
    common.switched_on(*SWITCH_BALANCERS)
    return reply(req, 200, _doc(await _row(req, req.args["workRequestId"])))


async def list_balancer_work_requests(req: Req) -> Response:
    common.switched_on(*SWITCH_BALANCERS)
    return await _list(req, req.args.get("loadBalancerId"))


async def _list(req: Req, balancer: str | None) -> Response:
    refuse_sorting(req)
    query = select(NetworkOracleWork).where(NetworkOracleWork.tenancy == req.scope)
    if balancer is not None:
        query = query.where(NetworkOracleWork.resource_id == balancer)
    if "resourceId" in req.query:
        query = query.where(NetworkOracleWork.resource_id == req.query["resourceId"])
    rows = await req.session.execute(query)
    found = [row for row in rows.scalars() if await common.visible(req.session, req.who, row)]
    shown, headers = common.page_of(req, found, lambda row: row.id)
    return reply(req, 200, [_doc(row) for row in shown], headers)


async def list_logs(req: Req) -> Response:
    common.switched_on(*SWITCH_GATEWAYS)
    row = await _row(req, req.args["workRequestId"])
    return reply(req, 200, list(row.doc.get("logs", [])))


async def list_errors(req: Req) -> Response:
    common.switched_on(*SWITCH_GATEWAYS)
    row = await _row(req, req.args["workRequestId"])
    return reply(req, 200, list(row.doc.get("errors", [])))


async def cancel_work_request(req: Req) -> Response:
    common.switched_on(*SWITCH_GATEWAYS)
    await _row(req, req.args["workRequestId"])
    raise conflict("A finished work request cannot be cancelled.")
