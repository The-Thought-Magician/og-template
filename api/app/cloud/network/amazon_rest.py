"""API Gateway REST APIs (the `apigateway` service, REST-JSON): the APIs, their resources,
deployments and stages. Methods, integrations, responses and tags are in amazon_rest_methods.py.

A deployment keeps a copy of the resources as they were when it was made, and a stage points to a
deployment, as in Amazon's service. The proxy serves only the deployment of each stage. Parts of
the REST API that need a service this server does not have are refused where they are sent.
The routes are matched in amazon.py, which calls `handler` with the parsed request.
"""

import copy
import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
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
NOT_FOUND = "Invalid REST API identifier specified by the caller"
NO_STAGE = "Invalid stage identifier specified"
# Parts of a REST API this server does not serve, each with its reason.
REST_REFUSED: dict[str, str] = {
    "policy": "Resource policies are not served here: limit access with the server's own keys.",
    "binaryMediaTypes": "Binary media types are not served here: bodies are passed as they are.",
    "minimumCompressionSize": "Compression is not served here.",
    "apiKeySource": "API keys are not served here, so the key source cannot be set.",
    "endpointConfiguration": "Only the regional endpoint type is served here.",
    "securityPolicy": "Security policies are not served here.",
    "endpointAccessMode": "Endpoint access modes are not served here.",
}
STAGE_REFUSED = (
    "cacheClusterEnabled",
    "cacheClusterSize",
    "canarySettings",
    "accessLogSettings",
    "tracingEnabled",
    "methodSettings",
    "documentationVersion",
    "clientCertificateId",
    "webAclArn",
)
STAGE_REFUSED_SENTENCE = (
    "Caches, canary releases, access logs, tracing and client certificates are not served here."
)
NAME_OK = re.compile(r"[A-Za-z0-9_-]{1,128}")
PATH_PART = re.compile(r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]+|\{[A-Za-z0-9_]+\+?\})")


def json_body(raw: bytes) -> dict[str, Any]:
    if not raw.strip():
        return {}
    try:
        data: object = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise _bad("The request body is not a JSON object.")
    return data


def _not_found(message: str = NOT_FOUND) -> Refused:
    return Refused("NotFoundException", message, 404)


def _bad(message: str) -> Refused:
    return Refused("BadRequestException", message, 400)


def _head(path: str) -> str:
    """The first part of a JSON-patch path, such as `policy` for `/policy`."""
    return path.split("/")[1] if path.count("/") else ""


def _refuse_fields(body: dict[str, Any], fields: Any, sentence: dict[str, str] | str) -> None:
    """Refuses a part of the body that is set. Empty values and false are the same as not sent."""
    for key in fields:
        if body.get(key) not in (None, "", [], {}, False):
            raise off(sentence[key] if isinstance(sentence, dict) else sentence)


