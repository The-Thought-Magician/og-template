"""The routing the shared proxy serves for the Google part, as a `proxy.Config`: the routes of every
active API gateway, and the listeners of the load balancer. The app calls `config(session,
settings)`
and the network package merges it with the other parts (`routing`); nothing here changes the
database.

Gateways: each is served at `/gateway/<project>.<location>.<api>/<gateway>/`, with its OpenAPI
routes.
Load balancer: a listener is `<host>:<port>` for each host that a URL map lists, on the port of a
forwarding rule. Its rules are the path rules of the host's path matcher, the longest path first,
then the matcher's default service. A host the map does not list is not served here: the proxy has
no listener for it, so it is answered by the proxy's own not-found."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.network import google_compute as compute
from app.cloud.network import google_gateway, proxy
from app.cloud.network import google_store as store
from app.cloud.network import google_targets as targets
from app.config import Settings

NO_ENDPOINT = b"No endpoint is set for this backend service."


def _scheme(protocol: str) -> str:
    return "https" if protocol == "HTTPS" else "http"


async def _targets(session: AsyncSession, project: str, service_url: str) -> proxy.Action:
    """The addresses of a backend service's endpoints, or a plain 503 when it has none."""
    name = service_url.rstrip("/").split("/")[-1]
    # fmt: skip
    row = await store.find(
        session, compute.SERVICE, project, "backendServices", name, location="global"
    )
    if row is None:
        return proxy.Fixed(503, NO_ENDPOINT)
    scheme = _scheme(str(row.body.get("protocol", "HTTP")))
    out: list[str] = []
    for backend in row.body.get("backends", []):
        parts = str(backend.get("group", "")).rstrip("/").split("/")
        # fmt: skip
        group = await store.find(
            session,
            compute.SERVICE,
            project,
            "networkEndpointGroups",
            parts[-1],
            location=parts[-3],
        )
        if group is None:
            continue
        for item in group.body.get("endpoints", []):
            host = str(item.get("ipAddress") or item.get("fqdn"))
            out.append(targets.endpoint(host, int(item["port"]), scheme))
    if not out:
        return proxy.Fixed(503, NO_ENDPOINT)
    return proxy.Forward(targets=tuple(out), append=True)


def _order(rules: list[tuple[int, str, proxy.Rule]]) -> tuple[proxy.Rule, ...]:
    """Exact paths first, then prefixes, the longer first; the default rule of a matcher is last."""
    rules.sort(key=lambda item: (item[0], -len(item[1])))
    return tuple(rule for _, _, rule in rules)


async def _host_rules(
    session: AsyncSession, project: str, url_map: Any
) -> dict[str, list[proxy.Rule]]:
    """The listener rules of each host the map lists, by host name."""
    matchers = {str(item["name"]): item for item in url_map.body.get("pathMatchers", [])}
    out: dict[str, list[proxy.Rule]] = {}
    for host_rule in url_map.body.get("hostRules", []):
        matcher = matchers.get(str(host_rule.get("pathMatcher", "")))
        if matcher is None:
            continue
        ranked: list[tuple[int, str, proxy.Rule]] = []
        for path_rule in matcher.get("pathRules", []):
            action = await _targets(session, project, str(path_rule["service"]))
            for path in path_rule.get("paths", []):
                exact = 0 if not str(path).endswith("/*") else 1
                # fmt: skip
                ranked.append(
                    (
                        exact,
                        str(path),
                        proxy.Rule(priority=len(ranked), action=action, paths=(str(path),)),
                    )
                )
        default = await _targets(session, project, str(matcher["defaultService"]))
        ranked.append((2, "", proxy.Rule(priority=len(ranked), action=default, paths=("/*",))))
        for host in host_rule.get("hosts", []):
            out.setdefault(str(host).lower(), []).extend(_order(ranked))
    return out


async def listeners(session: AsyncSession) -> dict[str, tuple[proxy.Rule, ...]]:
    """The listeners of every forwarding rule whose target is an HTTP proxy of this machine."""
    out: dict[str, tuple[proxy.Rule, ...]] = {}
    for rule in await store.everything(session, compute.SERVICE, "forwardingRules"):
        target = str(rule.body.get("target", "")).rstrip("/").split("/")
        # fmt: skip
        proxy_row = await store.find(
            session, compute.SERVICE, rule.project, target[-2], target[-1], location="global"
        )
        if proxy_row is None or target[-2] != "targetHttpProxies":
            continue
        map_name = str(proxy_row.body["urlMap"]).rstrip("/").split("/")[-1]
        # fmt: skip
        url_map = await store.find(
            session, compute.SERVICE, rule.project, "urlMaps", map_name, location="global"
        )
        if url_map is None:
            continue
        port = int(str(rule.body["portRange"]))
        for host, rules in (await _host_rules(session, rule.project, url_map)).items():
            out[f"{host}:{port}"] = tuple(rules)
    return out


async def config(session: AsyncSession, settings: Settings) -> proxy.Config:
    """The whole routing: gateways and listeners, as the proxy reads it."""
    del settings
    return proxy.Config(
        gateways=await google_gateway.gateways(session),
        listeners=await listeners(session),
    )
