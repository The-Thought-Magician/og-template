"""The Azure Resource Manager part shared by the Azure SQL calls: the address, the api-version, the
caller, the JSON bodies, the resource envelope and the answers.

Azure's management address is
`/subscriptions/{sub}[/resourceGroups/{rg}]/providers/{namespace}/...`.
The namespace decides the service: `Microsoft.DBforPostgreSQL` is the Postgres server,
`Microsoft.Cache` is Azure Cache for Redis and Azure Managed Redis (`redisEnterprise`).
Every answer carries `x-ms-request-id`, and every refusal is Azure's own error body.
"""

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, unquote

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused

POSTGRES = "Microsoft.DBforPostgreSQL"
CACHE = "Microsoft.Cache"
# The audience of a token for Azure's management address, which these calls accept.
MANAGEMENT_AUDIENCE = "https://management.azure.com/"
NAMESPACES = {POSTGRES.lower(): POSTGRES, CACHE.lower(): CACHE}
# The api-versions this part answers, per namespace and first resource type ("*" is the rest).
SUPPORTED = {
    (POSTGRES.lower(), "*"): ("2026-10-01",),
    (CACHE.lower(), "redisenterprise"): ("2026-09-01",),
    (CACHE.lower(), "*"): ("2024-11-01",),
}
ROOT = re.compile(
    r"/subscriptions/(?P<sub>[^/]+)(?:/resourceGroups/(?P<rg>[^/]+))?"
    r"/providers/(?P<ns>[^/]+)(?:/(?P<rest>.+))?"
)
# Bodies are small. Azure's own limit is far above what these resources need.
MAX_JSON = 256 * 1024


@dataclass(frozen=True)
class Target:
    """A parsed management address. `pairs` are (type, name) steps, and `tail` is a last word
    with no name after it: a list (`flexibleServers`) or an action (`start`)."""

    subscription: str
    resource_group: str | None
    namespace: str
    pairs: tuple[tuple[str, str], ...]
    tail: str | None

    @property
    def family(self) -> str:
        """The first type or action word, in lower case. It picks the api-version."""
        if self.pairs:
            return self.pairs[0][0].lower()
        return (self.tail or "").lower()

    @property
    def type_path(self) -> str:
        """The resource type as Azure writes it, such as `flexibleServers/databases`."""
        return "/".join(kind for kind, _ in self.pairs)

    def resource_id(self) -> str:
        """The id of the resource the pairs name, such as .../flexibleServers/x/databases/d."""
        group = f"/resourceGroups/{self.resource_group}" if self.resource_group else ""
        path = f"/subscriptions/{self.subscription}{group}/providers/{self.namespace}"
        return path + "".join(f"/{kind}/{value}" for kind, value in self.pairs)

    def child(self, kind: str, name: str) -> "Target":
        """The target of a child resource of this one."""
        return Target(
            self.subscription,
            self.resource_group,
            self.namespace,
            self.pairs + ((kind, name),),
            None,
        )


def parse(raw_path: str) -> Target | None:
    """The address as a Target, or None when it is not an Azure management address of ours."""
    found = ROOT.fullmatch(raw_path)
    if found is None:
        return None
    namespace = NAMESPACES.get(unquote(found["ns"]).lower())
    if namespace is None:
        return None
    tokens = [unquote(part) for part in found["rest"].split("/")] if found["rest"] else []
    pairs = tuple((tokens[i], tokens[i + 1]) for i in range(0, len(tokens) - 1, 2))
    tail = tokens[-1] if len(tokens) % 2 else None
    return Target(found["sub"], found["rg"], namespace, pairs, tail)


def query_of(call: Call) -> dict[str, str]:
    return dict(parse_qsl(call.request.query, keep_blank_values=True))


