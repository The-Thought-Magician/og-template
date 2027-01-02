"""API Gateway HTTP APIs (the `apigateway` service, version 2, REST-JSON at `/v2/...`): APIs,
routes, integrations, stages, deployments and tags.

Names in this protocol are in capitals (`ApiId`, `RouteKey`), and lists are `Items`. A stage with
AutoDeploy serves the routes as they are after every change; a stage with a deployment serves the
routes as they were when that deployment was made. The proxy serves only those.
What is not served is refused with its reason, as in amazon_rest.py.
"""

import copy
import re
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.network import proxy
from app.cloud.network.amazon_common import (
    ALNUM_LOWER,
    Ask,
    clean_text,
    items_after,
    may_use,
    off,
    page_after,
    page_token,
    random_id,
)
from app.cloud.network.tables_amazon import NetworkApi

Body = dict[str, Any] | None
Handler = Callable[[Ask], Awaitable[tuple[int, Body]]]
ROUTE_KEY = re.compile(r"(?:(?:ANY|GET|PUT|POST|PATCH|DELETE|HEAD|OPTIONS) /[^ ]*|\$default)")
NAME_OK = re.compile(r"[A-Za-z0-9_-]{1,128}")
HTTP_METHODS = ("ANY", "GET", "PUT", "POST", "PATCH", "DELETE", "HEAD", "OPTIONS")
API_REFUSED = {
    "CorsConfiguration": "CORS settings are not served here: calls come from this machine.",
    "CredentialsArn": "Credentials for an API are not served here.",
    "Target": "Importing an API definition is not served here: make the routes one by one.",
    "RouteSelectionExpression": "Only the default route selection is served here.",
    "ApiKeySelectionExpression": "API keys are not served here.",
    "IpAddressType": "Only the IPv4 address type is served here.",
    "DisableSchemaValidation": "Schema validation is not served here.",
}
ROUTE_REFUSED = {
    "RequestModels": "Request models are not checked here, so they are not kept.",
    "RequestParameters": "Request parameter declarations are not checked here.",
    "ApiKeyRequired": "API keys are not served here: routes need no key.",
    "AuthorizerId": "Authorizers are not served here: routes need no sign-in.",
    "ModelSelectionExpression": "Model selection is not served here.",
    "RouteResponseSelectionExpression": "Route responses are not served here.",
    "AuthorizationScopes": "Authorization scopes are not served here.",
}
INTEGRATION_REFUSED = {
    "ConnectionId": "VPC links are not served here: the address must be reachable directly.",
    "CredentialsArn": "Credentials for an integration are not served here.",
    "RequestParameters": "Parameter mappings are not served here.",
    "RequestTemplates": "Request templates are not served here.",
    "ResponseParameters": "Response parameters are not served here.",
    "TemplateSelectionExpression": "Template selection is not served here.",
    "ContentHandlingStrategy": "Content handling is not served here.",
    "TlsConfig": "Custom TLS settings are not served here.",
    "IntegrationSubtype": "Integration subtypes are not served here.",
    "IntegrationResponseSelectionExpression": "Integration responses are not served here.",
}
STAGE_REFUSED = {
    "AccessLogSettings": "Access logs are not served here.",
    "DefaultRouteSettings": "Route throttling settings are not served here.",
    "RouteSettings": "Route throttling settings are not served here.",
    "StageVariables": "Stage variables are not served here: give each address in full.",
    "ClientCertificateId": "Client certificates are not served here.",
}
TAG_ARN = re.compile(r"arn:aws:apigateway:[a-z0-9-]+::/apis/([a-z0-9]+)")
AUTH_REFUSED = "Only the NONE authorization type is served here: routes need no sign-in."


def _bad(message: str) -> Refused:
    return Refused("BadRequestException", message, 400)


def _not_found(message: str) -> Refused:
    return Refused("NotFoundException", message, 404)


def _refuse(body: dict[str, Any], table: dict[str, str]) -> None:
    for key, sentence in table.items():
        if body.get(key) not in (None, "", [], {}, False):
            raise off(sentence)


