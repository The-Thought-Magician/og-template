"""The Google Cloud network calls, on the same server and port as the other clouds:

- Cloud DNS: `/dns/v1/...`
- Compute Engine load balancing: `/compute/v1/...` (forwarding rules, target proxies, URL maps,
  backend services, network endpoint groups, SSL certificates and operations)
- API Gateway: `/v1/projects/*/locations/*/apis|gateways/...`
- Certificate Manager: `/v1/projects/*/locations/*/certificates|certificateMaps/...`
- the operations of API Gateway and Certificate Manager, named `net-...`

The request decides the service from its address. Each service has a switch in settings_google;
with the switch off, a call that is known is refused with a plain sentence. The API Gateway and
Certificate Manager calls are also served over gRPC, by grpc_google.py.

Handler interface, as in the other cloud parts: `answer(call)` checks the caller, finds the route,
and runs it in `call.session`; `render` gives the cloud's error body; `INTERNAL` and `STORE` are
the refusals for a crash and for a value Postgres cannot store."""

import json
import re
from collections.abc import Mapping
from typing import Any

from starlette.responses import Response

from app.cloud import auth, google_hosts
from app.cloud.call import Call, Refused
from app.cloud.network import (
    google_backends,
    google_balancer,
    google_certs,
    google_compute,
    google_compute_maps,
    google_dns,
    google_gateway,
    google_ops,
    google_ssl,
)
from app.cloud.network import google_path as paths
from app.cloud.network import google_store as store
from app.cloud.network import google_values as values
from app.cloud.network.google_path import Route
from app.cloud.network.settings_google import google_network_settings

INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.", 400)
CONFLICT = Refused(
    "ABORTED",
    "The change conflicts with another one made at the same time. Try again.",
    409,
)
DNS_PREFIX = "/dns/v1/"
COMPUTE_PREFIX = "/compute/v1/"
NET_PREFIX = "/v1/"
GATEWAY_COLLECTIONS = ("apis", "gateways")
CERT_COLLECTIONS = (
    "certificates",
    "certificateMaps",
    "dnsAuthorizations",
    "certificateIssuanceConfigs",
    "trustConfigs",
)  # noqa: E501
LOCATION = re.compile(
    r"^/v1/projects/[^/]+/locations/[^/]+/("
    + "|".join(GATEWAY_COLLECTIONS + CERT_COLLECTIONS)
    + r")(/|:|$)"
)  # noqa: E501
NET_OPERATION = re.compile(
    r"^/v1/projects/[^/]+/locations/[^/]+/operations(/net-[A-Za-z0-9-]+)?(:|$)"
)
NET_APIS = ("apigateway", "certificatemanager")
LOCATIONS = ("global",)  # the location of a global certificate map, as Cloud Load Balancing uses it
SWITCH = {
    "dns": ("google_network_dns_enabled", "GOOGLE_NETWORK_DNS_ENABLED"),
    "compute": ("google_network_balancers_enabled", "GOOGLE_NETWORK_BALANCERS_ENABLED"),
    "apigateway": ("google_network_gateways_enabled", "GOOGLE_NETWORK_GATEWAYS_ENABLED"),
    "certificatemanager": (
        "google_network_certificates_enabled",
        "GOOGLE_NETWORK_CERTIFICATES_ENABLED",
    ),  # noqa: E501
}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    if raw_path.startswith(DNS_PREFIX):
        return google_hosts.only(headers, "dns")
    if raw_path.startswith(COMPUTE_PREFIX):
        return google_hosts.only(headers, "compute") and _compute_route(raw_path)
    if LOCATION.match(raw_path) is not None:
        return google_hosts.only(headers, *NET_APIS)
    found = NET_OPERATION.match(raw_path)
    # The list of operations is Secret Manager's too: this part takes it only for a Host that names
    # one of its APIs, and its own operations (the ones named net-) always.
    return (
        found is not None
        and google_hosts.only(headers, *NET_APIS)
        and (found.group(1) is not None or google_hosts.named(headers) is not None)
    )


def _compute_route(raw_path: str) -> bool:
    """Whether a Compute Engine address is one of this part's load balancer calls. The prefix is
    shared with the virtual machine calls, which the compute part answers, so only these claim."""
    found = paths.split(raw_path, COMPUTE_PREFIX)
    if found is None:
        return False
    segments, verb = found
    # Zone operations are the virtual machines' (the compute part lists them), except the ones this
    # part makes for its endpoint groups, which carry their own name prefix.
    if len(segments) > 4 and segments[2] == "zones" and segments[4] == "operations":
        if len(segments) < 6 or not google_ops.is_compute_net(segments[5]):
            return False
    for _method, pattern, _handler in _table("compute"):
        template, _, wanted = pattern.partition(":")
        if wanted == verb and paths.capture(template, segments) is not None:
            return True
    return False


