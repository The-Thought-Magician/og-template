"""The APIs and operations of an API Management service (api-version 2024-05-01).

An API has a path on the gateway and a backend (`serviceUrl`), and its operations say which
method and URL template the gateway passes on. The proxy serves only the operations that exist,
and answers the others with "not found", as Azure does. Without policies there is no other way
to set a backend, so `serviceUrl` is required here.
"""

import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.network import azure_arm as arm
from app.cloud.network import azure_routes
from app.cloud.network.settings_azure import azure_network_settings
from app.cloud.network.tables_azure import AzureApi, AzureOperation, AzureService

KIND = "Microsoft.ApiManagement/service"
API_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,79}")
PATH = re.compile(r"[A-Za-z0-9._~\-/{}]{0,400}")
TEMPLATE = re.compile(r"/[^\s?#]{0,999}")
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"})
API_STORED = frozenset(
    {
        "path",
        "displayName",
        "serviceUrl",
        "protocols",
        "description",
        "subscriptionRequired",
        "apiType",
    }
)
API_READ_ONLY = frozenset(
    {"provisioningState", "isOnline", "isCurrent", "apiRevision", "apiRevisionDescription"}
)
OP_STORED = frozenset(
    {
        "displayName",
        "method",
        "urlTemplate",
        "templateParameters",
        "description",
        "request",
        "responses",
    }
)
OP_READ_ONLY = frozenset({"provisioningState"})
NOT_HERE = "This call is not built on this server, so it is refused."
NO_HTTPS = "The gateway of this server speaks http only, so use protocols http."
NO_SUBSCRIPTIONS = "Subscription keys are not checked here, so subscriptionRequired is false."
NO_POLICY = "Policies are not run on this server, so they are refused."
NO_BACKEND = "serviceUrl is required: this server sets no backend with policies."
PATH_TAKEN = "Another API of this service already uses this path."
OP_TAKEN = "Another operation of this API has this method and URL template."
API_FULL = "This service already holds the most APIs and operations it may hold."


async def run(
    call: Call, caller: auth.Caller, route: arm.Route, service: str, rest: tuple[str, ...]
) -> Response:
    """Answers a call under `apis`: the APIs, their operations. Other calls are refused."""
    method = call.request.method
    session = call.session
    svc = await _service(session, route, service)
    # The APIs of a service are the service's own: a key sees them only for a name with its prefix.
    arm.may_use(caller, svc.name)
    if not rest:
        if method != "GET":
            raise arm.unknown_call()
        return await _list_apis(call, svc, query=arm.parse_query(call))
    api_key = rest[0].lower()
    if len(rest) == 1:
        return await _api(call, caller, svc, rest[0], method)
    if len(rest) == 2 and rest[1].lower() == "operations" and method == "GET":
        return await _list_ops(call, svc, api_key)
    if len(rest) == 3 and rest[1].lower() == "operations":
        return await _operation(call, caller, svc, api_key, rest[2], method)
    raise Refused("NotSupported", NOT_HERE, 400)


async def _service(session: AsyncSession, route: arm.Route, name: str) -> AzureService:
    row = await session.get(AzureService, name.lower())
    if row is None or not arm.in_scope(row.subscription, row.resource_group, route):
        raise arm.not_found("API Management service")
    return row


def _api_body(call: Call, svc: AzureService, row: AzureApi) -> dict[str, Any]:
    rid = arm.resource_id(svc.subscription, svc.resource_group, KIND, svc.name, "apis", row.name)
    props = dict(row.properties or {}) | {"provisioningState": "Succeeded", "path": row.path}
    return arm.envelope(f"{KIND}/apis", rid, row.name, None, row.etag, props)


def _op_body(call: Call, svc: AzureService, api: AzureApi, row: AzureOperation) -> dict[str, Any]:
    rid = arm.resource_id(svc.subscription, svc.resource_group, KIND, svc.name, "apis", api.name)
    rid = f"{rid}/operations/{row.name}"
    props = dict(row.properties or {}) | {"provisioningState": "Succeeded"}
    return arm.envelope(f"{KIND}/apis/operations", rid, row.name, None, row.etag, props)


async def _list_apis(call: Call, svc: AzureService, query: Mapping[str, str]) -> Response:
    stmt = select(AzureApi).where(AzureApi.service == svc.key).order_by(AzureApi.key)
    rows = (await call.session.scalars(stmt)).all()
    items = [_api_body(call, svc, row) for row in rows]
    return arm.reply(call, arm.page(call, items, dict(query)))


async def _list_ops(call: Call, svc: AzureService, api_key: str) -> Response:
    api = await _api_row(call.session, svc, api_key)
    stmt = select(AzureOperation).where(
        AzureOperation.service == svc.key, AzureOperation.api == api.key
    )
    rows = (await call.session.scalars(stmt.order_by(AzureOperation.key))).all()
    items = [_op_body(call, svc, api, row) for row in rows]
    return arm.reply(call, arm.page(call, items, arm.parse_query(call)))