def _without_none(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _limit(raw: str | None, default: int, high: int) -> int:
    if raw is None:
        return default
    if not raw.isdigit() or not 1 <= int(raw) <= high:
        raise _bad(f"limit must be between 1 and {high}.")
    return int(raw)


def _tags(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 50:
        raise _bad("Tags must be a map of at most 50 entries.")
    return {
        clean_text(k, "tag key", 128, low=1): clean_text(v, "tag value", 256)
        for k, v in value.items()
    }


async def load(ask: Ask, api_id: str, *, lock: bool = False) -> tuple[NetworkApi, dict[str, Any]]:
    """The REST API and a copy of its document. With `lock`, the row stays locked to the end of
    the call, so a second change waits for this one."""
    query = select(NetworkApi).where(NetworkApi.id == api_id, NetworkApi.kind == "rest")
    if lock:
        query = query.with_for_update()
    row = await ask.session.scalar(query)
    if row is None or not may_use(ask.caller, row.name):
        raise _not_found()
    return row, copy.deepcopy(row.doc)


def api_json(row: NetworkApi, doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "createdDate": row.created_at.timestamp(),
        "warnings": [],
        "binaryMediaTypes": [],
        "apiKeySource": "HEADER",
        "endpointConfiguration": {"types": ["REGIONAL"]},
        "rootResourceId": doc["rootId"],
        "disableExecuteApiEndpoint": bool(doc.get("disableExecute", False)),
        "tags": dict(row.tags or {}),
        "apiStatus": "AVAILABLE",
    }


def _patch_list(ops: object) -> list[dict[str, Any]]:
    """The patch operations: at most 100, each with a known op and a string path. Copy, move and
    test are refused, as they are not served here."""
    if not isinstance(ops, list) or len(ops) > 100:
        raise _bad("patchOperations must be a list of at most 100 operations.")
    result: list[dict[str, Any]] = []
    for op in ops:
        if not isinstance(op, dict) or op.get("op") not in (
            "add",
            "remove",
            "replace",
            "copy",
            "move",
            "test",
        ):
            raise _bad("A patch operation has an op that is not valid.")
        if not isinstance(op.get("path"), str):
            raise _bad("A patch operation needs a path.")
        if op["op"] in ("copy", "move", "test"):
            raise off("Copy, move and test patch operations are not served here.")
        result.append(op)
    return result


async def create_rest_api(ask: Ask) -> tuple[int, Body]:
    body = ask.params
    _refuse_fields(body, REST_REFUSED, REST_REFUSED)
    name = clean_text(body.get("name"), "name", 128, low=1)
    if not may_use(ask.caller, name):
        raise off("This key may not make an API with that name.")
    description = body.get("description")
    if description is not None:
        description = clean_text(description, "description", 1024)
    root = random_id(ALNUM_LOWER, 10)
    doc: dict[str, Any] = {
        "rootId": root,
        "resources": {
            root: {"id": root, "parentId": None, "pathPart": None, "path": "/", "methods": {}}
        },
        "deployments": {},
        "stages": {},
        "disableExecute": bool(body.get("disableExecuteApiEndpoint", False)),
    }
    row = NetworkApi(
        id=random_id(ALNUM_LOWER, 10),
        kind="rest",
        name=name,
        description=description,
        doc=doc,
        tags=_tags(body.get("tags")),
        created_at=ask.now,
    )
    ask.session.add(row)
    return 201, api_json(row, doc)


async def get_rest_apis(ask: Ask) -> tuple[int, Body]:
    found = await ask.session.scalars(
        select(NetworkApi).where(NetworkApi.kind == "rest").order_by(NetworkApi.id)
    )
    rows = [row for row in found if may_use(ask.caller, row.name)]
    limit = _limit(ask.query.get("limit"), 25, 500)
    after = page_after(ask, ask.query["position"], ("rest",)) if "position" in ask.query else ""
    page, more = items_after(rows, lambda r: r.id, after, limit)
    body: dict[str, Any] = {"item": [api_json(row, row.doc) for row in page]}
    if more is not None:
        body["position"] = page_token(ask, ("rest",), more)
    return 200, body


async def get_rest_api(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"])
    return 200, api_json(row, doc)


async def update_rest_api(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    for op in _patch_list(ask.params.get("patchOperations", [])):
        path, value = op["path"], op.get("value")
        if path == "/name" and op["op"] == "replace":
            name = clean_text(value, "name", 128, low=1)
            if not may_use(ask.caller, name):
                raise off("This key may not rename an API to that name.")
            row.name = name
        elif path == "/description":
            row.description = (
                None if op["op"] == "remove" else clean_text(value or "", "description", 1024)
            )
        elif path == "/disableExecuteApiEndpoint" and op["op"] == "replace":
            doc["disableExecute"] = value == "true"
        elif _head(path) in REST_REFUSED:
            raise off(REST_REFUSED[_head(path)])
        else:
            raise _bad(f"Unsupported patch path: {path}")
    row.doc = doc
    return 200, api_json(row, doc)


async def delete_rest_api(ask: Ask) -> tuple[int, Body]:
    row, _ = await load(ask, ask.path["restapi_id"], lock=True)
    await ask.session.delete(row)
    return 202, None


# --- resources -------------------------------------------------------------------------------


def _embed_methods(ask: Ask) -> bool:
    return ask.query.get("embed", "") == "methods"


def _resource_json(resource: dict[str, Any], embed: bool) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": resource["id"],
        "parentId": resource["parentId"],
        "pathPart": resource["pathPart"],
        "path": resource["path"],
    }
    if embed:
        body["resourceMethods"] = {
            verb: {"httpMethod": verb, "authorizationType": "NONE", "apiKeyRequired": False}
            for verb in resource["methods"]
        }
    return _without_none(body)


def _resource(doc: dict[str, Any], resource_id: str) -> dict[str, Any]:
    found = doc["resources"].get(resource_id)
    if found is None:
        raise _not_found("Invalid Resource identifier specified")
    return found


def _renumber(doc: dict[str, Any]) -> None:
    """Sets the full path of every resource from its parents, after a change."""
    resources = doc["resources"]

    def full(rid: str) -> str:
        node = resources[rid]
        if node["parentId"] is None:
            return "/"
        parent_path = full(node["parentId"])
        return f"{'' if parent_path == '/' else parent_path}/{node['pathPart']}"

    for rid in resources:
        resources[rid]["path"] = full(rid)


def _subtree(doc: dict[str, Any], rid: str) -> list[str]:
    found = [rid]
    for child in [r["id"] for r in doc["resources"].values() if r["parentId"] == rid]:
        found += _subtree(doc, child)
    return found


async def get_resources(ask: Ask) -> tuple[int, Body]:
    _, doc = await load(ask, ask.path["restapi_id"])
    items = sorted(doc["resources"].values(), key=lambda r: r["path"])
    embed = _embed_methods(ask)
    return 200, {"item": [_resource_json(r, embed) for r in items]}


async def get_resource(ask: Ask) -> tuple[int, Body]:
    _, doc = await load(ask, ask.path["restapi_id"])
    return 200, _resource_json(_resource(doc, ask.path["resource_id"]), _embed_methods(ask))


def _check_part(doc: dict[str, Any], parent_id: str, part: str, own_id: str | None) -> None:
    """A path part is valid, and no other child of the parent has it. A level holds one variable,
    so a second variable part is refused as well; a resource is not its own sibling."""
    if PATH_PART.fullmatch(part) is None:
        raise _bad("Use letters, digits and a few symbols, or {name} or {name+} for a variable.")
    siblings = [
        r for r in doc["resources"].values() if r["parentId"] == parent_id and r["id"] != own_id
    ]
    if any(r["pathPart"] == part for r in siblings):
        raise Refused("ConflictException", "A resource with that path part already exists.", 409)
    if part.startswith("{") and any(r["pathPart"].startswith("{") for r in siblings):
        raise Refused("ConflictException", "Only one variable part is allowed per level.", 409)


async def create_resource(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    parent = _resource(doc, ask.path["parent_id"])
    part = clean_text(ask.params.get("pathPart"), "pathPart", 1024, low=1)
    _check_part(doc, parent["id"], part, None)
    resource_id = random_id(ALNUM_LOWER, 10)
    doc["resources"][resource_id] = {
        "id": resource_id,
        "parentId": parent["id"],
        "pathPart": part,
        "path": "",
        "methods": {},
    }
    _renumber(doc)
    row.doc = doc
    return 201, _resource_json(doc["resources"][resource_id], False)


async def update_resource(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    resource = _resource(doc, ask.path["resource_id"])
    if resource["parentId"] is None:
        raise _bad("The root resource cannot be changed.")
    for op in _patch_list(ask.params.get("patchOperations", [])):
        if op["path"] != "/pathPart" or op["op"] != "replace":
            raise _bad("Only the path part of a resource can be replaced.")
        part = clean_text(op.get("value"), "pathPart", 1024, low=1)
        _check_part(doc, resource["parentId"], part, resource["id"])
        resource["pathPart"] = part
    _renumber(doc)
    row.doc = doc
    return 200, _resource_json(resource, False)


async def delete_resource(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    resource = _resource(doc, ask.path["resource_id"])
    if resource["parentId"] is None:
        raise _bad("The root resource cannot be deleted.")
    for rid in _subtree(doc, resource["id"]):
        del doc["resources"][rid]
    row.doc = doc
    return 202, None


async def get_account(ask: Ask) -> tuple[int, Body]:
    return 200, {
        "throttleSettings": {"burstLimit": 5000, "rateLimit": 10000.0},
        "features": [],
        "apiKeyVersion": "1",
    }


HANDLERS: dict[tuple[str, str], Handler] = {
    ("POST", "/restapis"): create_rest_api,
    ("GET", "/restapis"): get_rest_apis,
    ("GET", "/restapis/{restapi_id}"): get_rest_api,
    ("PATCH", "/restapis/{restapi_id}"): update_rest_api,
    ("DELETE", "/restapis/{restapi_id}"): delete_rest_api,
    ("GET", "/restapis/{restapi_id}/resources"): get_resources,
    ("POST", "/restapis/{restapi_id}/resources/{parent_id}"): create_resource,
    ("GET", "/restapis/{restapi_id}/resources/{resource_id}"): get_resource,
    ("PATCH", "/restapis/{restapi_id}/resources/{resource_id}"): update_resource,
    ("DELETE", "/restapis/{restapi_id}/resources/{resource_id}"): delete_resource,
    ("GET", "/account"): get_account,
}
