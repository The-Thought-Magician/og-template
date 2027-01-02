"""Azure Application Gateways (`Microsoft.Network/applicationGateways`, api-version 2026-07-01).

A gateway is our proxy's listener: a host name on the proxy port, with basic routing rules to a
pool of backend addresses. The proxy binds 127.0.0.1 only, so a frontend address must be that one,
and a frontend port must be the proxy port. Subnets, public addresses, HTTPS listeners, health
probes, path rules, redirects, rewrites and web firewalls are refused, because this server runs
none of them.
"""

import re
from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.network import azure_arm as arm
from app.cloud.network import azure_routes
from app.cloud.network.settings_amazon import network_settings
from app.cloud.network.settings_azure import azure_network_settings
from app.cloud.network.tables_azure import AzureGateway

VERSION = "2026-07-01"
GATEWAY_TOP = frozenset({"location", "tags", "properties"})
KIND = "Microsoft.Network/applicationGateways"
SKU_NAME = "Standard_v2"
COLLECTIONS = frozenset(
    {
        "frontendIPConfigurations",
        "frontendPorts",
        "backendAddressPools",
        "backendHttpSettingsCollection",
        "httpListeners",
        "requestRoutingRules",
    }
)
READ_ONLY = frozenset(
    {
        "operationalState",
        "provisioningState",
        "resourceGuid",
        "privateEndpointConnections",
        "defaultPredefinedSslPolicy",
        "etag",
    }
)
NOT_RUN = frozenset(
    {
        "gatewayIPConfigurations",
        "authenticationCertificates",
        "trustedRootCertificates",
        "trustedClientCertificates",
        "sslCertificates",
        "sslProfiles",
        "sslPolicy",
        "probes",
        "backendSettingsCollection",
        "listeners",
        "routingRules",
        "urlPathMaps",
        "redirectConfigurations",
        "rewriteRuleSets",
        "webApplicationFirewallConfiguration",
        "firewallPolicy",
        "autoscaleConfiguration",
        "privateLinkConfigurations",
        "loadDistributionPolicies",
        "customErrorConfigurations",
        "globalConfiguration",
        "zones",
        "identity",
    }
)
NOT_BUILT = "This call is not built on this server, so it is refused."
ONE_UNIT = "One unit of the gateway runs on this server, so capacity must be 1."
FULL = "This server already holds the most application gateways it may hold."
LISTENER_TAKEN = "Another gateway already answers this host name on the proxy port."
PORT_ONLY = "This server listens on one port, so a frontend port must be the proxy port."
ADDRESS_ONLY = "Frontend addresses are 127.0.0.1 here, the only address the proxy binds."
NAMED = re.compile(r"[^\s/]{1,80}")
OPS = frozenset({"start", "stop"})


async def run(call: Call, caller: auth.Caller, route: arm.Route, query: dict[str, str]) -> Response:
    """Answers one call on an application gateway."""
    arm.enabled("network_balancers_enabled")
    arm.check_version(query, frozenset({VERSION}))
    arm.check_scope(route)
    if route.subscription is None:
        raise arm.unknown_call()
    rest = route.rest[1:]
    method = call.request.method
    if not rest:
        if method != "GET":
            raise arm.unknown_call()
        return await _list(call, caller, route, query)
    if len(rest) == 1:
        return await _gateway(call, caller, route, rest[0], method)
    if len(rest) == 2 and method == "POST" and rest[1].lower() in OPS:
        return await _state(call, caller, route, rest[0], rest[1].lower())
    raise Refused("NotSupported", NOT_BUILT, 400)


def _key(name: str) -> str:
    return name.lower()


async def _row(session: AsyncSession, route: arm.Route, name: str) -> AzureGateway:
    row = await session.get(AzureGateway, _key(name))
    if row is None or not arm.in_scope(row.subscription, row.resource_group, route):
        raise arm.not_found("application gateway")
    return row


