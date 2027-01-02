"""API Gateway's gateways and deployments, as Oracle's calls shape them. A gateway is the front of a
set of deployments; a deployment holds the routes and answers through the proxy (oracle_proxy.py).

A change answers 202 with its work request, and the change is done when the answer is sent. The
gateway's subnets, certificates, caches, policies and locks are not built, so a call that sends
them is refused. The gateway's hostname is a name of our own, under the host suffix of settings."""

from typing import Any

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.network import oracle_common as common
from app.cloud.network import oracle_proxy, oracle_specs
from app.cloud.network.settings_oracle import oracle_network_settings
from app.cloud.network.tables_oracle import NetworkOracleDeployment, NetworkOracleGateway
from app.cloud.topics.oracle_shape import (
    Req,
    conflict,
    invalid,
    new_id,
    refuse_sorting,
    reply,
    stamp,
    tags_of,
    text_of,
)

SWITCH = ("oracle_network_gateways_enabled", "ORACLE_NETWORK_GATEWAYS_ENABLED")
ENDPOINTS = frozenset({"PUBLIC", "PRIVATE"})
GATEWAY_OPTIONS = (
    "subnetId",
    "networkSecurityGroupIds",
    "certificateId",
    "caBundles",
    "responseCacheDetails",
    "ipv6AddressConfiguration",
    "ipv4AddressConfiguration",
    "locks",
)
GATEWAY_OPTIONS_SENTENCE = (
    "Gateway subnets, certificates, CA bundles, caches, IP settings and locks"
)
LOCKS_SENTENCE = "Resource locks"
Doc = dict[str, Any]


def _local() -> bool:
    """Whether a route may point at a loopback or private address, from the settings."""
    return oracle_network_settings().oracle_network_local_targets


def _hostname(gateway_id: str) -> str:
    tail = gateway_id.rsplit(".", 1)[-1][-12:]
    return f"gw-{tail}.{oracle_network_settings().oracle_network_host_suffix}"


def _gateway_doc(req: Req, body: Doc, gateway_id: str) -> Doc:
    name = common.display_name(body, required=True)
    compartment = text_of(body, "compartmentId", required=True)
    endpoint = text_of(body, "endpointType") or "PUBLIC"
    if endpoint not in ENDPOINTS:
        raise invalid("The endpointType must be PUBLIC or PRIVATE.")
    common.refuse_fields(body, GATEWAY_OPTIONS, GATEWAY_OPTIONS_SENTENCE)
    freeform, defined = tags_of(body)
    now = stamp(req.now)
    return {
        "id": gateway_id,
        "displayName": name,
        "compartmentId": compartment,
        "endpointType": endpoint,
        "subnetId": None,
        "networkSecurityGroupIds": [],
        "timeCreated": now,
        "timeUpdated": now,
        "lifecycleState": "ACTIVE",
        "lifecycleDetails": "",
        "locks": [],
        "hostname": _hostname(gateway_id),
        "certificateId": None,
        "ipAddresses": [],
        "caBundles": [],
        "ipMode": "IPV4",
        "freeformTags": freeform,
        "definedTags": defined,
        "systemTags": {},
    }


async def _gateway_row(req: Req, gateway_id: str, *, lock: bool = False) -> NetworkOracleGateway:
    if lock:
        return await common.find_locked(
            req.session, NetworkOracleGateway, req.scope, gateway_id, req.who
        )
    return await common.find(req.session, NetworkOracleGateway, req.scope, gateway_id, req.who)


async def create_gateway(req: Req) -> Response:
    common.switched_on(*SWITCH)
    body = req.body
    # The name is checked first, so a missing one is a 400 and not a "not found" for the key.
    common.refuse_outside(req.who, common.display_name(body, required=True))
    gateway_id = new_id("apigateway")
    doc = _gateway_doc(req, body, gateway_id)
    req.session.add(NetworkOracleGateway(id=gateway_id, tenancy=req.scope, doc=doc))
    work_id = await common.work(req.session, req, "CREATE_GATEWAY", gateway_id)
    return reply(req, 202, doc, {"opc-work-request-id": work_id})


