"""Load balancer backend sets and backends, as Oracle's calls shape them. A backend set is a named
group of backends with one policy; a backend is an address and a port, named `<ip>:<port>`.

Built: the ROUND_ROBIN policy, and backends with weight 1. The health checker is stored as Oracle
sends it, and nothing checks the backends' health: every backend is used. Not built, and refused
with a sentence: other policies, weights, connection limits, backup, drain and offline backends,
session persistence and TLS to the backends. A backend address must pass the same check as a
push, so a private address is refused unless the settings allow local targets."""

import ipaddress
from typing import Any

from app.cloud.network import proxy
from app.cloud.network.oracle_common import not_built, refuse_fields
from app.cloud.topics.oracle_shape import invalid

POLICY = "ROUND_ROBIN"
BACKEND_OPTIONS = ("maxConnections", "backup", "drain", "offline")
SET_OPTIONS = (
    "backendMaxConnections",
    "sslConfiguration",
    "sessionPersistenceConfiguration",
    "lbCookieSessionPersistenceConfiguration",
)
NAME_LIMIT = 256
Doc = dict[str, Any]


def target_url(ip: str, port: int, local: bool) -> str:
    """The address of a backend, checked the way a push is checked. A refusal is a plain 400."""
    url = f"http://{ip}:{port}"
    try:
        proxy.check_target(url, local)
    except proxy.TargetRefused as refused:
        raise invalid(str(refused)) from None
    return url


def backend_doc(raw: Any, local: bool) -> Doc:
    """One backend as it is stored, from the details a client sends."""
    if not isinstance(raw, dict):
        raise invalid("Each backend must be an object.")
    refuse_fields(raw, BACKEND_OPTIONS, "Backend connection limits, backup, drain and offline")
    weight = raw.get("weight", 1)
    # A bool is an int in Python, so true would pass as 1 without this check.
    if isinstance(weight, bool) or not isinstance(weight, int):
        raise invalid("The weight of a backend must be a whole number.")
    if weight != 1:
        raise not_built("Backend weights other than 1")
    ip = raw.get("ipAddress")
    port = raw.get("port")
    if not isinstance(ip, str):
        raise invalid("A backend needs an ipAddress.")
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        raise invalid("The ipAddress of a backend must be an IP address.") from None
    if address.version != 4:
        # The balancer is IPv4 only, and a bare IPv6 address does not make a valid URL.
        raise not_built("IPv6 backends")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise invalid("The port of a backend must be from 1 to 65535.")
    url = target_url(str(address), port, local)
    return {
        "name": f"{address}:{port}",
        "ipAddress": str(address),
        "port": port,
        "weight": 1,
        "maxConnections": 0,
        "backup": False,
        "drain": False,
        "offline": False,
        "url": url,
    }


def backend_set_doc(name: str, raw: Any, local: bool) -> Doc:
    """One backend set as it is stored: its policy, its backends and its health checker."""
    if not isinstance(raw, dict):
        raise invalid("A backend set must be an object.")
    if not name or len(name) > NAME_LIMIT:
        raise invalid("A backend set needs a name of at most 256 characters.")
    refuse_fields(raw, SET_OPTIONS, "Backend set connection limits, TLS and session persistence")
    policy = raw.get("policy", POLICY)
    if policy != POLICY:
        raise not_built(f"The {policy} policy")
    backends = raw.get("backends", [])
    if not isinstance(backends, list):
        raise invalid("The backends of a set must be a list.")
    found: dict[str, Doc] = {}
    for item in backends:
        stored = backend_doc(item, local)
        found[stored["name"]] = stored
    health = raw.get("healthChecker")
    if health is not None and not isinstance(health, dict):
        raise invalid("The healthChecker must be an object.")
    return {
        "name": name,
        "policy": POLICY,
        "backends": list(found.values()),
        "healthChecker": health or {},
    }
