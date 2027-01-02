"""Azure Functions: the management calls of function apps (Microsoft.Web/sites, kind functionapp).

A call is an Azure Resource Manager call on `/subscriptions/{id}[/resourceGroups/{group}]/providers/
Microsoft.Web/sites...`. Only function apps are built, and only the calls listed in
docs/cloud/compute-azure.md. Every other Microsoft.Web call is refused with a plain sentence.
Running function code (the HTTP trigger on an app's host) is not an ARM call and is not built.
"""

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl

from starlette.responses import JSONResponse, Response

from app.cloud.call import Call, Refused
from app.cloud.compute import azure_functions_arm as arm
from app.cloud.compute import azure_functions_items as items
from app.cloud.compute import azure_functions_store as store
from app.cloud.compute.settings_azure import azure_functions_settings

INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidRequestContent", "A value holds a character that cannot be stored.", 400)
NOT_ON = Refused(
    "FeatureNotEnabled",
    "Azure Functions is off on this machine. Set CLOUD_AZURE_FUNCTIONS=true to turn it on.",
    409,
)
INVALID_URI = Refused(
    "InvalidUri", "The address names no Azure Functions operation on this machine.", 400
)
SYNC = Refused(
    "OperationNotSupported",
    "Syncing triggers needs the function runtime, which this machine does not run.",
    409,
)

APPS = re.compile(
    r"/subscriptions/(?P<sub>[^/]+)(?:/resourceGroups/(?P<rg>[^/]+))?"
    r"/providers/Microsoft\.Web/sites(?P<rest>(?:/.*)?)",
    re.IGNORECASE,
)
# The route of each path below the sites, with the methods it answers. Shapes not listed here
# (slots, workflows, web apps' own calls) are refused as an invalid address.
ROUTES: tuple[tuple[re.Pattern[str], str, frozenset[str]], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), name, frozenset(methods))
    for pattern, name, methods in [
        (r"", "apps", {"GET"}),
        (r"/(?P<app>[^/]+)", "app", {"GET", "PUT", "PATCH", "DELETE"}),
        (r"/(?P<app>[^/]+)/(?P<action>start|stop|restart)", "action", {"POST"}),
        (r"/(?P<app>[^/]+)/config/appsettings/list", "appsettings", {"POST"}),
        (r"/(?P<app>[^/]+)/host/default/listkeys", "host_keys", {"POST"}),
        (r"/(?P<app>[^/]+)/host/default/sync", "sync", {"POST"}),
        (
            r"/(?P<app>[^/]+)/host/default/(?P<kind>[^/]+)/(?P<key>[^/]+)",
            "host_key",
            {"PUT", "DELETE"},
        ),
        (r"/(?P<app>[^/]+)/functions", "functions", {"GET"}),
        (r"/(?P<app>[^/]+)/functions/(?P<function>[^/]+)", "function", {"GET", "PUT", "DELETE"}),
        (r"/(?P<app>[^/]+)/functions/(?P<function>[^/]+)/listkeys", "function_keys", {"POST"}),
        (
            r"/(?P<app>[^/]+)/functions/(?P<function>[^/]+)/keys/(?P<key>[^/]+)",
            "function_key",
            {"PUT", "DELETE"},
        ),
    ]
)
STATES = {"start": "Running", "stop": "Stopped", "restart": "Running"}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return APPS.fullmatch(raw_path) is not None


def route(raw_path: str, method: str) -> tuple[str, dict[str, str | None]]:
    found = APPS.fullmatch(raw_path)
    if found is None:
        raise INVALID_URI
    for pattern, name, methods in ROUTES:
        hit = pattern.fullmatch(found["rest"])
        if hit is None:
            continue
        if method not in methods:
            raise Refused("MethodNotAllowed", f"This address does not take {method}.", 405)
        params: dict[str, str | None] = {"sub": found["sub"], "rg": found["rg"]}
        params.update(hit.groupdict())
        return name, params
    raise INVALID_URI


def check_api_version(query: str) -> None:
    version = dict(parse_qsl(query, keep_blank_values=True)).get("api-version")
    if version is None:
        raise Refused(
            "MissingApiVersionParameter", "The api-version query parameter is required.", 400
        )
    if version not in (arm.API_VERSION, arm.NEWER_API_VERSION):
        raise Refused(
            "InvalidApiVersionParameter",
            f"This machine takes api-version {arm.API_VERSION} or {arm.NEWER_API_VERSION} only.",
            400,
        )


async def answer(call: Call) -> Response:
    if not azure_functions_settings().cloud_azure_functions:
        raise NOT_ON
    name, params = route(call.request.raw_path, call.request.method)
    check_api_version(call.request.query)
    caller = await arm.arm_caller(call)
    subscription = arm.check(arm.SUBSCRIPTION, params["sub"] or "", "subscription id")
    if name == "apps":
        group = params["rg"]
        checked = (
            None if group is None else arm.check(arm.RESOURCE_GROUP, group, "resource group name")
        )
        return await list_apps(call, caller, subscription, checked)
    if params["rg"] is None:
        raise INVALID_URI
    group = arm.check(arm.RESOURCE_GROUP, params["rg"], "resource group name")
    app = arm.check(arm.APP_NAME, params["app"] or "", "function app name")
    handler = HANDLERS[name][call.request.method]
    return await handler(call, caller, subscription, group, app, params)