async def _api_row(session: AsyncSession, svc: AzureService, key: str) -> AzureApi:
    row = await session.get(AzureApi, (svc.key, key.lower()))
    if row is None:
        raise arm.not_found("API")
    return row


async def _api(
    call: Call, caller: auth.Caller, svc: AzureService, name: str, method: str
) -> Response:
    arm.check_name(name, API_ID, "API")
    if method == "PUT":
        return await _put_api(call, caller, svc, name)
    if method not in ("GET", "PATCH", "DELETE"):
        raise arm.unknown_call()
    row = await _api_row(call.session, svc, name)
    if method == "GET":
        return arm.reply(call, _api_body(call, svc, row))
    if method == "PATCH":
        return await _patch_api(call, svc, row)
    arm.condition(call.request.headers, row.etag)
    await call.session.delete(row)
    await call.session.flush()
    return arm.empty(call, 200)


async def _put_api(call: Call, caller: auth.Caller, svc: AzureService, name: str) -> Response:
    session = call.session
    props = _api_props(arm.properties_of(arm.body_of(call)))
    await _check_path(session, svc.key, name.lower(), props["path"])
    azure_routes.check_backend(props["serviceUrl"], call.settings.cloud_push_local)
    row = await session.get(AzureApi, (svc.key, name.lower()))
    arm.condition(call.request.headers, row.etag if row is not None else None)
    if row is None:
        await _check_api_room(session, svc.key)
        row = AzureApi(
            service=svc.key,
            key=name.lower(),
            name=name,
            path=props["path"],
            properties=props,
            etag=arm.new_etag(),
        )
        session.add(row)
        status = 201
    else:
        row.path, row.properties, row.etag = props["path"], props, arm.new_etag()
        status = 200
    await session.flush()
    return arm.reply(call, _api_body(call, svc, row), status, row.etag)


async def _patch_api(call: Call, svc: AzureService, row: AzureApi) -> Response:
    arm.condition(call.request.headers, row.etag)
    merged = dict(row.properties or {}) | _api_props(
        arm.properties_of(arm.body_of(call)), partial=True
    )
    if "path" in merged and merged["path"] != row.path:
        await _check_path(call.session, svc.key, row.key, merged["path"])
    # A stored API always has its backend: a PUT needs one, and a PATCH cannot take it away.
    azure_routes.check_backend(merged["serviceUrl"], call.settings.cloud_push_local)
    row.path, row.properties, row.etag = merged["path"], merged, arm.new_etag()
    await call.session.flush()
    return arm.reply(call, _api_body(call, svc, row), 200, row.etag)


def _api_props(props: Mapping[str, Any], partial: bool = False) -> dict[str, Any]:
    """The properties of an API this server keeps. Other properties are refused."""
    out: dict[str, Any] = {}
    for key, value in props.items():
        if key in API_READ_ONLY:
            continue
        if key not in API_STORED:
            raise Refused("NotSupported", f"{key} is not run on this server.", 400)
        out[key] = value
    # Checked here for a PATCH too, because the address is read as text by the backend check.
    if "serviceUrl" in out and not isinstance(out["serviceUrl"], str):
        raise Refused("InvalidRequestContent", NO_BACKEND, 400)
    if out.get("subscriptionRequired"):
        raise Refused("NotSupported", NO_SUBSCRIPTIONS, 400)
    protocols = out.get("protocols", ["http"])
    only_http = isinstance(protocols, list) and bool(protocols)
    if not only_http or any(each != "http" for each in protocols):
        raise Refused("NotSupported", NO_HTTPS, 400)
    if out.get("apiType", "http") != "http":
        raise Refused("NotSupported", "Only http APIs are run on this server.", 400)
    out["protocols"] = ["http"]
    out.setdefault("subscriptionRequired", False)
    if not partial:
        _required(out)
    if "path" in out:
        path = str(out["path"]).strip("/")
        if not isinstance(out["path"], str) or not PATH.fullmatch(path):
            raise Refused("InvalidRequestContent", "path is letters, digits and a few signs.", 400)
        out["path"] = path
    return out


def _required(out: Mapping[str, Any]) -> None:
    if "path" not in out:
        raise Refused("InvalidRequestContent", "path is required.", 400)
    if not isinstance(out.get("serviceUrl"), str):
        raise Refused("InvalidRequestContent", NO_BACKEND, 400)


async def _check_path(session: AsyncSession, service: str, key: str, path: str) -> None:
    stmt = select(AzureApi.key).where(AzureApi.service == service, AzureApi.path == path)
    taken = (await session.scalars(stmt)).all()
    if any(each != key for each in taken):
        raise Refused("Conflict", PATH_TAKEN, 409)


async def _check_api_room(session: AsyncSession, service: str) -> None:
    await _check_room(session, AzureApi, AzureApi.service == service)