def _unknown() -> Refused:
    return Refused("NOT_FOUND", "This Google network call is not known on this machine.", 404)


def _service(raw_path: str) -> tuple[str, str, list[str], str] | None:
    """The service, its API name, the segments after its prefix and the verb of the address."""
    if raw_path.startswith(DNS_PREFIX):
        found = paths.split(raw_path, DNS_PREFIX)
        return ("dns", "dns", *found) if found else None
    if raw_path.startswith(COMPUTE_PREFIX):
        found = paths.split(raw_path, COMPUTE_PREFIX)
        return ("compute", "compute", *found) if found else None
    found = paths.split(raw_path, NET_PREFIX)
    if found is None:
        return None
    segments = found[0]
    collection = segments[4] if len(segments) > 4 else ""
    if collection in GATEWAY_COLLECTIONS:
        return ("apigateway", "apigateway", *found)
    if collection in CERT_COLLECTIONS:
        return ("certificatemanager", "certificatemanager", *found)
    if collection == "operations":
        return ("operations", "apigateway", *found)
    return None


def _table(service: str) -> paths.Table:
    if service == "dns":
        return google_dns.ROUTES
    if service == "compute":
        return (
            google_balancer.ROUTES
            + google_compute_maps.ROUTES
            + google_backends.ROUTES
            + google_ssl.ROUTES
            + google_compute.OPERATIONS
            + google_compute.refused_table()
        )
    if service == "apigateway":
        return google_gateway.ROUTES + NET_OPERATIONS
    if service == "certificatemanager":
        return google_certs.ROUTES + NET_OPERATIONS
    return NET_OPERATIONS


async def _net_op_get(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    del caller
    project, location, name = route.names
    row = await google_ops.find_net(call.session, project, location, name)
    return dict(row.body)


async def _net_op_list(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    del caller
    query = paths.params(call.request.query)
    body = await google_ops.list_net(
        call.session, route.names[0], route.names[1], values.page_size(query.get("pageSize"))
    )  # noqa: E501
    return {"operations": body}


async def _net_op_delete(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    del caller
    project, location, name = route.names
    row = await google_ops.find_net(call.session, project, location, name)
    await store.remove(call.session, row)
    return {}


async def _net_op_cancel(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    del caller
    project, location, name = route.names
    await google_ops.find_net(call.session, project, location, name)
    raise values.precondition("The operation is already done, so it cannot be cancelled.")


NET_OPERATIONS: paths.Table = [
    ("GET", "projects/*/locations/*/operations", _net_op_list),
    ("GET", "projects/*/locations/*/operations/*", _net_op_get),
    ("DELETE", "projects/*/locations/*/operations/*", _net_op_delete),
    ("POST", "projects/*/locations/*/operations/*:cancel", _net_op_cancel),
]


def _check_switch(service: str) -> None:
    if service not in SWITCH:
        return
    flag, env = SWITCH[service]
    if not getattr(google_network_settings(), flag):  # the flag names are the settings fields
        raise values.not_built(
            f"This service is switched off on this machine; set {env}=true to turn it on."
        )  # noqa: E501


def _check_location(call: Call, service: str, route: Route) -> None:
    """API Gateway and Certificate Manager use the location of the machine, or `global`."""
    if service not in ("apigateway", "certificatemanager") or len(route.names) < 2:
        return
    if route.names[1] not in {call.settings.cloud_region, *LOCATIONS}:
        raise values.missing("Location", f"projects/{route.names[0]}/locations/{route.names[1]}")


async def _caller(call: Call, api: str, service: str) -> auth.Caller:
    """An operation is polled with the token of the service that made it, and the address does not
    say which; so a poll is accepted for either of the two services that make operations."""
    try:
        return await auth.google_caller(call, api)
    except Refused:
        if service != "operations":
            raise
        return await auth.google_caller(call, "certificatemanager")


async def answer(call: Call) -> Response:
    raw = call.request.raw_path
    found = _service(raw)
    if found is None:
        raise _unknown()
    service, api, segments, verb = found
    table = _table(service)
    hit = paths.find(table, call.request.method, segments, verb)
    if hit is None:
        raise _unknown()
    handler, route = hit
    _check_switch(service)
    caller = await _caller(call, api, service)  # raises Refused when the token is wrong
    _check_location(call, service, route)
    result = await handler(call, caller, route)
    return Response(json.dumps(result), 200, media_type="application/json")


def render(refused: Refused, request_id: str) -> Response:
    """Google's error object: the HTTP status, the message, and the gRPC status name."""
    error = {"code": refused.status, "message": refused.message, "status": refused.code}
    return Response(json.dumps({"error": error}), refused.status, media_type="application/json")