async def list_apps(call: Call, caller: Any, subscription: str, group: str | None) -> Response:
    rows = await store.apps_of(call.session, subscription, None if group is None else group.lower())
    return JSONResponse(
        {
            "value": [
                site_of(subscription, row) for row in rows if arm.may_use_app(caller, row.name_key)
            ]
        }
    )


def site_of(subscription: str, row: Any) -> dict[str, Any]:
    return arm.site_json(
        subscription,
        row.resource_group,
        row.name,
        row.location,
        row.kind,
        row.tags,
        row.https_only,
        row.state,
    )


async def get_app(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await items.load(call, caller, subscription, group, app)
    return JSONResponse(site_of(subscription, row))


async def put_app(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    key = app.lower()
    if not arm.may_use_app(caller, key):
        raise items.DENIED
    body = arm.json_body(call)
    arm.only_keys(body, frozenset({"location", "kind", "tags", "properties"}), "The function app")
    location = arm.check(
        arm.LOCATION, arm.plain_string(body.get("location"), "location", 64), "location"
    )
    kind = arm.plain_string(body.get("kind"), "kind", 64)
    if arm.KIND_PREFIX not in kind.lower():
        raise Refused(
            "InvalidRequestContent",
            "Only function apps are built here; kind must name functionapp.",
            400,
        )
    props = dict_of(body.get("properties"), "properties")
    arm.only_keys(props, arm.SITE_PROPERTIES, "properties")
    https_only = arm.plain_bool(props["httpsOnly"], "httpsOnly") if "httpsOnly" in props else False
    values = app_settings_of(props.get("siteConfig"))
    tags = arm.tags_of(body.get("tags"))
    row = await store.find_app(call.session, subscription, group.lower(), key)
    if row is None:
        settings = azure_functions_settings()
        if await store.count_apps(call.session) >= settings.cloud_azure_functions_max_apps:
            raise Refused(
                "QuotaExceeded", "This machine already holds the most function apps it allows.", 409
            )
        fields = {
            "subscription_id": subscription,
            "resource_group": group,
            "resource_group_key": group.lower(),
            "name": app,
            "name_key": key,
            "location": location,
            "kind": kind,
            "https_only": https_only,
            "state": "Running",
            "tags": tags,
            "settings_box": store.seal_settings(call.settings, values),
            "created_at": call.now,
            "updated_at": call.now,
        }
        row = await store.new_app(
            call.session, call.settings, fields, master=arm.new_key(), default=arm.new_key()
        )
    else:
        if row.location != location or row.kind != kind:
            raise Refused(
                "InvalidRequestContent",
                "The location and kind of a function app cannot change.",
                400,
            )
        row.tags = tags
        row.https_only = https_only
        row.settings_box = store.seal_settings(call.settings, values)
        row.updated_at = call.now
    return JSONResponse(site_of(subscription, row), status_code=200)


async def patch_app(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await items.load(call, caller, subscription, group, app)
    body = arm.json_body(call)
    arm.only_keys(body, frozenset({"tags", "properties"}), "The patch")
    if "tags" in body:
        row.tags = arm.tags_of(body["tags"])
    if "properties" in body:
        props = dict_of(body["properties"], "properties")
        arm.only_keys(props, arm.SITE_PROPERTIES, "properties")
        if "httpsOnly" in props:
            row.https_only = arm.plain_bool(props["httpsOnly"], "httpsOnly")
        if "siteConfig" in props:
            values = app_settings_of(props["siteConfig"])
            row.settings_box = store.seal_settings(call.settings, values)
    row.updated_at = call.now
    return JSONResponse(site_of(subscription, row), status_code=200)


async def delete_app(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await items.load(call, caller, subscription, group, app)
    await store.delete_app(call.session, row)
    return Response(status_code=200)


async def set_state(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await items.load(call, caller, subscription, group, app)
    row.state = STATES[str(params["action"]).lower()]
    row.updated_at = call.now
    return Response(status_code=200)


async def app_settings(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await items.load(call, caller, subscription, group, app)
    values = store.open_settings(call.settings, row.settings_box)
    return JSONResponse({"properties": values})


async def sync_triggers(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    await items.load(call, caller, subscription, group, app)
    raise SYNC


def dict_of(value: Any, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", f"{what} must be a JSON object.", 400)
    return value


def app_settings_of(site_config: Any) -> dict[str, str]:
    config = dict_of(site_config, "siteConfig")
    arm.only_keys(config, arm.SITE_CONFIG, "siteConfig")
    return arm.settings_of(config.get("appSettings", []), arm.MAX_SETTINGS)


Handlers = dict[str, dict[str, arm.Handler]]
HANDLERS: Handlers = {
    "app": {"GET": get_app, "PUT": put_app, "PATCH": patch_app, "DELETE": delete_app},
    "action": {"POST": set_state},
    "appsettings": {"POST": app_settings},
    "sync": {"POST": sync_triggers},
    **items.HANDLERS,
}


def render(refused: Refused, request_id: str) -> Response:
    return arm.render(refused, request_id)