async def _operation(
    call: Call, caller: auth.Caller, svc: AzureService, api_key: str, name: str, method: str
) -> Response:
    api = await _api_row(call.session, svc, api_key)
    arm.check_name(name, API_ID, "operation")
    if method == "PUT":
        return await _put_op(call, svc, api, name)
    if method not in ("GET", "PATCH", "DELETE"):
        raise arm.unknown_call()
    row = await _op_row(call.session, api, name)
    if method == "GET":
        return arm.reply(call, _op_body(call, svc, api, row))
    if method == "PATCH":
        return await _patch_op(call, svc, api, row)
    arm.condition(call.request.headers, row.etag)
    await call.session.delete(row)
    await call.session.flush()
    return arm.empty(call, 200)


async def _op_row(session: AsyncSession, api: AzureApi, name: str) -> AzureOperation:
    row = await session.get(AzureOperation, (api.service, api.key, name.lower()))
    if row is None:
        raise arm.not_found("operation")
    return row


async def _put_op(call: Call, svc: AzureService, api: AzureApi, name: str) -> Response:
    session = call.session
    props = _op_props(arm.properties_of(arm.body_of(call)))
    await _check_template(session, api, name.lower(), props["method"], props["urlTemplate"])
    row = await session.get(AzureOperation, (api.service, api.key, name.lower()))
    arm.condition(call.request.headers, row.etag if row is not None else None)
    if row is None:
        await _check_op_room(session, api)
        row = AzureOperation(
            service=api.service,
            api=api.key,
            key=name.lower(),
            name=name,
            method=props["method"],
            url_template=props["urlTemplate"],
            properties=props,
            etag=arm.new_etag(),
        )
        session.add(row)
        status = 201
    else:
        row.method, row.url_template = props["method"], props["urlTemplate"]
        row.properties, row.etag = props, arm.new_etag()
        status = 200
    await session.flush()
    return arm.reply(call, _op_body(call, svc, api, row), status, row.etag)


async def _patch_op(call: Call, svc: AzureService, api: AzureApi, row: AzureOperation) -> Response:
    arm.condition(call.request.headers, row.etag)
    merged = dict(row.properties or {}) | _op_props(
        arm.properties_of(arm.body_of(call)), partial=True
    )
    await _check_template(call.session, api, row.key, merged["method"], merged["urlTemplate"])
    row.method, row.url_template = merged["method"], merged["urlTemplate"]
    row.properties, row.etag = merged, arm.new_etag()
    await call.session.flush()
    return arm.reply(call, _op_body(call, svc, api, row), 200, row.etag)


def _op_props(props: Mapping[str, Any], partial: bool = False) -> dict[str, Any]:
    """The properties of an operation. Its policies must be empty, as no policy runs here."""
    out: dict[str, Any] = {}
    for key, value in props.items():
        if key in OP_READ_ONLY:
            continue
        if key == "policies" and value in (None, "", {}, []):
            continue
        if key == "policies":
            raise Refused("NotSupported", NO_POLICY, 400)
        if key not in OP_STORED:
            raise Refused("NotSupported", f"{key} is not run on this server.", 400)
        out[key] = value
    if not partial:
        for key in ("displayName", "method", "urlTemplate"):
            if not isinstance(out.get(key), str) or not out[key]:
                raise Refused("InvalidRequestContent", f"{key} is required.", 400)
    if "method" in out:
        if str(out["method"]).upper() not in METHODS:
            message = "method is an HTTP method this server runs."
            raise Refused("InvalidRequestContent", message, 400)
        out["method"] = str(out["method"]).upper()
    if "urlTemplate" in out:
        template = str(out["urlTemplate"])
        balanced = template.count("{") == template.count("}")
        if not TEMPLATE.fullmatch(template) or not balanced:
            message = "urlTemplate starts with / and has no spaces."
            raise Refused("InvalidRequestContent", message, 400)
    return out


async def _check_template(
    session: AsyncSession, api: AzureApi, key: str, method: str, template: str
) -> None:
    stmt = select(AzureOperation.key).where(
        AzureOperation.service == api.service,
        AzureOperation.api == api.key,
        AzureOperation.method == method,
        AzureOperation.url_template == template,
    )
    taken = (await session.scalars(stmt)).all()
    if any(each != key for each in taken):
        raise Refused("Conflict", OP_TAKEN, 409)


async def _check_op_room(session: AsyncSession, api: AzureApi) -> None:
    where = and_(AzureOperation.service == api.service, AzureOperation.api == api.key)
    await _check_room(session, AzureOperation, where)


async def _check_room(session: AsyncSession, table: Any, where: Any) -> None:
    limit = azure_network_settings().network_azure_api_limit
    count = await session.scalar(select(func.count()).select_from(table).where(where))
    if (count or 0) >= limit:
        raise Refused("QuotaExceeded", API_FULL, 409)
