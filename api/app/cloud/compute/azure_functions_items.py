"""The calls under a function app: its functions, and the keys of the host and of each function.

A key value is returned only by the call that makes it, and by the list calls that Azure has for
keys. Values are stored encrypted, so a database copy does not show them.
"""

import json
from typing import Any

from starlette.responses import JSONResponse, Response

from app.cloud.call import Call, Refused
from app.cloud.compute import azure_functions_arm as arm
from app.cloud.compute import azure_functions_store as store
from app.cloud.compute.settings_azure import azure_functions_settings
from app.cloud.compute.tables_azure import AzureFunction, CloudFunctionApp, CloudFunctionSecret

DENIED = Refused("AuthorizationFailed", "This key may not use that function app.", 403)
MAX_CONFIG_BYTES = 256 * 1024
MAX_FILES = 64
MAX_FILE_BYTES = 64 * 1024
MASTER_NAME = "_master"


def not_found(group: str, name: str) -> Refused:
    return Refused(
        "ResourceNotFound",
        f"The Resource 'Microsoft.Web/sites/{name}' under resource group '{group}' was not found.",
        404,
    )


async def load(
    call: Call, caller: Any, subscription: str, group: str, app: str
) -> CloudFunctionApp:
    key = app.lower()
    if not arm.may_use_app(caller, key):
        raise DENIED
    row = await store.find_app(call.session, subscription, group.lower(), key)
    if row is None:
        raise not_found(group, app)
    return row


async def load_function(call: Call, app: CloudFunctionApp, name: str) -> AzureFunction:
    row = await store.find_function(call.session, app.id, name.lower())
    if row is None:
        raise Refused(
            "ResourceNotFound",
            f"The Resource 'Microsoft.Web/sites/{app.name}/functions/{name}' was not found.",
            404,
        )
    return row


def function_of(subscription: str, app: CloudFunctionApp, row: AzureFunction) -> dict[str, Any]:
    return arm.function_json(
        subscription,
        app.resource_group,
        app.name,
        row.name,
        row.language,
        row.is_disabled,
        row.config,
        row.files,
    )


def function_name(params: dict[str, str | None]) -> str:
    return arm.check(arm.FUNCTION_NAME, str(params["function"]), "function name")


