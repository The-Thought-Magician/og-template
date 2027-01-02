"""Azure API Management services (`Microsoft.ApiManagement/service`, api-version 2024-05-01).

A service is one gateway on this server. Its APIs and operations are in azure_apim_apis.py, and
the proxy serves them on its own port under the gateway name of the service. A service is made
at once, so its provisioning state is "Succeeded" when the call answers.

Calls this server cannot run (backup, restore, SKU lists, virtual networks, custom domains and
policies) are refused with a plain sentence. Nothing is kept and ignored.
"""

import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.network import azure_apim_apis as apis
from app.cloud.network import azure_arm as arm
from app.cloud.network.settings_amazon import network_settings
from app.cloud.network.settings_azure import azure_network_settings
from app.cloud.network.tables_azure import AzureService

VERSION = "2024-05-01"
KIND = "Microsoft.ApiManagement/service"
SERVICE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,48}[A-Za-z0-9]")
EMAIL = re.compile(r"[^@\s]{1,200}@[^@\s]{1,200}\.[^@\s]{1,60}")
SKUS = frozenset(
    {"Developer", "Standard", "Premium", "Basic", "Consumption", "BasicV2", "StandardV2"}
)
STORED = frozenset(
    {
        "publisherEmail",
        "publisherName",
        "notificationSenderEmail",
        "customProperties",
        "publicNetworkAccess",
    }
)
READ_ONLY = frozenset(
    {
        "gatewayUrl",
        "gatewayRegionalUrl",
        "portalUrl",
        "managementApiUrl",
        "scmUrl",
        "developerPortalUrl",
        "provisioningState",
        "targetProvisioningState",
        "createdAtUtc",
        "publicIPAddresses",
        "privateIPAddresses",
        "outboundPublicIPAddresses",
        "natGatewayState",
        "platformVersion",
        "legacyPortalStatus",
        "developerPortalStatus",
        "privateEndpointConnections",
    }
)
# Settings that are accepted only when they say "off", because the server has them off.
OFF_OK = frozenset({"enableClientCertificate", "disableGateway", "restore"})
REQUIRED = ("publisherEmail", "publisherName")
SERVICE_TOP = frozenset({"location", "tags", "properties", "sku"})
BAD_EMAIL = "publisherEmail is an email address."
BAD_SKU = "This SKU is not run on this server, so it is refused."
ONE_UNIT = "One unit of a SKU runs on this server, so capacity must be 1."
FULL = "This server already holds the most API Management services it may hold."
NOT_BUILT = "This call is not built on this server, so it is refused."


async def run(call: Call, caller: auth.Caller, route: arm.Route, query: dict[str, str]) -> Response:
    """Answers one call on a service, or on its APIs and operations."""
    arm.enabled("network_gateways_enabled")
    arm.check_version(query, frozenset({VERSION}))
    arm.check_scope(route)
    if route.subscription is None or not route.rest or route.rest[0].lower() != "service":
        raise arm.unknown_call()
    rest = route.rest[1:]
    method = call.request.method
    if not rest:
        if method != "GET":
            raise arm.unknown_call()
        return await _list(call, caller, route, query)
    name = rest[0]
    if len(rest) == 1:
        return await _service(call, caller, route, name, method)
    if rest[1].lower() == "apis":
        return await apis.run(call, caller, route, name, rest[2:])
    # Backup, restore, SKU lists, policies and the rest of the service's own calls.
    raise Refused("NotSupported", NOT_BUILT, 400)


def gateway_url(name: str) -> str:
    """The gateway address on our proxy: its port, and the service name in the path, because the
    proxy routes by path (see azure_routes.py). Each API is called under it by its id."""
    port = network_settings().network_proxy_port
    return f"http://127.0.0.1:{port}/gateway/{name.lower()}"


def _stored(props: Mapping[str, Any]) -> dict[str, Any]:
    """The settings of a service this server keeps. Anything else is refused, not dropped."""
    out: dict[str, Any] = {}
    for key, value in props.items():
        if key in READ_ONLY:
            continue
        if key in OFF_OK and not value:
            continue
        if key == "virtualNetworkType" and value in (None, "None"):
            continue
        if key not in STORED:
            raise Refused("NotSupported", f"{key} is not run on this server.", 400)
        out[key] = value
    return out


def _check_required(props: Mapping[str, Any]) -> None:
    for key in REQUIRED:
        if not isinstance(props.get(key), str) or not props[key]:
            raise Refused("InvalidRequestContent", f"{key} is required.", 400)
    if not EMAIL.fullmatch(str(props["publisherEmail"])):
        raise Refused("InvalidRequestContent", BAD_EMAIL, 400)