def _body(row: AzureGateway) -> dict[str, Any]:
    rid = arm.resource_id(row.subscription, row.resource_group, KIND, row.name)
    state = "Running" if row.running else "Stopped"
    properties = dict(row.properties or {}) | {
        "sku": dict(row.sku or {}),
        "operationalState": state,
        "provisioningState": "Succeeded",
    }
    return arm.envelope(KIND, rid, row.name, row.location, row.etag, properties, row.tags)


async def _list(
    call: Call, caller: auth.Caller, route: arm.Route, query: dict[str, str]
) -> Response:
    sub, group = arm.list_scope(route)
    assert sub is not None, "run() checks the subscription before a list"
    stmt = select(AzureGateway).order_by(AzureGateway.key)
    stmt = stmt.where(func.lower(AzureGateway.subscription) == sub)
    if group is not None:
        stmt = stmt.where(func.lower(AzureGateway.resource_group) == group)
    rows = (await call.session.scalars(stmt)).all()
    items = [_body(row) for row in rows if caller.may_use_network(row.name)]
    return arm.reply(call, arm.page(call, items, query))


async def _gateway(
    call: Call, caller: auth.Caller, route: arm.Route, name: str, method: str
) -> Response:
    arm.check_name(name, arm.NAME, "application gateway")
    arm.may_use(caller, name)
    if method == "PUT":
        return await _put(call, route, name)
    if method == "PATCH":
        return await _patch(call, route, name)
    if method not in ("GET", "DELETE"):
        raise arm.unknown_call()
    row = await _row(call.session, route, name)
    if method == "GET":
        return arm.reply(call, _body(row))
    arm.condition(call.request.headers, row.etag)
    await call.session.delete(row)
    return arm.empty(call, 200)


async def _state(call: Call, caller: auth.Caller, route: arm.Route, name: str, op: str) -> Response:
    arm.may_use(caller, name)
    row = await _row(call.session, route, name)
    row.running = op == "start"
    row.etag = arm.new_etag()
    await call.session.flush()
    # The change is made at once, so the answer is the finished state and needs no polling.
    return arm.reply(call, _body(row), 200, row.etag)


async def _put(call: Call, route: arm.Route, name: str) -> Response:
    if route.group is None:
        raise arm.unknown_call()
    session = call.session
    body = arm.body_of(call, GATEWAY_TOP)
    location = arm.check_location(body)
    raw = arm.properties_of(body)
    sku = _sku(raw.get("sku"))
    props = _check({k: v for k, v in raw.items() if k != "sku"}, call.settings.cloud_push_local)
    key = _key(name)
    row = await session.get(AzureGateway, key)
    if row is not None and not arm.in_scope(row.subscription, row.resource_group, route):
        raise Refused("Conflict", "A gateway with this name already exists on this server.", 409)
    arm.condition(call.request.headers, row.etag if row is not None else None)
    await _check_hosts(session, key, props)
    if row is None:
        await _check_room(session)
        row = AzureGateway(
            key=key,
            name=name,
            subscription=route.subscription or "",
            resource_group=route.group,
            location=location,
            sku=sku,
            properties=props,
            running=True,
            etag=arm.new_etag(),
            tags=arm.tags_of(body),
        )
        session.add(row)
        status = 201
    else:
        row.sku, row.properties, row.location = sku, props, location
        row.tags = arm.tags_of(body)
        row.etag = arm.new_etag()
        status = 200
    await session.flush()
    return arm.reply(call, _body(row), status, row.etag)


async def _patch(call: Call, route: arm.Route, name: str) -> Response:
    """PATCH changes the tags only, as Azure's PATCH of a gateway does."""
    row = await _row(call.session, route, name)
    arm.condition(call.request.headers, row.etag)
    body = arm.body_of(call)
    if set(body) - {"tags"}:
        raise Refused("NotSupported", "PATCH changes the tags only, so send tags.", 400)
    row.tags = arm.tags_of(body)
    row.etag = arm.new_etag()
    await call.session.flush()
    return arm.reply(call, _body(row), 200, row.etag)


