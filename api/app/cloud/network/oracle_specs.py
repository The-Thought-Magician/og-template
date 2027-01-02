"""The deployment specification of an API Gateway: its routes, checked when a deployment is written
and turned into the proxy's routes when the proxy is given its routing.

Built here: HTTP_BACKEND, which forwards to an address push.py would send to, and
STOCK_RESPONSE_BACKEND, which the proxy answers itself. Not built, and refused with a sentence:
Oracle Functions backends, authentication, rate limits, CORS, validations, transformations, caches
and logs. A route keeps the order of its literal text: the route with more literal characters is
tried first, so `/pets/special` wins over `/pets/{id}`."""

import re
from typing import Any

from app.cloud.network import proxy
from app.cloud.network.oracle_common import not_built, refuse_fields
from app.cloud.topics.oracle_shape import invalid

METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "ANY"})
PATH = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/{}-]{0,1023}$")
PREFIX = re.compile(r"^(/[A-Za-z0-9._~-]{1,200})*/?$")
TIMEOUTS = ("connectTimeoutInSeconds", "readTimeoutInSeconds", "sendTimeoutInSeconds")
MAX_ROUTES = 1000
MAX_BODY = 1024 * 1024
TEMPLATE_VAR = re.compile(r"\{[^}]*\}")
GATEWAY_POLICIES = "Gateway policies (authentication, rate limits, CORS, logs and caches)"
ROUTE_POLICIES = "Route policies (authorization, validations, transformations and caches)"
FUNCTIONS = "Oracle Functions backends"


def normalize(spec: object, local: bool) -> dict[str, Any]:
    """The specification as it is stored: only the fields this server acts on."""
    if not isinstance(spec, dict):
        raise invalid("The specification must be an object.")
    refuse_fields(spec, ("requestPolicies", "loggingPolicies"), GATEWAY_POLICIES)
    routes = spec.get("routes")
    if not isinstance(routes, list) or not routes or len(routes) > MAX_ROUTES:
        raise invalid(f"A deployment needs routes, at most {MAX_ROUTES}.")
    return {"routes": [_route(raw, local) for raw in routes]}


def _route(raw: object, local: bool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise invalid("Each route must be an object.")
    refuse_fields(raw, ("requestPolicies", "responsePolicies", "loggingPolicies"), ROUTE_POLICIES)
    path = raw.get("path")
    if not isinstance(path, str) or not PATH.fullmatch(path) or ".." in path:
        raise invalid("A route path must start with / and hold only path characters.")
    methods = raw.get("methods")
    if not isinstance(methods, list) or not methods:
        raise invalid("A route needs at least one method.")
    if not all(isinstance(verb, str) and verb.upper() in METHODS for verb in methods):
        raise invalid("A route method must be GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS or ANY.")
    backend = raw.get("backend")
    if not isinstance(backend, dict):
        raise invalid("A route needs a backend.")
    return {
        "path": path,
        "methods": [verb.upper() for verb in methods],
        "backend": _backend(backend, local),
    }


def _backend(raw: dict[str, Any], local: bool) -> dict[str, Any]:
    kind = raw.get("type")
    if kind == "HTTP_BACKEND":
        refuse_fields(raw, TIMEOUTS + ("isSslVerifyDisabled",), "Backend timeouts and TLS options")
        url = raw.get("url")
        if not isinstance(url, str):
            raise invalid("An HTTP backend needs a url.")
        try:
            proxy.check_target(url, local)
        except proxy.TargetRefused as refused:
            raise invalid(str(refused)) from None
        return {"type": kind, "url": url}
    if kind == "STOCK_RESPONSE_BACKEND":
        return _stock(raw)
    if kind == "ORACLE_FUNCTIONS_BACKEND":
        raise not_built(FUNCTIONS)
    raise invalid("The backend type must be HTTP_BACKEND or STOCK_RESPONSE_BACKEND.")


def _stock(raw: dict[str, Any]) -> dict[str, Any]:
    status = raw.get("status")
    if not isinstance(status, int) or isinstance(status, bool) or not 100 <= status <= 599:
        raise invalid("A stock response needs a status from 100 to 599.")
    body = raw.get("body", "")
    if not isinstance(body, str) or len(body.encode()) > MAX_BODY:
        raise invalid("A stock response body must be text of at most 1 MiB.")
    content_type = "text/plain; charset=utf-8"
    for header in raw.get("headers") or []:
        name = str(header.get("name", "")).lower() if isinstance(header, dict) else ""
        if name != "content-type":
            raise not_built("Response headers other than Content-Type")
        content_type = str(header.get("value", content_type))
    return {
        "type": "STOCK_RESPONSE_BACKEND",
        "status": status,
        "body": body,
        "contentType": content_type,
    }


def check_prefix(value: object) -> str:
    """The path prefix of a deployment: empty or a path that starts with /, with no dots."""
    if not isinstance(value, str) or not PREFIX.fullmatch(value) or ".." in value:
        raise invalid("The pathPrefix must be / or start with / and hold path characters.")
    return value.rstrip("/")


def routes_of(spec: dict[str, Any], prefix: str) -> tuple[proxy.Route, ...]:
    """The proxy's routes of one deployment, most literal first."""
    found: list[proxy.Route] = []
    for route in spec["routes"]:
        template = prefix + route["path"]
        action = _action(route["backend"])
        for verb in route["methods"]:
            found.append(proxy.Route(method=verb, template=template, action=action))
    found.sort(key=lambda item: (-len(TEMPLATE_VAR.sub("", item.template)), item.template))
    return tuple(found)


def _action(backend: dict[str, Any]) -> proxy.Action:
    if backend["type"] == "HTTP_BACKEND":
        return proxy.Forward(targets=(backend["url"],))
    return proxy.Fixed(
        status=backend["status"],
        body=backend["body"].encode(),
        content_type=backend["contentType"],
    )