def _sku(value: object) -> dict[str, Any]:
    """The SKU: one of the names this server runs, with one unit."""
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", "sku is a JSON object with a name.", 400)
    name = value.get("name")
    if name not in SKUS:
        raise Refused("NotSupported", BAD_SKU, 400)
    if value.get("capacity", 1) != 1:
        raise Refused("NotSupported", ONE_UNIT, 400)
    return {"name": name, "capacity": 1}


async def _row(session: AsyncSession, route: arm.Route, name: str) -> AzureService:
    row = await session.get(AzureService, name.lower())
    if row is None or not arm.in_scope(row.subscription, row.resource_group, route):
        raise arm.not_found("API Management service")
    return row


def _body(row: AzureService) -> dict[str, Any]:
    """A service as Azure shows it, with its gateway address and its state."""
    rid = arm.resource_id(row.subscription, row.resource_group, KIND, row.name)
    properties = dict(row.properties or {}) | {
        "gatewayUrl": gateway_url(row.name),
        "provisioningState": "Succeeded",
        "targetProvisioningState": "Succeeded",
    }
    body = arm.envelope(KIND, rid, row.name, row.location, row.etag, properties, row.tags)
    body["sku"] = dict(row.sku or {})
    return body


async def _list(
    call: Call, caller: auth.Caller, route: arm.Route, query: dict[str, str]
) -> Response:
    sub, group = arm.list_scope(route)
    assert sub is not None, "run() checks the subscription before a list"
    stmt = select(AzureService).order_by(AzureService.key)
    stmt = stmt.where(func.lower(AzureService.subscription) == sub)
    if group is not None:
        stmt = stmt.where(func.lower(AzureService.resource_group) == group)
    rows = (await call.session.scalars(stmt)).all()
    items = [_body(row) for row in rows if caller.may_use_network(row.name)]
    return arm.reply(call, arm.page(call, items, query))


async def _service(
    call: Call, caller: auth.Caller, route: arm.Route, name: str, method: str
) -> Response:
    arm.check_name(name, SERVICE_NAME, "API Management service")
    arm.may_use(caller, name)
    if method == "PUT":
        return await _put(call, caller, route, name)
    if method == "PATCH":
        return await _patch(call, route, name)
    if method not in ("GET", "DELETE"):
        raise arm.unknown_call()
    row = await _row(call.session, route, name)
    if method == "GET":
        return arm.reply(call, _body(row))
    arm.condition(call.request.headers, row.etag)
    await call.session.delete(row)
    return arm.empty(call, 200)


async def _put(call: Call, caller: auth.Caller, route: arm.Route, name: str) -> Response:
    if route.group is None:
        raise arm.unknown_call()
    session = call.session
    body = arm.body_of(call, SERVICE_TOP)
    location = arm.check_location(body)
    sku = _sku(body.get("sku"))
    props = _stored(arm.properties_of(body))
    _check_required(props)
    key = name.lower()
    row = await session.get(AzureService, key)
    if row is not None and not arm.in_scope(row.subscription, row.resource_group, route):
        raise Refused("Conflict", "A service with this name already exists on this server.", 409)
    arm.condition(call.request.headers, row.etag if row is not None else None)
    if row is None:
        await _check_room(session)
        row = AzureService(
            key=key,
            name=name,
            subscription=route.subscription or "",
            resource_group=route.group,
            location=location,
            sku=sku,
            properties=props,
            etag=arm.new_etag(),
            tags=arm.tags_of(body),
        )
        session.add(row)
        status = 201
    else:
        row.sku, row.properties, row.location = sku, props, location
        row.tags = arm.tags_of(body)
        row.etag = arm.new_etag()
        status = 200
    await session.flush()
    return arm.reply(call, _body(row), status, row.etag)


async def _patch(call: Call, route: arm.Route, name: str) -> Response:
    """Changes what the body sends and keeps the rest; the result is checked as a whole."""
    row = await _row(call.session, route, name)
    arm.condition(call.request.headers, row.etag)
    body = arm.body_of(call, SERVICE_TOP)
    # A PATCH that names another location would be ignored, so it is refused here.
    arm.check_location(body)
    merged = dict(row.properties or {}) | _stored(arm.properties_of(body))
    _check_required(merged)
    if "sku" in body:
        row.sku = _sku(body["sku"])
    if "tags" in body:
        row.tags = arm.tags_of(body)
    row.properties = merged
    row.etag = arm.new_etag()
    await call.session.flush()
    return arm.reply(call, _body(row), 200, row.etag)


async def _check_room(session: AsyncSession) -> None:
    limit = azure_network_settings().network_azure_service_limit
    if (await session.scalar(select(func.count()).select_from(AzureService)) or 0) >= limit:
        raise Refused("QuotaExceeded", FULL, 409)