def _tags(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 50:
        raise _bad("Tags must be a map of at most 50 entries.")
    return {
        clean_text(k, "tag key", 128, low=1): clean_text(v, "tag value", 256)
        for k, v in value.items()
    }


def _empty_doc() -> dict[str, Any]:
    return {"routes": {}, "integrations": {}, "deployments": {}, "stages": {}}


async def _load(ask: Ask, api_id: str, *, lock: bool = False) -> tuple[NetworkApi, dict[str, Any]]:
    query = select(NetworkApi).where(NetworkApi.id == api_id, NetworkApi.kind == "http")
    if lock:
        query = query.with_for_update()
    row = await ask.session.scalar(query)
    if row is None or not may_use(ask.caller, row.name):
        raise _not_found("Invalid API identifier specified")
    return row, copy.deepcopy(row.doc)


def _api_json(row: NetworkApi) -> dict[str, Any]:
    return {
        "ApiId": row.id,
        "Name": row.name,
        "Description": row.description,
        "ProtocolType": "HTTP",
        "ApiEndpoint": f"http://127.0.0.1/gateway/{row.id}",
        "CreatedDate": row.created_at.timestamp(),
        "DisableExecuteApiEndpoint": bool((row.doc or {}).get("disableExecute", False)),
        "Tags": dict(row.tags or {}),
        "RouteSelectionExpression": "$request.method $request.path",
    }


def _auto_deploy(doc: dict[str, Any], now: float) -> None:
    """Keeps one automatic deployment for the AutoDeploy stages, as it is after each change."""
    auto = [stage for stage in doc["stages"].values() if stage["AutoDeploy"]]
    if not auto:
        return
    found = next((d for d in doc["deployments"].values() if d.get("autoDeployed")), None)
    if found is None:
        found = {"id": random_id(ALNUM_LOWER, 6), "autoDeployed": True, "description": None}
        doc["deployments"][found["id"]] = found
    found["createdDate"] = now
    found["snapshot"] = {
        "routes": copy.deepcopy(doc["routes"]),
        "integrations": copy.deepcopy(doc["integrations"]),
    }
    for stage in auto:
        stage["deploymentId"] = found["id"]


async def create_api(ask: Ask) -> tuple[int, Body]:
    body = ask.params
    _refuse(body, API_REFUSED)
    if body.get("ProtocolType") != "HTTP":
        raise off("Only HTTP APIs are served here: WebSocket APIs are not.")
    name = clean_text(body.get("Name"), "Name", 128, low=1)
    if not may_use(ask.caller, name):
        raise off("This key may not make an API with that name.")
    doc = _empty_doc()
    doc["disableExecute"] = bool(body.get("DisableExecuteApiEndpoint", False))
    row = NetworkApi(
        id=random_id(ALNUM_LOWER, 10),
        kind="http",
        name=name,
        description=clean_text(body.get("Description", ""), "Description", 1024) or None,
        doc=doc,
        tags=_tags(body.get("Tags")),
        created_at=ask.now,
    )
    ask.session.add(row)
    return 201, _api_json(row)


async def get_apis(ask: Ask) -> tuple[int, Body]:
    found = await ask.session.scalars(
        select(NetworkApi).where(NetworkApi.kind == "http").order_by(NetworkApi.id)
    )
    rows = [row for row in found if may_use(ask.caller, row.name)]
    raw = ask.query.get("maxResults", "25")
    limit = int(raw) if raw.isdigit() else 25
    after = page_after(ask, ask.query["nextToken"], ("http",)) if "nextToken" in ask.query else ""
    page, more = items_after(rows, lambda r: r.id, after, max(1, min(limit, 500)))
    body: dict[str, Any] = {"Items": [_api_json(row) for row in page]}
    if more is not None:
        body["NextToken"] = page_token(ask, ("http",), more)
    return 200, body


async def get_api(ask: Ask) -> tuple[int, Body]:
    row, _ = await _load(ask, ask.path["api_id"])
    return 200, _api_json(row)


async def update_api(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    body = ask.params
    _refuse(body, API_REFUSED)
    if "Name" in body:
        name = clean_text(body["Name"], "Name", 128, low=1)
        if not may_use(ask.caller, name):
            raise off("This key may not rename an API to that name.")
        row.name = name
    if "Description" in body:
        row.description = clean_text(body["Description"] or "", "Description", 1024) or None
    if "DisableExecuteApiEndpoint" in body:
        doc["disableExecute"] = bool(body["DisableExecuteApiEndpoint"])
    row.doc = doc
    return 200, _api_json(row)


async def delete_api(ask: Ask) -> tuple[int, Body]:
    row, _ = await _load(ask, ask.path["api_id"], lock=True)
    await ask.session.delete(row)
    return 204, None


def _route_json(route_id: str, item: dict[str, Any]) -> dict[str, Any]:
    return {
        "RouteId": route_id,
        "RouteKey": item["RouteKey"],
        "Target": item.get("Target"),
        "AuthorizationType": "NONE",
        "ApiKeyRequired": False,
        "OperationName": item.get("OperationName"),
    }


def _integration_json(item_id: str, item: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "IntegrationId": item_id,
        "IntegrationType": item["IntegrationType"],
        "IntegrationMethod": item.get("IntegrationMethod"),
        "IntegrationUri": item.get("IntegrationUri"),
        "PayloadFormatVersion": item["PayloadFormatVersion"],
        "ConnectionType": "INTERNET",
        "TimeoutInMillis": 30000,
    }
    return {key: value for key, value in body.items() if value is not None}


def _check_uri(uri: str, local: bool) -> str:
    if "{" in uri or "}" in uri or "$" in uri:
        raise off(
            "Path parameters and stage variables in an integration address are not served here."
        )
    try:
        proxy.check_target(uri, local)
    except proxy.TargetRefused as refused:
        raise _bad(str(refused)) from None
    return uri


def _route_target(doc: dict[str, Any], target: object) -> str:
    if not isinstance(target, str) or not target.startswith("integrations/"):
        raise _bad("A route's target is an integration: integrations/<id>.")
    integration_id = target[len("integrations/") :]
    if integration_id not in doc["integrations"]:
        raise _not_found("Invalid Integration identifier specified")
    return target


async def create_route(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    body = ask.params
    _refuse(body, ROUTE_REFUSED)
    if body.get("AuthorizationType", "NONE") != "NONE":
        raise off(AUTH_REFUSED)
    key = clean_text(body.get("RouteKey"), "RouteKey", 1000, low=1)
    if ROUTE_KEY.fullmatch(key) is None:
        raise _bad("RouteKey is a method and a path, such as GET /pets/{id}, or $default.")
    if any(item["RouteKey"] == key for item in doc["routes"].values()):
        raise Refused("ConflictException", "A route with that key already exists.", 409)
    route_id = random_id(ALNUM_LOWER, 7)
    doc["routes"][route_id] = {
        "RouteKey": key,
        "Target": _route_target(doc, body.get("Target")) if body.get("Target") else None,
        "OperationName": _optional(body.get("OperationName"), "OperationName", 128),
    }
    _auto_deploy(doc, ask.now.timestamp())
    row.doc = doc
    return 201, _route_json(route_id, doc["routes"][route_id])


def _found(table: dict[str, Any], key: object, label: str) -> dict[str, Any]:
    if not isinstance(key, str) or key not in table:
        raise _not_found(f"Invalid {label} identifier specified")
    return table[key]


async def get_routes(ask: Ask) -> tuple[int, Body]:
    _, doc = await _load(ask, ask.path["api_id"])
    return 200, {"Items": [_route_json(k, v) for k, v in sorted(doc["routes"].items())]}


async def get_route(ask: Ask) -> tuple[int, Body]:
    _, doc = await _load(ask, ask.path["api_id"])
    item = _found(doc["routes"], ask.path["route_id"], "Route")
    return 200, _route_json(ask.path["route_id"], item)


def _optional(value: object, label: str, high: int) -> str | None:
    return None if value is None else clean_text(value, label, high)


def _method_of(value: object) -> str:
    if value not in HTTP_METHODS:
        raise _bad("IntegrationMethod is an HTTP method, or ANY.")
    return str(value)


async def update_route(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    route_id = ask.path["route_id"]
    item = _found(doc["routes"], route_id, "Route")
    body = ask.params
    _refuse(body, ROUTE_REFUSED)
    if "RouteKey" in body:
        key = clean_text(body["RouteKey"], "RouteKey", 1000, low=1)
        if ROUTE_KEY.fullmatch(key) is None:
            raise _bad("RouteKey is a method and a path, such as GET /pets/{id}, or $default.")
        if any(k != route_id and other["RouteKey"] == key for k, other in doc["routes"].items()):
            raise Refused("ConflictException", "A route with that key already exists.", 409)
        item["RouteKey"] = key
    if "Target" in body:
        item["Target"] = _route_target(doc, body["Target"])
    if "OperationName" in body:
        item["OperationName"] = _optional(body["OperationName"], "OperationName", 128)
    _auto_deploy(doc, ask.now.timestamp())
    row.doc = doc
    return 200, _route_json(route_id, item)


async def delete_route(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    _found(doc["routes"], ask.path["route_id"], "Route")
    del doc["routes"][ask.path["route_id"]]
    _auto_deploy(doc, ask.now.timestamp())
    row.doc = doc
    return 204, None


async def create_integration(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    body = ask.params
    _refuse(body, INTEGRATION_REFUSED)
    kind = body.get("IntegrationType")
    if kind in ("AWS", "AWS_PROXY"):
        raise off(
            "Lambda and AWS service integrations are not served here: this server runs no "
            "functions."
        )
    if kind == "MOCK":
        raise off("Mock integrations are not served in HTTP APIs: answer from the backend instead.")
    if kind not in ("HTTP_PROXY", "HTTP"):
        raise _bad("IntegrationType must be HTTP_PROXY or HTTP.")
    if body.get("ConnectionType", "INTERNET") != "INTERNET":
        raise off(INTEGRATION_REFUSED["ConnectionId"])
    if body.get("TimeoutInMillis", 30000) != 30000:
        raise off("Timeouts are not set here: every call waits up to 30 seconds.")
    version = body.get("PayloadFormatVersion", "1.0")
    if version not in ("1.0", "2.0"):
        raise _bad("PayloadFormatVersion must be 1.0 or 2.0.")
    uri = _check_uri(
        clean_text(body.get("IntegrationUri"), "IntegrationUri", 2048, low=1),
        ask.settings.cloud_push_local,
    )
    item_id = random_id(ALNUM_LOWER, 7)
    doc["integrations"][item_id] = {
        "IntegrationType": kind,
        "IntegrationMethod": _method_of(body.get("IntegrationMethod", "ANY")),
        "IntegrationUri": uri,
        "PayloadFormatVersion": version,
    }
    _auto_deploy(doc, ask.now.timestamp())
    row.doc = doc
    return 201, _integration_json(item_id, doc["integrations"][item_id])


async def get_integrations(ask: Ask) -> tuple[int, Body]:
    _, doc = await _load(ask, ask.path["api_id"])
    items = sorted(doc["integrations"].items())
    return 200, {"Items": [_integration_json(k, v) for k, v in items]}


async def get_integration(ask: Ask) -> tuple[int, Body]:
    _, doc = await _load(ask, ask.path["api_id"])
    key = ask.path["integration_id"]
    return 200, _integration_json(key, _found(doc["integrations"], key, "Integration"))


async def update_integration(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    key = ask.path["integration_id"]
    item = _found(doc["integrations"], key, "Integration")
    body = ask.params
    _refuse(body, INTEGRATION_REFUSED)
    if "IntegrationUri" in body:
        item["IntegrationUri"] = _check_uri(
            clean_text(body["IntegrationUri"], "IntegrationUri", 2048, low=1),
            ask.settings.cloud_push_local,
        )
    if "IntegrationMethod" in body:
        item["IntegrationMethod"] = _method_of(body["IntegrationMethod"])
    _auto_deploy(doc, ask.now.timestamp())
    row.doc = doc
    return 200, _integration_json(key, item)


async def delete_integration(ask: Ask) -> tuple[int, Body]:
    row, doc = await _load(ask, ask.path["api_id"], lock=True)
    key = ask.path["integration_id"]
    _found(doc["integrations"], key, "Integration")
    if any(item.get("Target") == f"integrations/{key}" for item in doc["routes"].values()):
        raise Refused("ConflictException", "A route still uses the integration.", 409)
    del doc["integrations"][key]
    _auto_deploy(doc, ask.now.timestamp())
    row.doc = doc
    return 204, None


HANDLERS: dict[tuple[str, str], Handler] = {
    ("POST", "/v2/apis"): create_api,
    ("GET", "/v2/apis"): get_apis,
    ("GET", "/v2/apis/{api_id}"): get_api,
    ("PATCH", "/v2/apis/{api_id}"): update_api,
    ("DELETE", "/v2/apis/{api_id}"): delete_api,
    ("POST", "/v2/apis/{api_id}/routes"): create_route,
    ("GET", "/v2/apis/{api_id}/routes"): get_routes,
    ("GET", "/v2/apis/{api_id}/routes/{route_id}"): get_route,
    ("PATCH", "/v2/apis/{api_id}/routes/{route_id}"): update_route,
    ("DELETE", "/v2/apis/{api_id}/routes/{route_id}"): delete_route,
    ("POST", "/v2/apis/{api_id}/integrations"): create_integration,
    ("GET", "/v2/apis/{api_id}/integrations"): get_integrations,
    ("GET", "/v2/apis/{api_id}/integrations/{integration_id}"): get_integration,
    ("PATCH", "/v2/apis/{api_id}/integrations/{integration_id}"): update_integration,
    ("DELETE", "/v2/apis/{api_id}/integrations/{integration_id}"): delete_integration,
}
