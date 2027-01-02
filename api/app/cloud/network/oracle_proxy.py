"""Builds the Oracle part of the proxy routing from the Oracle rows; `routing` in `__init__` merges
it.

The routing is read from the committed rows by `__init__`, never inside a call, so a rolled-back
change is never served.
A gateway is keyed `<gateway id>/<deployment id>`, and its address is
`http://127.0.0.1:<proxy port>/gateway/<gateway id>/<deployment id><path prefix>`. A listener is
keyed `<host>:<port>`, where the host is a hostname of the listener, or the balancer's own name
when the listener names none. The backends of a listener are its default backend set, in turn."""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.network import oracle_specs, proxy
from app.cloud.network.settings_amazon import network_settings
from app.cloud.network.tables_oracle import NetworkOracleBalancer, NetworkOracleDeployment

NO_BACKEND = json.dumps(
    {"code": "ServiceUnavailable", "message": "No backend answers this listener."}
).encode()


def endpoint(gateway_id: str, deployment_id: str, prefix: str) -> str:
    """The address a client calls: the proxy's own port, on 127.0.0.1 only."""
    port = network_settings().network_proxy_port
    return f"http://127.0.0.1:{port}/gateway/{gateway_id}/{deployment_id}{prefix}"


def backends_of(doc: dict[str, Any], set_name: str) -> list[dict[str, Any]]:
    backend_set = doc.get("backendSets", {}).get(set_name, {})
    return list(backend_set.get("backends", []))


def listeners_of(doc: dict[str, Any]) -> dict[str, tuple[proxy.Rule, ...]]:
    """The proxy's listeners of one balancer: one rule each, forwarding to its backends."""
    names = {name: str(item["hostname"]) for name, item in doc.get("hostnames", {}).items()}
    found: dict[str, tuple[proxy.Rule, ...]] = {}
    for listener in doc.get("listeners", {}).values():
        targets = tuple(
            f"http://{item['ipAddress']}:{item['port']}"
            for item in backends_of(doc, listener["defaultBackendSetName"])
        )
        if targets:
            action: proxy.Action = proxy.Forward(targets=targets)
        else:
            action = proxy.Fixed(503, NO_BACKEND, "application/json")
        rule = proxy.Rule(priority=1, action=action)
        hosts = [names[each] for each in listener.get("hostnameNames", []) if each in names]
        for host in hosts or [str(doc["dnsName"])]:
            found[f"{host}:{listener['port']}"] = (rule,)
    return found


async def config(session: AsyncSession) -> proxy.Config:
    """The whole routing, from every deployment and every balancer of the rows."""
    gateways: dict[str, tuple[proxy.Route, ...]] = {}
    deployments = await session.execute(select(NetworkOracleDeployment))
    for row in deployments.scalars():
        prefix = oracle_specs.check_prefix(row.doc["pathPrefix"])
        key = f"{row.gateway_id}/{row.id}"
        gateways[key] = oracle_specs.routes_of(row.doc["specification"], prefix)
    listeners: dict[str, tuple[proxy.Rule, ...]] = {}
    balancers = await session.execute(select(NetworkOracleBalancer))
    for row in balancers.scalars():
        listeners.update(listeners_of(row.doc))
    return proxy.Config(gateways=gateways, listeners=listeners)
