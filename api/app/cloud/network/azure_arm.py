"""The shared part of the Azure Resource Manager calls of the network part: the path, the
api-version, the subscription and resource group, the location, names, conditional headers,
paging, the envelope of a resource and the error shape. Every azure_*.py handler uses these, so
the refusals read the same for DNS, API Management, gateways and certificates.

ARM names are not case sensitive, so provider and type names are compared in lower case. Names
of our own resources are unique on this server, as our DNS server and our proxy need them.
"""

import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.network.settings_amazon import network_settings
from app.cloud.network.settings_azure import azure_network_settings

HEX = r"[0-9a-fA-F]"
SUBSCRIPTION = re.compile(rf"{HEX}{{8}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{4}}-{HEX}{{12}}")
GROUP = re.compile(r"(?!.*\.$)[-\w().]{1,90}")
# A name of one of our resources: letters, digits, dots, hyphens and underscores, 1 to 80 long.
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,78}[A-Za-z0-9_])?")
DIGITS = re.compile(r"[0-9]{1,12}")
TAGS_LIMIT = 50
TAGS_BAD = "tags is up to 50 text pairs, with names of 1 to 512 and values of up to 256."
PAGE_DEFAULT = 100
PAGE_MAX = 1000
MISSING_VERSION = "The api-version query parameter is required."
FORBIDDEN_NAME = "The key may not use this name on this server."
NOT_BUILT = "This call is not built on this server, so it is refused."


@dataclass(frozen=True)
class Route:
    """A path split into its scope and what follows the provider namespace."""

    subscription: str | None
    group: str | None
    # The provider namespace in lower case, for example microsoft.network.
    namespace: str
    # The type and names after the namespace, as sent: dnsZones, a zone, A, www.
    rest: tuple[str, ...]

    @property
    def kind(self) -> str:
        """The first part after the namespace, in lower case, or an empty text."""
        return self.rest[0].lower() if self.rest else ""


def parse(raw_path: str) -> Route | None:
    """The route of an ARM path, or None when the path has no provider in it."""
    parts = [unquote(part) for part in raw_path.strip("/").split("/")]
    subscription = group = None
    if len(parts) >= 2 and parts[0].lower() == "subscriptions":
        subscription, parts = parts[1], parts[2:]
        if len(parts) >= 2 and parts[0].lower() == "resourcegroups":
            group, parts = parts[1], parts[2:]
    if len(parts) < 2 or parts[0].lower() != "providers":
        return None
    return Route(subscription, group, parts[1].lower(), tuple(parts[2:]))


def check_scope(route: Route) -> None:
    """The subscription must be a GUID and the resource group a name Azure accepts."""
    if route.subscription is not None and not SUBSCRIPTION.fullmatch(route.subscription):
        raise Refused("InvalidSubscriptionId", "The subscription id is not valid.", 400)
    if route.group is not None and not GROUP.fullmatch(route.group):
        raise Refused("InvalidResourceGroupName", "The resource group name is not valid.", 400)


def check_version(query: Mapping[str, str], allowed: frozenset[str]) -> None:
    """Refuses a call without an api-version, or with one this server does not speak."""
    given = query.get("api-version")
    if given is None:
        raise Refused("MissingApiVersionParameter", MISSING_VERSION, 400)
    if given not in allowed:
        names = ", ".join(sorted(allowed))
        message = f"This server speaks api-version {names} here, not {given[:40]}."
        raise Refused("InvalidApiVersionParameter", message, 400)


def check_location(body: Mapping[str, Any]) -> str:
    """The location of a resource. This server has one location, and others are refused."""
    only = azure_network_settings().network_azure_location
    given = str(body.get("location") or only)
    if given.lower().replace(" ", "") != only:
        message = f"This server runs only in {only}, so {given[:40]} is not available."
        raise Refused("LocationNotAvailableForResourceType", message, 400)
    return only


def check_name(name: str, pattern: re.Pattern[str], what: str) -> str:
    if not pattern.fullmatch(name):
        raise Refused("InvalidResourceName", f"The {what} name is not valid.", 400)
    return name


def enabled(flag: str) -> None:
    """Refuses the call when the owner has not turned on its part, by its setting name."""
    if not getattr(network_settings(), flag):
        raise Refused(
            "ServiceDisabled",
            "This service is off on this server. The owner turns it on in the settings.",
            403,
        )


def may_use(caller: auth.Caller, name: str) -> None:
    """A key sees and changes only the names with its network prefix."""
    if not caller.may_use_network(name):
        raise Refused("AuthorizationFailed", FORBIDDEN_NAME, 403)


async def caller_of(call: Call) -> auth.Caller:
    """The key of the call. Raises Refused with 401 when the token is missing or wrong."""
    return await auth.azure_arm_caller(call)


def number(query: Mapping[str, str], name: str, low: int, high: int, default: int) -> int:
    """A whole number from the query, in range, or the default when it is not given. Only ASCII
    digits count: str.isdigit accepts other digits, which int() then refuses with an error."""
    if name not in query:
        return default
    text = query[name]
    if not DIGITS.fullmatch(text) or not low <= int(text) <= high:
        raise Refused("InvalidRequestContent", f"{name} is from {low} to {high}.", 400)
    return int(text)


