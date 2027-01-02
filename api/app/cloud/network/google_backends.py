"""Backends of the load balancer: backend services, network endpoint groups (zonal), and health
checks. A backend is a network endpoint group whose endpoints are addresses on the internet (an IP
address or a host name, with a port). The proxy spreads requests over them in turn.

Health checks are refused, on create, and a backend service with one is refused too: this machine
runs no probes, so a health check would have nothing to act on. Capacity limits per backend are
refused for the same reason. A group's endpoints are kept in its document under `endpoints`."""

import ipaddress
import re
from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import google_compute as compute
from app.cloud.network import google_path as paths
from app.cloud.network import google_store as store
from app.cloud.network import google_targets as targets
from app.cloud.network import google_values as values
from app.cloud.network.google_path import Route
from app.cloud.network.google_values import not_built

PROTOCOLS = ("HTTP", "HTTPS")
SCHEMES = ("EXTERNAL", "EXTERNAL_MANAGED")
NEG_TYPES = ("INTERNET_IP_PORT", "INTERNET_FQDN_PORT")
MAX_ENDPOINTS = 512
MAX_BACKENDS = 64
FQDN = re.compile(
    r"^(?=.{1,253}$)([A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?\.)*[A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?$"
)  # noqa: E501
REFUSED_SERVICE = {
    "port": "Ports come from each endpoint here; remove the port of the service.",
    "portName": "Named ports are not run here; each endpoint has its own port.",
    "logConfig": "Backend logs are not run here.",
    "customRequestHeaders": "Custom request headers are not run here.",
    "customResponseHeaders": "Custom response headers are not run here.",
    "connectionDraining": "Connection draining is not run here.",
    "affinityCookieTtlSec": "Cookie affinity is not run here.",
    "compressionMode": "Compression is not run here.",
    "iap": "Identity-Aware Proxy needs Google's sign-in.",
}
REFUSED_NEG = {
    "network": "VPC networks are not run here.",
    "subnetwork": "VPC subnets are not run here.",
    "cloudRun": "Cloud Run endpoints are not run here.",
    "appEngine": "App Engine endpoints are not run here.",
    "cloudFunction": "Cloud Functions endpoints are not run here.",
    "pscTargetService": "Private Service Connect is not run here.",
    "pscData": "Private Service Connect is not run here.",
}
CAPACITY = (
    "maxRate", "maxRatePerInstance", "maxRatePerEndpoint", "maxConnections",
    "maxConnectionsPerInstance", "maxConnectionsPerEndpoint", "maxUtilization",
    "maxInFlightRequests", "maxInFlightRequestsPerInstance", "maxInFlightRequestsPerEndpoint",
)  # fmt: skip


def _refuse(body: dict[str, Any], table: dict[str, str]) -> None:
    for key, sentence in table.items():
        if body.get(key):
            raise not_built(sentence)


def _group(url: str, project: str) -> tuple[str, str]:
    """The zone and name of a network endpoint group of this project."""
    parts = url.rstrip("/").split("/")
    if len(parts) < 6 or parts[-2] != "networkEndpointGroups" or parts[-4] != "zones":
        raise values.invalid("A backend must be a zonal network endpoint group of this project.")
    if parts[-6] != "projects" or parts[-5] != project:
        raise values.invalid("The network endpoint group is in another project.")
    return parts[-3], parts[-1]


async def _backends(call: Call, project: str, body: dict[str, Any]) -> list[dict[str, Any]]:
    backends = body.get("backends", [])
    if not isinstance(backends, list) or len(backends) > MAX_BACKENDS:
        raise values.invalid("backends must be a list of at most 64 backends.")
    out: list[dict[str, Any]] = []
    for backend in backends:
        if not isinstance(backend, dict):
            raise values.invalid("A backend must be an object.")
        if any(backend.get(key) not in (None, "", 0) for key in CAPACITY):
            raise not_built(
                "Capacity limits per backend are not run here; requests are spread in turn."
            )
        if backend.get("capacityScaler", 1.0) not in (1, 1.0):
            raise not_built("A capacity scaler is not run here; requests are spread in turn.")
        mode = backend.get("balancingMode", "RATE")
        if mode != "RATE":
            raise not_built(
                "Only the RATE balancing mode is run here; requests are spread in turn."
            )
        zone, name = _group(str(backend.get("group", "")), project)
        # fmt: skip
        await store.must(
            call.session,
            compute.SERVICE,
            project,
            "networkEndpointGroups",
            name,
            "network endpoint group",
            location=zone,
        )
        # fmt: skip
        out.append(
            {
                "group": compute.link(project, zone, "networkEndpointGroups", name),
                "balancingMode": mode,
                "capacityScaler": 1.0,
                "description": str(backend.get("description", "")),
            }
        )
    return out


async def _service(
    call: Call, caller: Caller, project: str, where: str, body: dict[str, Any]
) -> dict[str, Any]:
    values.refused_field(body)
    _refuse(body, REFUSED_SERVICE)
    if body.get("healthChecks"):
        raise not_built("Health checks are not run here, so a backend service cannot use them.")
    protocol = body.get("protocol", "HTTP")
    if protocol not in PROTOCOLS:
        raise not_built("Only HTTP and HTTPS backend services are run here.")
    if protocol == "HTTP" and not targets.local_allowed():
        raise not_built("Plain HTTP backends are refused here; use HTTPS, or allow local targets.")
    scheme = body.get("loadBalancingScheme", "EXTERNAL")
    if scheme not in SCHEMES:
        raise not_built("Only the external load balancing schemes are run here.")
    if body.get("timeoutSec", 30) != 30:
        raise not_built(
            "A timeout per backend service is not run here; the proxy uses one timeout."
        )
    return {
        "description": str(body.get("description", "")),
        "protocol": protocol,
        "loadBalancingScheme": scheme,
        "timeoutSec": 30,
        "healthChecks": [],
        "backends": await _backends(call, project, body),
        "sessionAffinity": "NONE",
    }