def check_version(call: Call, target: Target) -> str:
    """Refuses a missing or unknown api-version, in Azure's words."""
    key = (target.namespace.lower(), target.family)
    supported = SUPPORTED.get(key) or SUPPORTED[(target.namespace.lower(), "*")]
    version = query_of(call).get("api-version", "")
    if not version:
        raise Refused(
            "MissingApiVersionParameter",
            "The api-version query parameter (?api-version=) is required for all requests.",
        )
    if version not in supported:
        listed = ", ".join(supported)
        raise Refused(
            "InvalidApiVersionParameter",
            f"The api-version '{version}' is invalid. The supported versions are '{listed}'.",
        )
    return version


async def caller_of(call: Call) -> auth.Caller:
    """The bearer token of our Entra address, for Azure's management audience. Raises Refused."""
    return await auth.azure_management_caller(call)


def may_use(caller: auth.Caller, name: str) -> None:
    """A key with a SQL name prefix may use only the names that start with it."""
    prefix = caller.sql_prefix
    if prefix is None or not name.startswith(prefix):
        raise Refused(
            "AuthorizationFailed",
            "The client does not have authorization to perform this action on the resource.",
            403,
        )


def check_name(name: str, pattern: re.Pattern[str], what: str) -> None:
    if not pattern.fullmatch(name):
        raise Refused("InvalidResourceName", f"The {what} name '{name}' is not allowed.", 400)


def not_found(target: Target) -> Refused:
    """Azure's Not Found for the resource the target names (its last pair)."""
    name = target.pairs[-1][1] if target.pairs else ""
    text = f"{target.namespace}/{target.type_path}/{name}"
    return Refused(
        "ResourceNotFound",
        f"The Resource '{text}' under resource group '{target.resource_group}' was not found.",
        404,
    )


def body_of(call: Call) -> dict[str, Any]:
    """The JSON object sent, or an empty one when nothing was sent. Raises Refused otherwise."""
    if not call.request.body:
        return {}
    if len(call.request.body) > MAX_JSON:
        raise Refused("RequestEntityTooLarge", "The request content is too large.", 413)
    try:
        data = json.loads(call.request.body)
    except (ValueError, RecursionError):
        # Very deep nesting is a bad body too, not a server failure.
        data = None
    if not isinstance(data, dict):
        raise Refused(
            "InvalidRequestContent",
            "The request content was invalid and could not be deserialized.",
        )
    return data


def sku_of(value: Any) -> dict[str, Any]:
    """A sku is a JSON object, or nothing. Any other value is a bad request, not a server
    failure."""
    if not value:
        return {}
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", "The sku must be a JSON object.")
    return value


def properties_of(body: dict[str, Any]) -> dict[str, Any]:
    properties = body.get("properties") or {}
    if not isinstance(properties, dict):
        raise Refused("InvalidRequestContent", "The properties must be a JSON object.")
    return properties


def resource(
    target: Target,
    properties: dict[str, Any],
    *,
    location: str | None = None,
    tags: dict[str, str] | None = None,
    sku: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One resource in Azure's envelope. The target's last pair is the resource itself, and
    `type` is the full type, for example `Microsoft.DBforPostgreSQL/flexibleServers`. A child
    has no location, so none is written for it."""
    item: dict[str, Any] = {
        "id": target.resource_id(),
        "name": target.pairs[-1][1],
        "type": f"{target.namespace}/{target.type_path}",
        "tags": tags or {},
        "properties": properties,
    }
    if location is not None:
        item["location"] = location
    if sku is not None:
        item["sku"] = sku
    return item


def answer(payload: Any, request_id: str, status: int = 200) -> Response:
    return Response(
        json.dumps(payload),
        status,
        headers={"x-ms-request-id": request_id},
        media_type="application/json",
    )


def empty(request_id: str, status: int = 200) -> Response:
    """A finished long-running call: Azure's clients read no body, only the status."""
    return Response(status_code=status, headers={"x-ms-request-id": request_id})


def render(refused: Refused, request_id: str) -> Response:
    body = {"error": {"code": refused.code, "message": refused.message}}
    return answer(body, request_id, refused.status)


def list_of(items: list[dict[str, Any]]) -> dict[str, Any]:
    """A list without a next link: every item is in this one page."""
    return {"value": items}