def tags_of(body: Mapping[str, Any]) -> dict[str, str]:
    """The tags of a resource: text names and text values, up to 50 pairs, as ARM takes them."""
    value = body.get("tags") or {}
    if not isinstance(value, dict) or len(value) > TAGS_LIMIT:
        raise Refused("InvalidRequestContent", TAGS_BAD, 400)
    for key, text in value.items():
        if not isinstance(key, str) or not 1 <= len(key) <= 512 or not isinstance(text, str):
            raise Refused("InvalidRequestContent", TAGS_BAD, 400)
        if len(text) > 256:
            raise Refused("InvalidRequestContent", TAGS_BAD, 400)
    return {str(key): str(text) for key, text in value.items()}


def new_etag() -> str:
    return uuid.uuid4().hex


def condition(headers: Mapping[str, str], etag: str | None) -> None:
    """If-Match and If-None-Match as ARM reads them: a changed or missing resource fails."""
    wanted = headers.get("if-match")
    if wanted is not None and wanted != "*" and (etag is None or wanted.strip('"') != etag):
        raise Refused("PreconditionFailed", "The resource changed. Read it again first.", 412)
    if headers.get("if-none-match") == "*" and etag is not None:
        raise Refused("PreconditionFailed", "The resource already exists.", 412)


def resource_id(subscription: str, group: str, kind: str, name: str, *children: str) -> str:
    """The ARM id of a resource, with the names of its children after it."""
    base = f"/subscriptions/{subscription}/resourceGroups/{group}/providers/{kind}/{name}"
    return "/".join([base, *children])


def envelope(
    kind: str,
    rid: str,
    name: str,
    location: str | None,
    etag: str,
    properties: Mapping[str, Any],
    tags: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """A resource as ARM shows it: id, name, type, location, etag, tags and properties."""
    body: dict[str, Any] = {"id": rid, "name": name, "type": kind}
    if location is not None:
        body["location"] = location
    body.update(etag=etag, tags=dict(tags or {}), properties=dict(properties))
    return body


def page(call: Call, items: Sequence[Any], query: Mapping[str, str]) -> dict[str, Any]:
    """One page of a list, with a nextLink when more follow. The token is the next position."""
    top = number(query, "$top", 1, PAGE_MAX, PAGE_DEFAULT)
    start = number(query, "$skiptoken", 0, 10**9, 0)
    body: dict[str, Any] = {"value": list(items[start : start + top])}
    if start + top < len(items):
        more = dict(query) | {"$skiptoken": str(start + top)}
        link = f"{auth.public_url(call.settings)}{call.request.raw_path}?{urlencode(more)}"
        body["nextLink"] = link
    return body


def reply(call: Call, body: Any, status: int = 200, etag: str | None = None) -> Response:
    headers = {"x-ms-request-id": call.request.request_id}
    if etag is not None:
        headers["ETag"] = etag
    return Response(json.dumps(body), status, headers=headers, media_type="application/json")


def empty(call: Call, status: int = 200) -> Response:
    return Response(status_code=status, headers={"x-ms-request-id": call.request.request_id})


def parse_query(call: Call) -> dict[str, str]:
    return dict(parse_qsl(call.request.query, keep_blank_values=True))


def render(refused: Refused, request_id: str) -> Response:
    """The ARM error body: the code and the message, in Azure's own shape."""
    body = {"error": {"code": refused.code, "message": refused.message}}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"x-ms-request-id": request_id},
        media_type="application/json",
    )


def absent_or_empty(body: Mapping[str, Any], key: str) -> bool:
    """True when a list or object the cloud would use is not sent, or is empty."""
    value = body.get(key)
    return value is None or value == [] or value == {}


def refuse_if_sent(body: Mapping[str, Any], keys: Sequence[str], what: str) -> None:
    """Refuses the features this server does not run. They are never kept and ignored."""
    for key in keys:
        if not absent_or_empty(body, key):
            raise Refused("NotSupported", f"{what} ({key}) is not run on this server.", 400)


# The top-level members a resource takes; the ones Azure sets itself are read and dropped.
TOP = frozenset({"location", "tags", "properties"})
TOP_READ_ONLY = frozenset({"id", "name", "type", "etag", "systemData"})


def body_of(call: Call, allowed: frozenset[str] = TOP) -> dict[str, Any]:
    """The JSON object a call sends. A body that is not one is refused in Azure's words, and so is
    a top-level member the resource does not take, rather than one kept and ignored."""
    try:
        loaded: object = json.loads(call.request.body or b"{}")
    except ValueError:
        raise Refused("InvalidRequestContent", "The request body is not JSON.", 400) from None
    if not isinstance(loaded, dict):
        raise Refused("InvalidRequestContent", "The request body is a JSON object.", 400)
    for key, value in loaded.items():
        if key in allowed or key in TOP_READ_ONLY or value in (None, [], {}):
            continue
        raise Refused("NotSupported", f"{key} is not run on this server.", 400)
    return loaded


def properties_of(body: Mapping[str, Any]) -> dict[str, Any]:
    """The properties object of a body, which may be missing; it is never a list or a text."""
    value = body.get("properties") or {}
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", "properties is a JSON object.", 400)
    return value


def not_found(what: str) -> Refused:
    return Refused("ResourceNotFound", f"The {what} was not found.", 404)


def unknown_call() -> Refused:
    return Refused("NotFound", "There is no call at this address on this server.", 404)


def in_scope(subscription: str, group: str, route: Route) -> bool:
    """A resource is seen only in the subscription and resource group the call names."""
    if route.subscription is not None and subscription.lower() != route.subscription.lower():
        return False
    return route.group is None or group.lower() == route.group.lower()


def list_scope(route: Route) -> tuple[str | None, str | None]:
    """The subscription and group a list filters by, in lower case, or None for all of them."""
    sub = route.subscription.lower() if route.subscription is not None else None
    return sub, route.group.lower() if route.group is not None else None
