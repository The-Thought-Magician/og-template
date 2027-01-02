"""Shared parts of the Azure container and virtual machine calls: the Entra sign-in for the
management
audience, the name and body rules, the ARM error shape and the JSON that Azure Resource Manager
returns.

The error codes here are named by this server, not copied from Azure's list. The docs mark each one
as not confirmed.
"""

import json
import re
from collections.abc import Mapping
from typing import Any

from starlette.responses import JSONResponse, Response

from app.cloud import auth
from app.cloud.call import Call, Refused

# The api-version each provider answers. Any other version is refused, so no call is answered in a
# shape we did not check.
API_VERSIONS: dict[str, str] = {
    "Microsoft.App": "2026-07-01",
    "Microsoft.ContainerInstance": "2025-09-01",
    "Microsoft.Compute": "2024-07-01",
}
# A second version a provider answers in the same shapes: the official container group client 12.0.0
# sends 2026-07-01, and the older ones 2025-09-01. The official compute client 39.1.0 sends
# 2026-04-01 for virtual machines.
NEWER_VERSIONS: dict[str, str] = {
    "Microsoft.ContainerInstance": "2026-07-01",
    "Microsoft.Compute": "2026-04-01",
}
ARM_AUDIENCES = frozenset({"https://management.azure.com/", "https://management.azure.com"})
MAX_DEPTH = 12
MAX_TAGS = 50
MAX_TEXT = 4096

SUBSCRIPTION = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
RESOURCE_GROUP = re.compile(r"[-A-Za-z0-9._()]{1,90}")
LOCATION = re.compile(r"[a-z0-9]{1,64}")
# A name that can be used as a Docker name too, so no name reaches the driver in a form it refuses.
DOCKER_SAFE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


def check(pattern: re.Pattern[str], value: str, what: str) -> str:
    """The name as sent, when it matches the pattern. The name is a value for the ORM, never query
    text."""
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


def plain_string(value: Any, what: str, limit: int = MAX_TEXT) -> str:
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise Refused(
            "InvalidRequestContent", f"{what} must be text of at most {limit} characters.", 400
        )
    return value


def plain_bool(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise Refused("InvalidRequestContent", f"{what} must be true or false.", 400)
    return value


def plain_int(value: Any, what: str, low: int, high: int) -> int:
    """A whole number in a range. A bool is not accepted as a number, though Python reads it as
    one."""
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refused(
            "InvalidRequestContent", f"{what} must be a whole number from {low} to {high}.", 400
        )
    return value


def plain_number(value: Any, what: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise Refused(
            "InvalidRequestContent", f"{what} must be a number from {low:g} to {high:g}.", 400
        )
    return float(value)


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


def api_version_ok(provider: str, version: str | None) -> None:
    """A missing api-version, or one this provider does not answer here, is refused with the cloud's
    code."""
    allowed = [API_VERSIONS[provider]]
    if provider in NEWER_VERSIONS:
        allowed.append(NEWER_VERSIONS[provider])
    if version not in allowed:
        raise Refused(
            "InvalidApiVersionParameter",
            f"The api-version must be {' or '.join(allowed)} for this service.",
            400,
        )


def error_response(code: str, message: str, status: int, request_id: str) -> Response:
    return JSONResponse(
        {"error": {"code": code, "message": message}},
        status_code=status,
        headers={"x-ms-request-id": request_id},
    )


def render(refused: Refused, request_id: str) -> Response:
    return error_response(refused.code, refused.message, refused.status, request_id)


async def arm_caller(call: Call) -> auth.Caller:
    """The caller of an ARM call: a bearer token for the management audience, signed by our keys."""
    token = auth.bearer(call.request.headers)
    if token is None:
        raise Refused("AuthenticationFailed", "Send a bearer token from the Microsoft login.", 401)
    claims, key = await auth._our_token(call, token, "azure")
    if claims.get("aud") not in ARM_AUDIENCES:
        raise Refused("AuthenticationFailed", "The token is for another resource.", 401)
    return auth._caller(key)


def may_use(prefix: str | None, name_key: str) -> bool:
    """A key names the prefix it may use, per kind of resource. No prefix means no use of that
    kind."""
    return prefix is not None and name_key.startswith(prefix.lower())


def refuse_unless(allowed: bool, code: str, message: str, status: int = 403) -> None:
    if not allowed:
        raise Refused(code, message, status)


def resource_id(subscription: str, group: str, provider: str, kind: str, name: str) -> str:
    return (
        f"/subscriptions/{subscription}/resourceGroups/{group}/providers/{provider}/{kind}/{name}"
    )


def over_limit(count: int, limit: int, what: str) -> None:
    """The count before a new one is added. The server keeps each kind under its own limit."""
    if count >= limit:
        raise Refused(
            "QuotaExceeded", f"This machine already has {limit} {what}, the most allowed.", 409
        )


def drop_read_only(body: dict[str, Any], names: frozenset[str]) -> dict[str, Any]:
    """Read-only fields are ignored on a write, as Azure ignores them, so they are removed rather
    than refused."""
    return {key: value for key, value in body.items() if key not in names}


def list_json(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Every item in one page. Azure's nextLink is left out because no page is ever cut short."""
    return {"value": items}