def dict_of(value: Any, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", f"{what} must be a JSON object.", 400)
    return value


def files_of(value: Any) -> dict[str, str]:
    files = dict_of(value, "files")
    if len(files) > MAX_FILES:
        raise Refused("InvalidRequestContent", f"A function has at most {MAX_FILES} files.", 400)
    checked: dict[str, str] = {}
    for name, text in files.items():
        arm.plain_string(name, "A file name", 256)
        checked[name] = arm.plain_string(text, "A file", MAX_FILE_BYTES)
    return checked


def config_of(value: Any) -> dict[str, Any]:
    config = dict_of(value, "config")
    if len(json.dumps(config)) > MAX_CONFIG_BYTES:
        raise Refused("RequestEntityTooLarge", "The function config is too large.", 413)
    return config


async def list_functions(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await load(call, caller, subscription, group, app)
    rows = await store.functions_of(call.session, row.id)
    return JSONResponse({"value": [function_of(subscription, row, item) for item in rows]})


async def get_function(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await load(call, caller, subscription, group, app)
    item = await load_function(call, row, function_name(params))
    return JSONResponse(function_of(subscription, row, item))


async def put_function(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await load(call, caller, subscription, group, app)
    name = function_name(params)
    body = arm.json_body(call)
    arm.only_keys(body, frozenset({"properties", "kind"}), "The function")
    if "kind" in body and arm.KIND_PREFIX not in arm.plain_string(body["kind"], "kind", 64).lower():
        raise Refused("InvalidRequestContent", "A function's kind must name functionapp.", 400)
    props = dict_of(body.get("properties"), "properties")
    arm.only_keys(props, arm.FUNCTION_PROPERTIES, "properties")
    fields = {
        "config": config_of(props.get("config")),
        "files": files_of(props.get("files")),
        "language": arm.plain_string(props.get("language", ""), "language", 32),
        "is_disabled": arm.plain_bool(props.get("isDisabled", False), "isDisabled"),
    }
    existing = await store.find_function(call.session, row.id, name.lower())
    created = existing is None
    if existing is None:
        limit = azure_functions_settings().cloud_azure_functions_max_functions
        if await store.count_functions(call.session, row.id) >= limit:
            raise Refused(
                "QuotaExceeded", "This function app already holds the most functions allowed.", 409
            )
        existing = AzureFunction(
            app_id=row.id, name=name, name_key=name.lower(), created_at=call.now
        )
        call.session.add(existing)
    for field, value in fields.items():
        setattr(existing, field, value)
    existing.updated_at = call.now
    await call.session.flush()
    if created:
        # Azure makes a default key for each new function.
        await store.new_secret(
            call.session,
            call.settings,
            row.id,
            store.function_scope(name.lower()),
            "key",
            "default",
            arm.new_key(),
        )
    return JSONResponse(function_of(subscription, row, existing), status_code=201)


async def delete_function(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await load(call, caller, subscription, group, app)
    item = await load_function(call, row, function_name(params))
    await store.delete_function(call.session, item)
    return Response(status_code=204)


async def function_keys(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await load(call, caller, subscription, group, app)
    item = await load_function(call, row, function_name(params))
    rows = await store.secrets_of(call.session, row.id, store.function_scope(item.name_key), "key")
    return JSONResponse(
        {"properties": {r.name: store.secret_value(call.settings, r) for r in rows}}
    )


async def function_key_put(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await load(call, caller, subscription, group, app)
    item = await load_function(call, row, function_name(params))
    return await put_key(call, row, store.function_scope(item.name_key), "key", params)


async def function_key_delete(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await load(call, caller, subscription, group, app)
    item = await load_function(call, row, function_name(params))
    return await delete_key(call, row, store.function_scope(item.name_key), "key", params)


async def host_keys(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await load(call, caller, subscription, group, app)
    master = await store.find_secret(call.session, row.id, "host", "masterKey", MASTER_NAME)
    answer: dict[str, Any] = {
        "masterKey": "" if master is None else store.secret_value(call.settings, master),
        "functionKeys": {},
        "systemKeys": {},
    }
    for kind in arm.KEY_TYPES:
        rows = await store.secrets_of(call.session, row.id, "host", kind)
        answer[kind] = {r.name: store.secret_value(call.settings, r) for r in rows}
    return JSONResponse(answer)


async def host_key_put(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await load(call, caller, subscription, group, app)
    return await put_key(call, row, "host", host_kind(params), params)


async def host_key_delete(
    call: Call, caller: Any, subscription: str, group: str, app: str, params: dict[str, str | None]
) -> Response:
    row = await load(call, caller, subscription, group, app)
    return await delete_key(call, row, "host", host_kind(params), params)


def host_kind(params: dict[str, str | None]) -> str:
    kind = str(params["kind"])
    if kind == "masterKey":
        raise Refused("InvalidRequestContent", "The master key cannot be changed here.", 400)
    if kind not in arm.KEY_TYPES:
        raise Refused("InvalidRequestContent", "The key type is not one this machine keeps.", 400)
    return kind


async def put_key(
    call: Call, row: CloudFunctionApp, scope: str, kind: str, params: dict[str, str | None]
) -> Response:
    name = arm.check(arm.KEY_NAME, str(params["key"]), "key name")
    body = arm.json_body(call)
    arm.only_keys(body, frozenset({"name", "value"}), "The key")
    if "name" in body and body["name"] != name:
        raise Refused(
            "InvalidRequestContent", "The key name in the body must match the address.", 400
        )
    value = arm.plain_string(body["value"], "key value", 256) if "value" in body else arm.new_key()
    if not arm.KEY_VALUE.fullmatch(value):
        raise Refused(
            "InvalidRequestContent", "A key value is 8 to 256 letters, digits or _.~+/=-.", 400
        )
    existing: CloudFunctionSecret | None = await store.find_secret(
        call.session, row.id, scope, kind, name
    )
    if existing is None:
        limit = azure_functions_settings().cloud_azure_functions_max_keys
        arm.check_key_room(await store.count_secrets(call.session, row.id, scope, kind), limit)
        await store.new_secret(call.session, call.settings, row.id, scope, kind, name, value)
        status = 201
    else:
        existing.value_box = store.seal(call.settings, value)
        status = 200
    return JSONResponse({"name": name, "value": value}, status_code=status)


async def delete_key(
    call: Call, row: CloudFunctionApp, scope: str, kind: str, params: dict[str, str | None]
) -> Response:
    name = arm.check(arm.KEY_NAME, str(params["key"]), "key name")
    existing = await store.find_secret(call.session, row.id, scope, kind, name)
    if existing is None:
        raise Refused("ResourceNotFound", f"The key '{name}' was not found.", 404)
    await call.session.delete(existing)
    await call.session.flush()
    return Response(status_code=204)


HANDLERS: dict[str, dict[str, arm.Handler]] = {
    "functions": {"GET": list_functions},
    "function": {"GET": get_function, "PUT": put_function, "DELETE": delete_function},
    "function_keys": {"POST": function_keys},
    "function_key": {"PUT": function_key_put, "DELETE": function_key_delete},
    "host_keys": {"POST": host_keys},
    "host_key": {"PUT": host_key_put, "DELETE": host_key_delete},
}