async def _refused_check(
    call: Call, caller: Caller, project: str, where: str, body: dict[str, Any]
) -> dict[str, Any]:
    raise not_built("Health checks are not run here, so there is nothing for one to check.")


def _endpoint(item: Any, default_port: int) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise values.invalid("An endpoint must be an object with an ipAddress or a fqdn.")
    port = item.get("port", default_port)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise values.invalid("The port of an endpoint must be between 1 and 65535.")
    ip, fqdn = item.get("ipAddress"), item.get("fqdn")
    if bool(ip) == bool(fqdn):
        raise values.invalid("An endpoint needs exactly one of ipAddress or fqdn.")
    if ip:
        try:
            address = ipaddress.ip_address(str(ip))
        except ValueError:
            raise values.invalid(f"{ip} is not an IP address.") from None
        targets.check_public_ip(str(address))
        return {"ipAddress": str(address), "port": port}
    name = str(fqdn).lower()
    if not FQDN.match(name):
        raise values.invalid(f"{fqdn} is not a host name.")
    return {"fqdn": name, "port": port}


def _key(endpoint: dict[str, Any]) -> tuple[str, int]:
    return (str(endpoint.get("ipAddress") or endpoint.get("fqdn")), int(endpoint["port"]))


async def _neg(
    call: Call, caller: Caller, project: str, zone: str, body: dict[str, Any]
) -> dict[str, Any]:
    values.refused_field(body)
    _refuse(body, REFUSED_NEG)
    kind = body.get("networkEndpointType", "")
    if kind not in NEG_TYPES:
        # fmt: skip
        raise not_built(
            "Only internet endpoint groups are run here (INTERNET_IP_PORT or INTERNET_FQDN_PORT)."
        )
    port = body.get("defaultPort")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise values.invalid("defaultPort must be between 1 and 65535.")
    return {
        "description": str(body.get("description", "")),
        "networkEndpointType": kind,
        "defaultPort": port,
        "zone": f"{compute.BASE}projects/{project}/zones/{zone}",
        "size": 0,
        "endpoints": [],
    }


async def _endpoint_change(
    call: Call, caller: Caller, route: Route, attach: bool
) -> dict[str, Any]:
    project, zone, name = route.names
    values.check_prefix(caller.network_prefix, name)
    # fmt: skip
    row = await compute.load(
        call, project, zone, "networkEndpointGroups", name, "NetworkEndpointGroup", lock=True
    )
    body = compute.body_of(call)
    items = body.get("networkEndpoints", [])
    if not isinstance(items, list) or not items:
        raise values.invalid("networkEndpoints must be a non-empty list.")
    default = int(row.body["defaultPort"])
    endpoints = [_endpoint(item, default) for item in items]
    current = list(row.body.get("endpoints", []))
    if attach:
        keys = {_key(item) for item in current}
        for endpoint in endpoints:
            if _key(endpoint) in keys:
                raise values.exists("endpoint", str(_key(endpoint)))
            keys.add(_key(endpoint))
        current += endpoints
    else:
        for endpoint in endpoints:
            if not any(_key(item) == _key(endpoint) for item in current):
                raise values.precondition("An endpoint to detach is not in the group.")
        gone = {_key(item) for item in endpoints}
        current = [item for item in current if _key(item) not in gone]
    if len(current) > MAX_ENDPOINTS:
        raise values.precondition("The group has too many endpoints on this machine.")
    new = {**dict(row.body), "endpoints": current, "size": len(current)}
    await store.save(call.session, row, new, call.now)
    # fmt: skip
    return await compute.save_op(
        call,
        project,
        zone,
        "networkEndpointGroups",
        "NetworkEndpointGroup",
        name,
        "attach" if attach else "detach",
    )


async def attach(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await _endpoint_change(call, caller, route, attach=True)


async def detach(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await _endpoint_change(call, caller, route, attach=False)


async def list_endpoints(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, zone, name = route.names
    values.check_prefix(caller.network_prefix, name)
    # fmt: skip
    row = await compute.load(
        call, project, zone, "networkEndpointGroups", name, "NetworkEndpointGroup"
    )
    return {"items": [{"networkEndpoint": item} for item in row.body.get("endpoints", [])]}


SERVICES = compute.Kind("backendServices", "BackendService", _service)
HEALTH = compute.Kind("healthChecks", "HealthCheck", _refused_check)
NEG = compute.Kind("networkEndpointGroups", "NetworkEndpointGroup", _neg, zonal=True)

ROUTES: paths.Table = [
    *compute.family(SERVICES),
    *compute.family(HEALTH),
    *compute.family(NEG),
    ("POST", "projects/*/zones/*/networkEndpointGroups/*/attachNetworkEndpoints", attach),
    ("POST", "projects/*/zones/*/networkEndpointGroups/*/detachNetworkEndpoints", detach),
    ("POST", "projects/*/zones/*/networkEndpointGroups/*/listNetworkEndpoints", list_endpoints),
]
