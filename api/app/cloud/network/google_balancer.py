"""The front end of the global external load balancer: forwarding rules and HTTP target proxies.
The rules that route a request to a backend are in google_compute_maps.py, and the backends are in
google_backends.py.

The shared proxy serves plain HTTP only, so an HTTPS target proxy and its certificate calls are
refused with the reason. A forwarding rule listens on 127.0.0.1 on one port, not a range, and its
address is stored as 127.0.0.1."""

from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import google_compute as compute
from app.cloud.network import google_path as paths
from app.cloud.network import google_store as store
from app.cloud.network import google_values as values
from app.cloud.network.google_path import Route
from app.cloud.network.google_values import not_built

SCHEMES = ("EXTERNAL", "EXTERNAL_MANAGED")
REFUSED_RULE = {
    "network": "VPC networks are not run here.",
    "subnetwork": "VPC subnets are not run here.",
    "allowGlobalAccess": "Global access is for internal rules; not run here.",
    "allowPscGlobalAccess": "Private Service Connect is not run here.",
    "networkTier": "Network tiers are Google's network; not run here.",
    "backendService": "Internal rules that name a backend service are not run here.",
    "metadataFilters": "Metadata filters are for internal rules; not run here.",
    "serviceDirectoryRegistrations": "Service Directory is not run here.",
    "sourceIpRanges": "Source IP ranges need Google's network; not run here.",
    "ipCollection": "IP collections need Google's network; not run here.",
    "subsetting": "Subsetting is not run here.",
}
HTTPS_SENTENCE = "The proxy serves plain HTTP only, so HTTPS target proxies are not run yet."


def _refuse(body: dict[str, Any], table: dict[str, str]) -> None:
    for key, sentence in table.items():
        if body.get(key):
            raise not_built(sentence)


def _target(url: str) -> tuple[str, str]:
    """The (collection, name) of a target proxy; only HTTP proxies are accepted."""
    parts = url.rstrip("/").split("/")
    if len(parts) < 5 or parts[-2] != "targetHttpProxies":
        raise values.invalid("The target must be a target HTTP proxy of this project.")
    return parts[-2], parts[-1]


def _labels(body: dict[str, Any]) -> dict[str, str]:
    labels = body.get("labels", {})
    if not isinstance(labels, dict) or len(labels) > 64:
        raise values.invalid("labels must be an object of at most 64 entries.")
    return {str(key): str(value) for key, value in labels.items()}


def _keep_alive(body: dict[str, Any]) -> int:
    value = body.get("httpKeepAliveTimeoutSec", 610)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise values.invalid("httpKeepAliveTimeoutSec must be a whole number of seconds.")
    return value


async def _forwarding(
    call: Call, caller: Caller, project: str, where: str, body: dict[str, Any]
) -> dict[str, Any]:
    _refuse(body, REFUSED_RULE)
    if body.get("IPProtocol", "TCP") != "TCP":
        raise not_built("Only TCP forwarding rules are run here.")
    scheme = body.get("loadBalancingScheme", "EXTERNAL")
    if scheme not in SCHEMES:
        raise not_built("Only the external load balancing schemes are run here.")
    address = body.get("IPAddress", compute.LOOPBACK)
    if address not in ("", compute.LOOPBACK):
        raise not_built(f"Forwarding rules listen on {compute.LOOPBACK} here, not on {address}.")
    port_range = str(body.get("portRange", ""))
    if not port_range:
        raise values.invalid("A forwarding rule needs a portRange.")
    if not port_range.isdigit() or not 1 <= int(port_range) <= 65535:
        raise not_built("A forwarding rule listens on one port here, not a range; give one port.")
    collection, name = _target(str(body.get("target", "")))
    await compute.exists(call, project, collection, name, "target proxy")
    return {
        "description": str(body.get("description", "")),
        "labels": _labels(body),
        "IPAddress": compute.LOOPBACK,
        "IPProtocol": "TCP",
        "loadBalancingScheme": scheme,
        "portRange": port_range,
        "target": compute.link(project, "global", collection, name),
    }


async def _http(
    call: Call, caller: Caller, project: str, where: str, body: dict[str, Any]
) -> dict[str, Any]:
    if body.get("proxyBind"):
        raise not_built("proxyBind is not run here.")
    url_map = str(body.get("urlMap", ""))
    if not url_map:
        raise values.invalid("A target HTTP proxy needs a urlMap.")
    name = compute.ref(url_map, project, "urlMaps")
    await compute.exists(call, project, "urlMaps", name, "URL map")
    return {
        "description": str(body.get("description", "")),
        "urlMap": compute.link(project, "global", "urlMaps", name),
        "httpKeepAliveTimeoutSec": _keep_alive(body),
    }


async def _set_url_map(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    """setUrlMap: changes the map of one HTTP proxy. The body names the map."""
    project, name = route.names[0], route.names[1]
    values.check_prefix(caller.network_prefix, name)
    body = compute.body_of(call)
    map_name = compute.ref(str(body.get("urlMap", "")), project, "urlMaps")
    await compute.exists(call, project, "urlMaps", map_name, "URL map")
    # fmt: skip
    row = await compute.load(
        call, project, "global", "targetHttpProxies", name, "TargetHttpProxy", lock=True
    )
    new = {**dict(row.body), "urlMap": compute.link(project, "global", "urlMaps", map_name)}
    await store.save(call.session, row, new, call.now)
    # fmt: skip
    return await compute.save_op(
        call, project, "global", "targetHttpProxies", "TargetHttpProxy", name, "setUrlMap"
    )


def _https_refusals() -> paths.Table:
    """Every HTTPS target proxy call, each refused with the reason, so none is a missing address."""

    async def refuse(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
        del call, caller, route
        raise not_built(HTTPS_SENTENCE)

    base = "projects/*/global/targetHttpsProxies"
    table: paths.Table = [("GET", base, refuse), ("POST", base, refuse)]
    for method in ("GET", "PATCH", "PUT", "DELETE"):
        table.append((method, f"{base}/*", refuse))
    for action in (
        "setUrlMap",
        "setCertificateMap",
        "setSslCertificates",
        "setSslPolicy",
        "setQuicOverride",
    ):  # noqa: E501
        table.append(("POST", f"{base}/*/{action}", refuse))
        table.append(("POST", f"projects/*/targetHttpsProxies/*/{action}", refuse))
    return table


FORWARDING = compute.Kind("forwardingRules", "ForwardingRule", _forwarding)
HTTP_PROXY = compute.Kind("targetHttpProxies", "TargetHttpProxy", _http)

ROUTES: paths.Table = [
    *compute.family(FORWARDING),
    *compute.family(HTTP_PROXY),
    ("POST", "projects/*/targetHttpProxies/*/setUrlMap", _set_url_map),
    *_https_refusals(),
]
