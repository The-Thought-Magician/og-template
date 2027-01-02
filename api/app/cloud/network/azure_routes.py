"""What the Azure part gives the proxy: the gateway routes of API Management operations, and the
listener rules of running Application Gateways.

The proxy's `apply` replaces all of its routing at once, so this module never calls it.
network/__init__.py merges these pieces with the other clouds' and calls `apply` once, after
each network call that changed something.

An API's gateway key is `<service>/<api>`, and its operations are routes under it, so a call goes
to `/gateway/<service>/<api>/<operation path>`. An Application Gateway listener is keyed by its
host name and the proxy port, because the proxy listens on one port only.
"""

from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.network import proxy
from app.cloud.network.settings_amazon import network_settings
from app.cloud.network.tables_azure import AzureApi, AzureGateway, AzureOperation


def check_backend(url: str, local: bool) -> None:
    """A backend address, checked as push.py checks a push address. Refused when it is not one."""
    try:
        proxy.check_target(url, local)
    except proxy.TargetRefused as refused:
        raise Refused("InvalidRequestContent", str(refused), 400) from None


def listener_key(host: str) -> str:
    """The key of a listener: its lower-case host name and the proxy port."""
    return f"{host.lower()}:{network_settings().network_proxy_port}"


async def gateways(session: AsyncSession) -> dict[str, tuple[proxy.Route, ...]]:
    """The gateway routes of every API Management API, one tuple of routes per API."""
    rows = (await session.scalars(select(AzureApi))).all()
    apis = {(row.service, row.key): row for row in rows}
    ops = (await session.scalars(select(AzureOperation))).all()
    found: dict[str, list[proxy.Route]] = {}
    for op in ops:
        # The foreign key makes every operation's API exist.
        api = apis[(op.service, op.api)]
        target = str((api.properties or {}).get("serviceUrl", ""))
        action = proxy.Forward(targets=(target,), append=True)
        route = proxy.Route(method=op.method, template=op.url_template, action=action)
        found.setdefault(f"{op.service}/{op.api}", []).append(route)
    return {key: tuple(routes) for key, routes in found.items()}


async def listeners(session: AsyncSession) -> dict[str, tuple[proxy.Rule, ...]]:
    """The listener rules of every running Application Gateway, by host name and proxy port."""
    rows = (await session.scalars(select(AzureGateway).where(AzureGateway.running))).all()
    found: dict[str, list[proxy.Rule]] = {}
    for gateway in rows:
        for host, rule in _gateway_rules(gateway.properties or {}):
            found.setdefault(listener_key(host), []).append(rule)
    ordered = {key: sorted(rules, key=lambda rule: rule.priority) for key, rules in found.items()}
    return {key: tuple(rules) for key, rules in ordered.items()}


def _gateway_rules(props: Mapping[str, object]) -> list[tuple[str, proxy.Rule]]:
    """Each basic routing rule as a proxy rule: its listener's host name, and the pool's addresses
    with the port of its HTTP settings. A rule whose parts are missing is skipped."""
    listeners = _by_name(props.get("httpListeners"))
    pools = _by_name(props.get("backendAddressPools"))
    settings = _by_name(props.get("backendHttpSettingsCollection"))
    found: list[tuple[str, proxy.Rule]] = []
    for number, rule in enumerate(_items(props.get("requestRoutingRules")), start=1):
        body = _body(rule)
        listener = listeners.get(_ref(body.get("httpListener")))
        pool = pools.get(_ref(body.get("backendAddressPool")))
        http = settings.get(_ref(body.get("backendHttpSettings")))
        if listener is None or pool is None or http is None:
            continue
        host = str(_body(listener).get("hostName", ""))
        targets = _targets(pool, _body(http))
        if host and targets:
            action = proxy.Forward(targets=targets, append=True)
            found.append((host, proxy.Rule(priority=number, action=action)))
    return found


def _targets(pool: dict[str, object], http: dict[str, object]) -> tuple[str, ...]:
    """The addresses of a pool as http addresses on the port of its settings."""
    port = http.get("port", 80)
    out = []
    for address in _items(_body(pool).get("backendAddresses")):
        text = str(address.get("fqdn") or address.get("ipAddress") or "")
        if text:
            out.append(f"http://{text}:{port}")
    return tuple(out)


def _items(value: object) -> list[dict[str, object]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _body(item: dict[str, object]) -> dict[str, object]:
    """The properties of a named item of a gateway, where the name is the item's own."""
    props = item.get("properties")
    return props if isinstance(props, dict) else item


def _by_name(value: object) -> dict[str, dict[str, object]]:
    return {str(item.get("name", "")).lower(): item for item in _items(value)}


def _ref(value: object) -> str:
    """The name at the end of a reference such as /applicationGateways/x/httpListeners/web."""
    if value is None:
        return ""
    if isinstance(value, dict):
        value = value.get("id", "")
    return str(value).rstrip("/").rsplit("/", 1)[-1].lower()