def _sku(value: object) -> dict[str, Any]:
    """The SKU the gateway runs on. When none is sent, the one this server runs is used."""
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise Refused("InvalidRequestContent", "sku is a JSON object with a name.", 400)
    if value.get("name", SKU_NAME) != SKU_NAME or value.get("tier", SKU_NAME) != SKU_NAME:
        raise Refused("NotSupported", f"Only the {SKU_NAME} SKU is run on this server.", 400)
    if value.get("capacity", 1) != 1:
        raise Refused("NotSupported", ONE_UNIT, 400)
    return {"name": SKU_NAME, "tier": SKU_NAME, "capacity": 1}


def _check(props: Mapping[str, Any], local: bool) -> dict[str, Any]:
    """The properties this server keeps, checked. Read-only values are dropped; others refused."""
    arm.refuse_if_sent(props, sorted(NOT_RUN & set(props)), "This feature")
    for key in props:
        if key in COLLECTIONS or key in READ_ONLY or arm.absent_or_empty(props, key):
            continue
        raise Refused("NotSupported", f"{key} is not run on this server.", 400)
    # A collection that is not sent is an empty list; one that is not a list is refused in _named.
    kept = {key: props.get(key) or [] for key in COLLECTIONS}
    _check_frontends(kept["frontendIPConfigurations"], kept["frontendPorts"])
    _check_pools(kept["backendAddressPools"], kept["backendHttpSettingsCollection"], local)
    _check_listeners(kept)
    _check_rules(kept)
    return kept