async def get_gateway(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _gateway_row(req, req.args["gatewayId"])
    return reply(req, 200, row.doc)


async def list_gateways(req: Req) -> Response:
    common.switched_on(*SWITCH)
    refuse_sorting(req)
    rows = (
        await req.session.execute(
            select(NetworkOracleGateway).where(NetworkOracleGateway.tenancy == req.scope)
        )
    ).scalars()
    found = [
        row
        for row in rows
        if _matches(req, row.doc) and common.may(req.who, row.doc.get("displayName"))
    ]
    shown, headers = common.page_of(req, found, lambda row: row.id)
    # ListGateways answers a GatewayCollection: its gateways are under "items".
    return reply(req, 200, {"items": [row.doc for row in shown]}, headers)


def _matches(req: Req, doc: Doc) -> bool:
    """The filters of a list: compartment, name and state, when the call sends them."""
    checks = {"compartmentId": "compartmentId", "displayName": "displayName"}
    for query, field in checks.items():
        if query in req.query and doc.get(field) != req.query[query]:
            return False
    state = req.query.get("lifecycleState")
    return state is None or doc.get("lifecycleState") == state


async def update_gateway(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _gateway_row(req, req.args["gatewayId"], lock=True)
    body = req.body
    common.refuse_fields(body, GATEWAY_OPTIONS, GATEWAY_OPTIONS_SENTENCE)
    doc = dict(row.doc)
    if "displayName" in body:
        name = common.display_name(body, required=True)
        common.refuse_outside(req.who, name)
        doc["displayName"] = name
    if "freeformTags" in body or "definedTags" in body:
        doc["freeformTags"], doc["definedTags"] = tags_of(body)
    doc["timeUpdated"] = stamp(req.now)
    row.doc = doc
    work_id = await common.work(req.session, req, "UPDATE_GATEWAY", row.id)
    return reply(req, 202, doc, {"opc-work-request-id": work_id})


async def delete_gateway(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _gateway_row(req, req.args["gatewayId"], lock=True)
    users = await req.session.execute(
        select(NetworkOracleDeployment.id).where(NetworkOracleDeployment.gateway_id == row.id)
    )
    if users.first() is not None:
        raise conflict("The gateway still has deployments: delete them first.")
    await req.session.delete(row)
    work_id = await common.work(req.session, req, "DELETE_GATEWAY", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def change_gateway_compartment(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _gateway_row(req, req.args["gatewayId"], lock=True)
    doc = dict(row.doc)
    doc["compartmentId"] = text_of(req.body, "compartmentId", required=True)
    row.doc = doc
    work_id = await common.work(req.session, req, "CHANGE_GATEWAY_COMPARTMENT", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def gateway_lock(req: Req) -> Response:
    common.switched_on(*SWITCH)
    raise common.not_built(LOCKS_SENTENCE)


def _deployment_doc(req: Req, body: Doc, deployment_id: str, gateway: Doc) -> Doc:
    name = common.display_name(body, required=True)
    compartment = text_of(body, "compartmentId", required=True)
    prefix = oracle_specs.check_prefix(body.get("pathPrefix", "/"))
    spec = oracle_specs.normalize(body.get("specification"), _local())
    common.refuse_fields(body, ("locks",), LOCKS_SENTENCE)
    freeform, defined = tags_of(body)
    now = stamp(req.now)
    return {
        "id": deployment_id,
        "displayName": name,
        "gatewayId": gateway["id"],
        "compartmentId": compartment,
        "pathPrefix": prefix or "/",
        "endpoint": oracle_proxy.endpoint(gateway["id"], deployment_id, prefix),
        "specification": spec,
        "timeCreated": now,
        "timeUpdated": now,
        "lifecycleState": "ACTIVE",
        "lifecycleDetails": "",
        "locks": [],
        "freeformTags": freeform,
        "definedTags": defined,
        "systemTags": {},
    }


async def _deployment_row(req: Req, key: str, *, lock: bool = False) -> NetworkOracleDeployment:
    if lock:
        return await common.find_locked(
            req.session, NetworkOracleDeployment, req.scope, key, req.who
        )
    return await common.find(req.session, NetworkOracleDeployment, req.scope, key, req.who)


async def _check_prefix_free(req: Req, gateway_id: str, prefix: str, own: str | None) -> None:
    rows = await req.session.execute(
        select(NetworkOracleDeployment).where(NetworkOracleDeployment.gateway_id == gateway_id)
    )
    for row in rows.scalars():
        same = oracle_specs.check_prefix(row.doc["pathPrefix"]) == prefix
        if same and row.id != own:
            raise conflict("Another deployment of this gateway has this path prefix.")


async def create_deployment(req: Req) -> Response:
    common.switched_on(*SWITCH)
    body = req.body
    gateway_id = text_of(body, "gatewayId", required=True) or ""
    gateway = await _gateway_row(req, gateway_id)
    deployment_id = new_id("apideployment")
    doc = _deployment_doc(req, body, deployment_id, gateway.doc)
    await _check_prefix_free(req, gateway_id, oracle_specs.check_prefix(doc["pathPrefix"]), None)
    req.session.add(
        NetworkOracleDeployment(id=deployment_id, tenancy=req.scope, gateway_id=gateway_id, doc=doc)
    )
    work_id = await common.work(req.session, req, "CREATE_DEPLOYMENT", deployment_id)
    return reply(req, 202, doc, {"opc-work-request-id": work_id})


async def get_deployment(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _deployment_row(req, req.args["deploymentId"])
    return reply(req, 200, row.doc)


async def list_deployments(req: Req) -> Response:
    common.switched_on(*SWITCH)
    refuse_sorting(req)
    query = select(NetworkOracleDeployment).where(NetworkOracleDeployment.tenancy == req.scope)
    if "gatewayId" in req.query:
        query = query.where(NetworkOracleDeployment.gateway_id == req.query["gatewayId"])
    rows = (await req.session.execute(query)).scalars()
    found = [
        row
        for row in rows
        if _matches(req, row.doc) and await common.visible(req.session, req.who, row)
    ]
    shown, headers = common.page_of(req, found, lambda row: row.id)
    return reply(req, 200, [row.doc for row in shown], headers)


async def update_deployment(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _deployment_row(req, req.args["deploymentId"], lock=True)
    body = req.body
    doc = dict(row.doc)
    if "displayName" in body:
        doc["displayName"] = common.display_name(body, required=True)
    if "specification" in body:
        doc["specification"] = oracle_specs.normalize(body["specification"], _local())
    if "freeformTags" in body or "definedTags" in body:
        doc["freeformTags"], doc["definedTags"] = tags_of(body)
    doc["timeUpdated"] = stamp(req.now)
    row.doc = doc
    work_id = await common.work(req.session, req, "UPDATE_DEPLOYMENT", row.id)
    return reply(req, 202, doc, {"opc-work-request-id": work_id})


async def delete_deployment(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _deployment_row(req, req.args["deploymentId"], lock=True)
    await req.session.delete(row)
    await req.session.flush()
    work_id = await common.work(req.session, req, "DELETE_DEPLOYMENT", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def change_deployment_compartment(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _deployment_row(req, req.args["deploymentId"], lock=True)
    doc = dict(row.doc)
    doc["compartmentId"] = text_of(req.body, "compartmentId", required=True)
    row.doc = doc
    work_id = await common.work(req.session, req, "CHANGE_DEPLOYMENT_COMPARTMENT", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def deployment_lock(req: Req) -> Response:
    common.switched_on(*SWITCH)
    raise common.not_built(LOCKS_SENTENCE)
