"""API Gateway calls (`/v1/projects/*/locations/*/apis|gateways`): APIs, their configs and gateways.
A gateway answers on the shared proxy under `/gateway/<project>.<location>.<api>/<gateway>/`, and
sends each request to the backend address that its OpenAPI document gives for the operation. A
change is written at once; it reaches the proxy on the next reload.

Names are in Google's form: `projects/p/locations/l/apis/a/configs/c`."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import google_filter, google_openapi, google_ops, proxy
from app.cloud.network import google_path as paths
from app.cloud.network import google_store as store
from app.cloud.network import google_values as values
from app.cloud.network.google_path import Route
from app.cloud.network.settings_google import google_network_settings
from app.cloud.network.tables_google import NetworkGoogleResource

SERVICE = "apigateway"
APIS, CONFIGS, GATEWAYS = "apis", "configs", "gateways"
REFUSED_API = ("managedService",)
REFUSED_CONFIG = ("managedServiceConfigs", "grpcServices", "gatewayServiceAccount")
REFUSED_GATEWAY = ("streamingMode", "effectiveStreamingMode")


def _json(call: Call) -> dict[str, Any]:
    limit = google_network_settings().google_network_max_document_bytes
    return values.json_body(call.request.body, limit)


def _labels(body: dict[str, Any]) -> dict[str, str]:
    labels = body.get("labels", {})
    if not isinstance(labels, dict) or len(labels) > 64:
        raise values.invalid("labels must be an object of at most 64 entries.")
    return {str(key): str(value) for key, value in labels.items()}


def _refuse(body: dict[str, Any], keys: tuple[str, ...]) -> None:
    for key in keys:
        if body.get(key):
            raise values.not_built(
                f"{key} needs Google's services, which this machine does not run."
            )


def _full(project: str, location: str, *parts: str) -> str:
    return "/".join([f"projects/{project}", f"locations/{location}", *parts])


def _id(call: Call, key: str, kind: str) -> str:
    value = paths.params(call.request.query).get(key, "")
    values.check_name(value, kind)
    return value


async def _op(
    call: Call, project: str, location: str, verb: str, target: str, response: dict[str, Any]
) -> dict[str, Any]:
    name = google_ops.net_name()
    op = google_ops.net_op(project, location, name, verb, target, call.now, response)
    await google_ops.save(call.session, SERVICE, project, location, name, op, call.now)
    return op


async def _listing(
    call: Call,
    caller: Caller,
    route: Route,
    collection: str,
    key: str,
    parent: str | None,
    prefix: str | None,
) -> dict[str, Any]:
    project, location = route.names[0], route.names[1]
    query = paths.params(call.request.query)
    keep = google_filter.parse(query.get("filter"))
    rows, more = await store.page(
        call.session, SERVICE, project, collection, location=location, parent=parent,
        after=values.page_token_in(query.get("pageToken")),
        limit=values.page_size(query.get("pageSize")),
        keep=lambda row: values.allowed(prefix, row.name)
        and (keep is None or keep(dict(row.body))),
    )  # fmt: skip
    out: dict[str, Any] = {key: [dict(row.body) for row in rows]}
    if more is not None:
        out["nextPageToken"] = values.page_token_out(more)
    return out


async def _has_children(
    session: AsyncSession, project: str, location: str, collection: str, parent: str
) -> bool:
    query = select(NetworkGoogleResource.id).where(
        NetworkGoogleResource.service == SERVICE,
        NetworkGoogleResource.project == project,
        NetworkGoogleResource.location == location,
        NetworkGoogleResource.collection == collection,
        NetworkGoogleResource.parent == parent,
    ).limit(1)  # fmt: skip
    return (await session.execute(query)).first() is not None


def _parse_config(full: str, project: str, location: str) -> tuple[str, str]:
    """The API and config names of a full config name, which must be in this project and place."""
    parts = full.split("/")
    shape = [
        "projects", None, "locations", None, "apis", None, "configs", None,
    ]  # fmt: skip
    if len(parts) != len(shape) or parts[1] != project or parts[3] != location:
        raise values.invalid("The API config must be in this project and location.")
    if any(want is not None and part != want for part, want in zip(parts, shape, strict=True)):
        raise values.invalid("The API config name is not valid.")
    return parts[5], parts[7]


# --- APIs -----------------------------------------------------------------------------------


async def api_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await _listing(call, caller, route, APIS, "apis", None, caller.network_prefix)


async def api_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location = route.names
    api_id = _id(call, "apiId", "API")
    values.check_prefix(caller.network_prefix, api_id)
    body = _json(call)
    _refuse(body, REFUSED_API)
    api = {
        "name": _full(project, location, APIS, api_id),
        "displayName": str(body.get("displayName", "")),
        "labels": _labels(body),
        "createTime": values.stamp(call.now),
        "updateTime": values.stamp(call.now),
        "state": "ACTIVE",
    }  # fmt: skip
    await store.create(call.session, SERVICE, project, APIS, api_id, api, call.now,
                       kind="API", location=location)  # fmt: skip
    return await _op(call, project, location, "create", api["name"], api)


async def api_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, api_id = route.names
    values.check_prefix(caller.network_prefix, api_id)
    row = await store.must(call.session, SERVICE, project, APIS, api_id, "API", location=location)
    return dict(row.body)


async def api_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, api_id = route.names
    values.check_prefix(caller.network_prefix, api_id)
    body = _json(call)
    _refuse(body, REFUSED_API)
    # fmt: skip
    row = await store.must(
        call.session, SERVICE, project, APIS, api_id, "API", location=location, lock=True
    )
    new = dict(row.body)
    for key in ("displayName", "labels"):
        if key in body:
            new[key] = _labels(body) if key == "labels" else str(body[key])
    new["updateTime"] = values.stamp(call.now)
    await store.save(call.session, row, new, call.now)
    return await _op(call, project, location, "update", new["name"], new)


async def api_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, api_id = route.names
    values.check_prefix(caller.network_prefix, api_id)
    # fmt: skip
    row = await store.must(
        call.session, SERVICE, project, APIS, api_id, "API", location=location, lock=True
    )
    if await _has_children(call.session, project, location, CONFIGS, api_id):
        raise values.precondition("The API still has configs; delete them first.")
    await store.remove(call.session, row)
    return await _op(call, project, location, "delete", row.body["name"], {})


# --- Configs --------------------------------------------------------------------------------


def _documents(body: dict[str, Any]) -> list[dict[str, Any]]:
    documents = body.get("openapiDocuments", [])
    if not isinstance(documents, list) or len(documents) != 1:
        raise values.not_built("Exactly one OpenAPI document per config is run here.")
    item = documents[0].get("document") if isinstance(documents[0], dict) else None
    if not isinstance(item, dict) or not isinstance(item.get("contents"), str):
        raise values.invalid("An OpenAPI document needs its contents, in base64.")
    google_openapi.routes(
        google_openapi.document_of(
            item["contents"], google_network_settings().google_network_max_document_bytes
        ),
    )  # fmt: skip
    return [
        {"document": {"path": str(item.get("path", "openapi.json")), "contents": item["contents"]}}
    ]


async def config_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, api_id = route.names
    values.check_prefix(caller.network_prefix, api_id)
    return await _listing(call, caller, route, CONFIGS, "apiConfigs", api_id, caller.network_prefix)


async def config_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, api_id = route.names
    config_id = _id(call, "apiConfigId", "API config")
    values.check_prefix(caller.network_prefix, api_id)
    values.check_prefix(caller.network_prefix, config_id)
    await store.must(call.session, SERVICE, project, APIS, api_id, "API", location=location)
    body = _json(call)
    _refuse(body, REFUSED_CONFIG)
    config = {
        "name": _full(project, location, APIS, api_id, CONFIGS, config_id),
        "displayName": str(body.get("displayName", "")),
        "labels": _labels(body),
        "openapiDocuments": _documents(body),
        "createTime": values.stamp(call.now),
        "updateTime": values.stamp(call.now),
        "serviceConfigId": values.new_id(),
        "state": "ACTIVE",
    }  # fmt: skip
    await store.create(call.session, SERVICE, project, CONFIGS, config_id, config, call.now,
                       kind="API config", location=location, parent=api_id)  # fmt: skip
    return await _op(call, project, location, "create", config["name"], config)


async def config_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, api_id, config_id = route.names
    values.check_prefix(caller.network_prefix, api_id)
    values.check_prefix(caller.network_prefix, config_id)
    # fmt: skip
    row = await store.must(
        call.session,
        SERVICE,
        project,
        CONFIGS,
        config_id,
        "API config",
        location=location,
        parent=api_id,
    )
    return dict(row.body)


async def config_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, api_id, config_id = route.names
    values.check_prefix(caller.network_prefix, api_id)
    values.check_prefix(caller.network_prefix, config_id)
    body = _json(call)
    _refuse(body, REFUSED_CONFIG)
    if "openapiDocuments" in body:
        raise values.precondition("The documents of a config cannot change; make a new config.")
    # fmt: skip
    row = await store.must(
        call.session,
        SERVICE,
        project,
        CONFIGS,
        config_id,
        "API config",
        location=location,
        parent=api_id,
        lock=True,
    )
    new = dict(row.body)
    if "displayName" in body:
        new["displayName"] = str(body["displayName"])
    if "labels" in body:
        new["labels"] = _labels(body)
    new["updateTime"] = values.stamp(call.now)
    await store.save(call.session, row, new, call.now)
    return await _op(call, project, location, "update", new["name"], new)


async def config_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, api_id, config_id = route.names
    values.check_prefix(caller.network_prefix, api_id)
    values.check_prefix(caller.network_prefix, config_id)
    # fmt: skip
    row = await store.must(
        call.session,
        SERVICE,
        project,
        CONFIGS,
        config_id,
        "API config",
        location=location,
        parent=api_id,
        lock=True,
    )
    for gateway in await store.everything(call.session, SERVICE, GATEWAYS):
        if gateway.body.get("apiConfig") == row.body["name"]:
            raise values.precondition("A gateway uses this config; point it at another first.")
    await store.remove(call.session, row)
    return await _op(call, project, location, "delete", row.body["name"], {})


# --- Gateways -------------------------------------------------------------------------------


async def gateway_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await _listing(call, caller, route, GATEWAYS, "gateways", None, caller.network_prefix)


async def gateway_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location = route.names
    gateway_id = _id(call, "gatewayId", "gateway")
    values.check_prefix(caller.network_prefix, gateway_id)
    body = _json(call)
    _refuse(body, REFUSED_GATEWAY)
    config = await _live_config(call, project, location, body)
    gateway = {
        "name": _full(project, location, GATEWAYS, gateway_id),
        "displayName": str(body.get("displayName", "")),
        "labels": _labels(body),
        "apiConfig": config,
        "createTime": values.stamp(call.now),
        "updateTime": values.stamp(call.now),
        "state": "ACTIVE",
    }  # fmt: skip
    await store.create(call.session, SERVICE, project, GATEWAYS, gateway_id, gateway, call.now,
                       kind="gateway", location=location)  # fmt: skip
    return await _op(call, project, location, "create", gateway["name"], gateway)


async def _live_config(call: Call, project: str, location: str, body: dict[str, Any]) -> str:
    """The config a gateway points at, which must exist in this project and place."""
    full = str(body.get("apiConfig", ""))
    api_id, config_id = _parse_config(full, project, location)
    # fmt: skip
    await store.must(
        call.session,
        SERVICE,
        project,
        CONFIGS,
        config_id,
        "API config",
        location=location,
        parent=api_id,
    )
    return full


async def gateway_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, gateway_id = route.names
    values.check_prefix(caller.network_prefix, gateway_id)
    # fmt: skip
    row = await store.must(
        call.session, SERVICE, project, GATEWAYS, gateway_id, "gateway", location=location
    )
    return dict(row.body)


async def gateway_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, gateway_id = route.names
    values.check_prefix(caller.network_prefix, gateway_id)
    body = _json(call)
    _refuse(body, REFUSED_GATEWAY)
    # fmt: skip
    row = await store.must(
        call.session,
        SERVICE,
        project,
        GATEWAYS,
        gateway_id,
        "gateway",
        location=location,
        lock=True,
    )
    new = dict(row.body)
    if "apiConfig" in body:
        new["apiConfig"] = await _live_config(call, project, location, body)
    if "displayName" in body:
        new["displayName"] = str(body["displayName"])
    if "labels" in body:
        new["labels"] = _labels(body)
    new["updateTime"] = values.stamp(call.now)
    await store.save(call.session, row, new, call.now)
    return await _op(call, project, location, "update", new["name"], new)


async def gateway_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, gateway_id = route.names
    values.check_prefix(caller.network_prefix, gateway_id)
    # fmt: skip
    row = await store.must(
        call.session,
        SERVICE,
        project,
        GATEWAYS,
        gateway_id,
        "gateway",
        location=location,
        lock=True,
    )
    await store.remove(call.session, row)
    return await _op(call, project, location, "delete", row.body["name"], {})


def served_key(project: str, location: str, api_id: str, gateway_id: str) -> str:
    """The key of a gateway on the proxy: `<project>.<location>.<api>/<gateway>`, so that two
    gateways of two projects never share one. The proxy serves it under /gateway/<key>/."""
    return f"{project}.{location}.{api_id}/{gateway_id}"


async def gateways(session: AsyncSession) -> dict[str, tuple[proxy.Route, ...]]:
    """The routes of every active gateway, most specific first: a literal path before one with
    variables, then the longer path first."""
    out: dict[str, tuple[proxy.Route, ...]] = {}
    limit = google_network_settings().google_network_max_document_bytes
    for gateway in await store.everything(session, SERVICE, GATEWAYS):
        if gateway.body.get("state") != "ACTIVE":
            continue
        # fmt: skip
        api_id, config_id = _parse_config(
            str(gateway.body["apiConfig"]), gateway.project, gateway.location
        )
        # fmt: skip
        config = await store.find(
            session,
            SERVICE,
            gateway.project,
            CONFIGS,
            config_id,
            location=gateway.location,
            parent=api_id,
        )
        if config is None:
            continue
        contents = config.body["openapiDocuments"][0]["document"]["contents"]
        routes = google_openapi.routes(google_openapi.document_of(contents, limit))
        routes.sort(key=lambda route: (route.template.count("{"), -len(route.template)))
        key = served_key(gateway.project, gateway.location, api_id, gateway.name)
        out[key] = tuple(routes)
    return out


ROUTES: paths.Table = [
    ("GET", "projects/*/locations/*/apis", api_list),
    ("POST", "projects/*/locations/*/apis", api_create),
    ("GET", "projects/*/locations/*/apis/*", api_get),
    ("PATCH", "projects/*/locations/*/apis/*", api_patch),
    ("DELETE", "projects/*/locations/*/apis/*", api_delete),
    ("GET", "projects/*/locations/*/apis/*/configs", config_list),
    ("POST", "projects/*/locations/*/apis/*/configs", config_create),
    ("GET", "projects/*/locations/*/apis/*/configs/*", config_get),
    ("PATCH", "projects/*/locations/*/apis/*/configs/*", config_patch),
    ("DELETE", "projects/*/locations/*/apis/*/configs/*", config_delete),
    ("GET", "projects/*/locations/*/gateways", gateway_list),
    ("POST", "projects/*/locations/*/gateways", gateway_create),
    ("GET", "projects/*/locations/*/gateways/*", gateway_get),
    ("PATCH", "projects/*/locations/*/gateways/*", gateway_patch),
    ("DELETE", "projects/*/locations/*/gateways/*", gateway_delete),
]
