"""Shared parts of the Azure Functions calls: the Entra sign-in for the management audience, the
name and body rules, the ARM error shape and the JSON that Azure Resource Manager returns.

The error codes here are named by this server, not copied from Azure's list. The docs mark each
one as not confirmed.
"""

import json
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from starlette.responses import JSONResponse, Response

from app.cloud import auth
from app.cloud.call import Call, Refused

# One handler: the call, the caller, subscription, group, app name and the route parameters.
Handler = Callable[[Call, auth.Caller, str, str, str, dict[str, str | None]], Awaitable[Response]]
API_VERSION = "2025-05-01"
# The version the official web client 11.1.0 sends by default: the same shapes.
NEWER_API_VERSION = "2026-08-01"
ARM_AUDIENCES = frozenset({"https://management.azure.com/", "https://management.azure.com"})
MAX_DEPTH = 12
MAX_TAGS = 50
MAX_SETTINGS = 100

SUBSCRIPTION = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
RESOURCE_GROUP = re.compile(r"[-A-Za-z0-9._()]{1,90}")
APP_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,58}[A-Za-z0-9])")
FUNCTION_NAME = re.compile(r"[A-Za-z0-9_-]{1,128}")
KEY_NAME = re.compile(r"[A-Za-z0-9_-]{1,128}")
KEY_VALUE = re.compile(r"[A-Za-z0-9_.~+/=-]{8,256}")
LOCATION = re.compile(r"[a-z0-9]{1,64}")
KEY_TYPES = frozenset({"functionKeys", "systemKeys"})
SITE_PROPERTIES = frozenset({"httpsOnly", "siteConfig"})
SITE_CONFIG = frozenset({"appSettings"})
FUNCTION_PROPERTIES = frozenset({"config", "files", "language", "isDisabled"})
KIND_PREFIX = "functionapp"


def check(pattern: re.Pattern[str], value: str, what: str) -> str:
    """The name as sent, when it matches the pattern. The name goes into no query text: it is a
    value for the ORM, and a name with a character outside the pattern is refused here."""
    if not pattern.fullmatch(value) or value.endswith("."):
        raise Refused("InvalidResourceName", f"The {what} is not a valid name.", 400)
    return value


def only_keys(body: Mapping[str, Any], allowed: frozenset[str], where: str) -> None:
    """Refuses a property this machine does not build, rather than storing and ignoring it."""
    for key in body:
        if key not in allowed:
            raise Refused(
                "InvalidRequestContent",
                f'{where} has "{str(key)[:40]}", which is not built on this machine.',
                400,
            )


def json_body(call: Call) -> dict[str, Any]:
    if not call.request.body:
        raise Refused("InvalidRequestContent", "The request needs a JSON body.", 400)
    try:
        value = json.loads(call.request.body)
    except (ValueError, RecursionError):
        raise Refused("InvalidRequestContent", "The body is not valid JSON.", 400) from None
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", "The body must be a JSON object.", 400)
    check_depth(value, 0)
    return value


def check_depth(value: Any, depth: int) -> None:
    """Refuses a body nested deeper than MAX_DEPTH. The JSON parser is not asked for more."""
    if depth > MAX_DEPTH:
        raise Refused("InvalidRequestContent", "The body is nested too deeply.", 400)
    if isinstance(value, dict):
        for item in value.values():
            check_depth(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            check_depth(item, depth + 1)


def plain_string(value: Any, what: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise Refused(
            "InvalidRequestContent", f"{what} must be text of at most {limit} characters.", 400
        )
    return value


def plain_bool(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise Refused("InvalidRequestContent", f"{what} must be true or false.", 400)
    return value


def tags_of(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > MAX_TAGS:
        raise Refused(
            "InvalidRequestContent", f"Tags must be an object of at most {MAX_TAGS} names.", 400
        )
    return {
        plain_string(name, "A tag name", 512): plain_string(tag, "A tag value", 256)
        for name, tag in value.items()
    }


def settings_of(value: Any, limit: int) -> dict[str, str]:
    """App settings from a site's siteConfig.appSettings, a list of name and value pairs."""
    if not isinstance(value, list) or len(value) > limit:
        raise Refused(
            "InvalidRequestContent", f"App settings must be a list of at most {limit} pairs.", 400
        )
    settings: dict[str, str] = {}
    for pair in value:
        if not isinstance(pair, dict):
            raise Refused(
                "InvalidRequestContent",
                "Each app setting must be an object with name and value.",
                400,
            )
        only_keys(pair, frozenset({"name", "value"}), "An app setting")
        name = plain_string(pair.get("name"), "An app setting name", 512)
        settings[name] = plain_string(pair.get("value", ""), "An app setting value", 32768)
    return settings


def render(refused: Refused, request_id: str) -> Response:
    return JSONResponse(
        {"error": {"code": refused.code, "message": refused.message}},
        status_code=refused.status,
        headers={"x-ms-request-id": request_id},
    )


def new_key() -> str:
    """A random key value, 43 characters of the form KEY_VALUE accepts."""
    return secrets.token_urlsafe(32)


async def arm_caller(call: Call) -> auth.Caller:
    """The caller of an ARM call: a bearer token for the management audience, signed by our keys.
    Uses auth's token check; those two are private names in auth.py, and the calls use them on
    purpose."""
    token = auth.bearer(call.request.headers)
    if token is None:
        raise Refused("AuthenticationFailed", "Send a bearer token from the Microsoft login.", 401)
    claims, key = await auth._our_token(call, token, "azure")
    if claims.get("aud") not in ARM_AUDIENCES:
        raise Refused("AuthenticationFailed", "The token is for another resource.", 401)
    return auth._caller(key)


def may_use_app(caller: auth.Caller, name_key: str) -> bool:
    """A key with no function prefix can use no function app. A prefix, as for queues, limits it."""
    prefix = caller.function_prefix
    return prefix is not None and name_key.startswith(prefix.lower())


def site_id(subscription: str, group: str, name: str) -> str:
    return (
        f"/subscriptions/{subscription}/resourceGroups/{group}/providers/Microsoft.Web/sites/{name}"
    )


def site_json(
    subscription: str,
    group: str,
    name: str,
    location: str,
    kind: str,
    tags: dict[str, str],
    https_only: bool,
    state: str,
) -> dict[str, Any]:
    return {
        "id": site_id(subscription, group, name),
        "name": name,
        "type": "Microsoft.Web/sites",
        "location": location,
        "kind": kind,
        "tags": tags,
        "properties": {"state": state, "httpsOnly": https_only, "siteConfig": {}},
    }


def function_json(
    subscription: str,
    group: str,
    app: str,
    name: str,
    language: str,
    is_disabled: bool,
    config: dict[str, Any],
    files: dict[str, str],
) -> dict[str, Any]:
    return {
        "id": f"{site_id(subscription, group, app)}/functions/{name}",
        "name": f"{app}/{name}",
        "type": "Microsoft.Web/sites/functions",
        "kind": KIND_PREFIX,
        "properties": {
            "name": name,
            "language": language,
            "isDisabled": is_disabled,
            "config": config,
            "files": files,
        },
    }


def check_key_room(count: int, limit: int) -> None:
    if count >= limit:
        raise Refused(
            "QuotaExceeded", f"This scope already has {limit} keys, the most on this machine.", 409
        )