def _items(value: object) -> list[dict[str, Any]]:
    """A list of objects. Anything else is refused, rather than skipped as if it were not sent."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise Refused("InvalidRequestContent", "A gateway collection is a list of objects.", 400)
    return list(value)


def _named(items: object) -> dict[str, dict[str, Any]]:
    """The items by name. A name is sent once, and each item has its properties."""
    out: dict[str, dict[str, Any]] = {}
    for item in _items(items):
        name = item.get("name")
        if not isinstance(name, str) or not NAMED.fullmatch(name) or name.lower() in out:
            raise Refused("InvalidRequestContent", "Each item has one name.", 400)
        out[name.lower()] = item
    return out


def _props(item: Mapping[str, Any]) -> dict[str, Any]:
    """The properties of an item. They are an object when sent; anything else is refused."""
    props = item.get("properties")
    if props is None:
        return {}
    if not isinstance(props, dict):
        raise Refused("InvalidRequestContent", "properties is a JSON object.", 400)
    return props


def _check_frontends(ips: list[dict[str, Any]], ports: list[dict[str, Any]]) -> None:
    _named(ips)
    _named(ports)
    for item in ips:
        props = _props(item)
        if props.get("publicIPAddress") or props.get("subnet"):
            raise Refused("NotSupported", "Public addresses and subnets are not run here.", 400)
        if props.get("privateIPAddress", "127.0.0.1") != "127.0.0.1":
            raise Refused("NotSupported", ADDRESS_ONLY, 400)
    proxy_port = network_settings().network_proxy_port
    for item in ports:
        if _props(item).get("port") != proxy_port:
            raise Refused("NotSupported", PORT_ONLY, 400)


def _check_pools(pools: list[dict[str, Any]], settings: list[dict[str, Any]], local: bool) -> None:
    _named(pools)
    for http in _named(settings).values():
        props = _props(http)
        _check_http(props)
        port = props.get("port")
        for pool in pools:
            for address in _items(_props(pool).get("backendAddresses")):
                text = address.get("fqdn") or address.get("ipAddress")
                if not isinstance(text, str) or not text:
                    message = "A backend needs a name or an address."
                    raise Refused("InvalidRequestContent", message, 400)
                azure_routes.check_backend(f"http://{text}:{port}", local)


def _check_http(props: Mapping[str, Any]) -> None:
    """The HTTP settings of a backend: http only, on a port, with no probe and no host change."""
    port = props.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise Refused("InvalidRequestContent", "A backend port is from 1 to 65535.", 400)
    if props.get("protocol", "Http") != "Http":
        raise Refused("NotSupported", "Backends are reached by http only here.", 400)
    if props.get("cookieBasedAffinity", "Disabled") != "Disabled":
        raise Refused("NotSupported", "Cookie affinity is not run on this server.", 400)
    backend_only = ["probe", "hostName", "path", "connectionDraining"]
    arm.refuse_if_sent(props, backend_only, "Backend setting")
    if props.get("pickHostNameFromBackendAddress"):
        raise Refused("NotSupported", "Backend host names are not run on this server.", 400)


def _check_listeners(kept: dict[str, Any]) -> None:
    """Each listener answers one host name, over http, on the proxy port."""
    names = set(_named(kept["frontendIPConfigurations"]))
    ports = set(_named(kept["frontendPorts"]))
    for item in _named(kept["httpListeners"]).values():
        props = _props(item)
        host = props.get("hostName")
        if not isinstance(host, str) or not host:
            raise Refused("InvalidRequestContent", "A listener needs a host name here.", 400)
        if props.get("protocol") != "Http":
            raise Refused("NotSupported", "Listeners speak http only on this server.", 400)
        listener_only = ["sslCertificate", "sslProfile", "firewallPolicy", "hostNames"]
        arm.refuse_if_sent(props, listener_only, "Listener")
        if _ref(props.get("frontendIPConfiguration")) not in names:
            raise Refused("InvalidRequestContent", "A listener names a frontend address.", 400)
        if _ref(props.get("frontendPort")) not in ports:
            raise Refused("InvalidRequestContent", "A listener names a frontend port.", 400)


def _check_rules(kept: dict[str, Any]) -> None:
    """Only basic rules: each names one listener, one pool and one HTTP setting, that exist."""
    listeners = set(_named(kept["httpListeners"]))
    pools = set(_named(kept["backendAddressPools"]))
    settings = set(_named(kept["backendHttpSettingsCollection"]))
    used: set[str] = set()
    for item in _named(kept["requestRoutingRules"]).values():
        props = _props(item)
        if props.get("ruleType", "Basic") != "Basic":
            raise Refused("NotSupported", "Only basic routing rules run on this server.", 400)
        arm.refuse_if_sent(props, ["priority", "urlPathMap", "redirectConfiguration"], "Rule")
        refs = [("httpListener", listeners), ("backendAddressPool", pools)]
        refs.append(("backendHttpSettings", settings))
        for key, known in refs:
            name = _ref(props.get(key))
            if name not in known:
                raise Refused("InvalidRequestContent", f"A rule names an unknown {key}.", 400)
        listener = _ref(props.get("httpListener"))
        if listener in used:
            raise Refused("InvalidRequestContent", "Two rules cannot share one listener.", 400)
        used.add(listener)


def _ref(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        value = value.get("id", "")
    return str(value).rstrip("/").rsplit("/", 1)[-1].lower()


async def _check_hosts(session: AsyncSession, key: str, props: Mapping[str, Any]) -> None:
    """A host name is answered by one gateway only, so two gateways cannot take one listener."""
    wanted = {
        str(_props(item).get("hostName", "")).lower() for item in _items(props.get("httpListeners"))
    }
    if not wanted:
        return
    others = (await session.scalars(select(AzureGateway).where(AzureGateway.key != key))).all()
    for other in others:
        taken = {
            str(_props(item).get("hostName", "")).lower()
            for item in _items((other.properties or {}).get("httpListeners"))
        }
        if wanted & taken:
            raise Refused("Conflict", LISTENER_TAKEN, 409)


async def _check_room(session: AsyncSession) -> None:
    limit = azure_network_settings().network_azure_gateway_limit
    count = await session.scalar(select(func.count()).select_from(AzureGateway))
    if (count or 0) >= limit:
        raise Refused("QuotaExceeded", FULL, 409)
