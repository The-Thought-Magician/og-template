"""URL maps of the load balancer: which host and path goes to which backend service. A map has a
default service, host rules that pick a path matcher, and path matchers with path rules. A path is
exact (`/api/v1`) or a prefix with one `*` at its end (`/api/*`, or `/*` for everything). Header
and redirect rules, custom errors and tests are refused, as they need features this machine does
not run."""

from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import google_compute as compute
from app.cloud.network import google_path as paths
from app.cloud.network import google_values as values
from app.cloud.network.google_values import not_built

REFUSED_MAP = {
    "defaultRouteAction": "Weighted or rewritten routes are not run here; use a default service.",
    "defaultUrlRedirect": "Redirects are not run here.",
    "headerAction": "Header rules are not run here.",
    "defaultCustomErrorResponsePolicy": "Custom error pages are not run here.",
    "tests": "URL map tests are not run here.",
}
REFUSED_MATCHER = {
    "routeRules": "Header and rewrite route rules are not run here; use path rules.",
    "defaultRouteAction": "Weighted or rewritten routes are not run here; use a default service.",
    "defaultUrlRedirect": "Redirects are not run here.",
    "headerAction": "Header rules are not run here.",
    "defaultCustomErrorResponsePolicy": "Custom error pages are not run here.",
}
REFUSED_PATH = {
    "routeAction": "Weighted or rewritten routes are not run here; use a service.",
    "urlRedirect": "Redirects are not run here.",
    "customErrorResponsePolicy": "Custom error pages are not run here.",
}
HOST_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-.*:")
MAX_RULES = 200


def _refuse(body: dict[str, Any], table: dict[str, str]) -> None:
    for key, sentence in table.items():
        if body.get(key):
            raise not_built(sentence)


def _path(path: str) -> str:
    """A path rule's path: exact, or a prefix ending in `/*`. Other stars are refused."""
    if not path.startswith("/") or "?" in path or "#" in path:
        raise values.invalid(f"The path {path} must start with / and hold no query.")
    body = path[:-2] if path.endswith("/*") else path
    if body == "" and path == "/*":
        return path
    if "*" in body or "/." in path:
        raise values.invalid(f"The path {path} may hold a * only at its end, as /*.")
    return path


async def _service(call: Call, project: str, url: str) -> str:
    """A backend service of this project, by its URL, which must exist."""
    name = compute.ref(url, project, "backendServices")
    await compute.exists(call, project, "backendServices", name, "backend service")
    return compute.link(project, "global", "backendServices", name)


async def _rules(call: Call, project: str, matcher: dict[str, Any]) -> list[dict[str, Any]]:
    rules = matcher.get("pathRules", [])
    if not isinstance(rules, list) or len(rules) > MAX_RULES:
        raise values.invalid("pathRules must be a list of at most 200 rules.")
    out: list[dict[str, Any]] = []
    for rule in rules:
        if not isinstance(rule, dict):
            raise values.invalid("A path rule must be an object.")
        _refuse(rule, REFUSED_PATH)
        paths_list = rule.get("paths", [])
        if not isinstance(paths_list, list) or not paths_list:
            raise values.invalid("A path rule needs paths.")
        checked = [_path(str(item)) for item in paths_list]
        # fmt: skip
        out.append(
            {
                "paths": checked,
                "service": await _service(call, project, str(rule.get("service", ""))),
            }
        )
    return out


async def _map(
    call: Call, caller: Caller, project: str, where: str, body: dict[str, Any]
) -> dict[str, Any]:
    del where
    _refuse(body, REFUSED_MAP)
    default = str(body.get("defaultService", ""))
    if not default:
        raise values.invalid("A URL map needs a defaultService.")
    matchers_in = body.get("pathMatchers", [])
    if not isinstance(matchers_in, list) or len(matchers_in) > MAX_RULES:
        raise values.invalid("pathMatchers must be a list of at most 200 matchers.")
    names: set[str] = set()
    matchers: list[dict[str, Any]] = []
    for matcher in matchers_in:
        if not isinstance(matcher, dict):
            raise values.invalid("A path matcher must be an object.")
        _refuse(matcher, REFUSED_MATCHER)
        name = str(matcher.get("name", ""))
        values.check_name(name, "path matcher")
        if name in names:
            raise values.invalid(f"The path matcher {name} is named twice.")
        names.add(name)
        matchers.append({
            "name": name,
            "description": str(matcher.get("description", "")),
            # fmt: skip
            "defaultService": await _service(
                call, project, str(matcher.get("defaultService", default))
            ),
            "pathRules": await _rules(call, project, matcher),
        })  # fmt: skip
    hosts = body.get("hostRules", [])
    if not isinstance(hosts, list) or len(hosts) > MAX_RULES:
        raise values.invalid("hostRules must be a list of at most 200 rules.")
    host_rules = [_host_rule(rule, names) for rule in hosts]
    return {
        "description": str(body.get("description", "")),
        "defaultService": await _service(call, project, default),
        "hostRules": host_rules,
        "pathMatchers": matchers,
    }


def _host_rule(rule: Any, names: set[str]) -> dict[str, Any]:
    if not isinstance(rule, dict):
        raise values.invalid("A host rule must be an object.")
    hosts = rule.get("hosts", [])
    if not isinstance(hosts, list) or not hosts:
        raise values.invalid("A host rule needs hosts.")
    clean = [str(host).lower() for host in hosts]
    if any("*" in host for host in clean):
        raise not_built("Wildcard host names are not run here; list each host name.")
    if any(not host or not set(host) <= HOST_CHARS or len(host) > 253 for host in clean):
        raise values.invalid("A host must be a host name, such as example.com or *.example.com.")
    matcher = str(rule.get("pathMatcher", ""))
    if matcher not in names:
        # fmt: skip
        raise values.invalid(
            f"The host rule names the path matcher {matcher}, which is not in the map."
        )
    return {"hosts": clean, "pathMatcher": matcher, "description": str(rule.get("description", ""))}


ROUTES: paths.Table = [
    *compute.family(compute.Kind("urlMaps", "UrlMap", _map)),
]
