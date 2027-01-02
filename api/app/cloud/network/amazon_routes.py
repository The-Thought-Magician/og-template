"""Builds the Amazon part of the proxy routing from the tables; `__init__` merges and applies it.

It runs after each call of the gateway and load balancer services, inside the call's transaction,
so it sees the call's own changes. The routing is built from what is deployed: a REST API's stage
serves its deployment's resources, an HTTP API's stage serves its deployment's routes, and a
listener serves its rules. Nothing that is not deployed is routed.
"""

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.network import proxy, settings_amazon
from app.cloud.network.tables_amazon import NetworkApi, NetworkLoadBalancer, NetworkTargetGroup

STATUS_OF = re.compile(r'"statusCode"\s*:\s*(\d{3})')
JSON_TYPE = "application/json"
INTERNAL_BODY = json.dumps({"message": "Internal server error"}).encode()


def _literal_count(template: str) -> int:
    return sum(1 for part in template.split("/") if part and not part.startswith("{"))


def specific_first(routes: list[proxy.Route]) -> tuple[proxy.Route, ...]:
    """Routes in the order they are tried: literal paths before variables, a greedy variable last,
    and an exact method before ANY."""

    def key(route: proxy.Route) -> tuple[int, int, int]:
        greedy = 1 if "+}" in route.template else 0
        return (greedy, -_literal_count(route.template), 1 if route.method == "ANY" else 0)

    return tuple(sorted(routes, key=key))


def _mock_answer(item: dict[str, Any]) -> proxy.Fixed:
    """A mock's answer: the status of its request template (200 when none), and the body of that
    status's response template."""
    status = 200
    templates = item.get("requestTemplates", {})
    for text in templates.values():
        found = STATUS_OF.search(text)
        if found:
            status = int(found.group(1))
            break
    responses = item.get("integrationResponses", {})
    response = responses.get(str(status), {})
    body = str(response.get("responseTemplates", {}).get(JSON_TYPE, ""))
    return proxy.Fixed(status, body.encode(), JSON_TYPE)


def _rest_action(integration: dict[str, Any] | None) -> proxy.Action:
    if integration is None:
        return proxy.Fixed(500, INTERNAL_BODY, JSON_TYPE)
    if integration["type"] == "MOCK":
        return _mock_answer(integration)
    return proxy.Forward((integration["uri"],), append=False)


def rest_routes(resources: dict[str, Any]) -> list[proxy.Route]:
    routes: list[proxy.Route] = []
    for resource in resources.values():
        for verb, method in resource["methods"].items():
            action = _rest_action(method.get("integration"))
            routes.append(proxy.Route(method=verb, template=resource["path"], action=action))
    return list(specific_first(routes))


def _http_action(doc: dict[str, Any], target: object) -> proxy.Action:
    if not isinstance(target, str) or not target.startswith("integrations/"):
        return proxy.Fixed(500, INTERNAL_BODY, JSON_TYPE)
    item = doc["integrations"][target[len("integrations/") :]]
    return proxy.Forward((item["IntegrationUri"],), append=False)


def http_routes(doc: dict[str, Any]) -> list[proxy.Route]:
    routes: list[proxy.Route] = []
    for route in doc["routes"].values():
        key = route["RouteKey"]
        if key == "$default":
            method, template = "ANY", "/{proxy+}"
        else:
            method, template = key.split(" ", 1)
        routes.append(proxy.Route(method, template, _http_action(doc, route.get("Target"))))
    return list(specific_first(routes))


def _gateway_routes(rows: list[NetworkApi]) -> dict[str, tuple[proxy.Route, ...]]:
    gateways: dict[str, tuple[proxy.Route, ...]] = {}
    for row in rows:
        doc = row.doc or {}
        for stage_name, stage in doc.get("stages", {}).items():
            deployment = doc.get("deployments", {}).get(stage.get("deploymentId"))
            if deployment is None:
                continue
            snapshot = deployment.get("snapshot", {})
            if row.kind == "rest":
                routes = rest_routes(snapshot)
            else:
                routes = http_routes(snapshot)
            gateways[f"{row.id}/{stage_name}"] = tuple(routes)
    return gateways


def _forward_action(
    doc: dict[str, Any], groups: dict[str, dict[str, Any]], action: dict[str, Any]
) -> proxy.Action:
    if action.get("type") == "fixed-response":
        return proxy.Fixed(
            int(action["status"]),
            str(action.get("body", "")).encode(),
            str(action.get("contentType", "text/plain")),
        )
    group = groups[action["target"]]
    addresses = tuple(
        f"http://{target['id']}:{target.get('port') or group['port']}"
        for target in group.get("targets", [])
        if target.get("state", "initial") != "removed"
    )
    return proxy.Forward(addresses, append=True)


def _rules(
    doc: dict[str, Any], groups: dict[str, dict[str, Any]]
) -> dict[str, tuple[proxy.Rule, ...]]:
    listeners: dict[str, tuple[proxy.Rule, ...]] = {}
    for listener in doc.get("listeners", {}).values():
        default = proxy.Rule(
            priority=proxy.DEFAULT_PRIORITY,
            action=_forward_action(doc, groups, listener["defaultAction"]),
        )
        rules = [
            proxy.Rule(
                priority=int(rule["priority"]),
                action=_forward_action(doc, groups, rule["action"]),
                methods=tuple(rule["conditions"].get("methods", [])),
                hosts=tuple(rule["conditions"].get("hosts", [])),
                paths=tuple(rule["conditions"].get("paths", [])),
            )
            for rule in listener.get("rules", {}).values()
        ]
        rules.sort(key=lambda each: each.priority)
        key = f"{doc['dnsName']}:{int(listener['port'])}".lower()
        listeners[key] = (*rules, default)
    return listeners


async def build(session: AsyncSession) -> proxy.Config:
    """The routing of every service that is switched on. A switched-off service routes nothing."""
    settings = settings_amazon.network_settings()
    gateways: dict[str, tuple[proxy.Route, ...]] = {}
    listeners: dict[str, tuple[proxy.Rule, ...]] = {}
    if settings.network_gateways_enabled:
        apis = (
            await session.scalars(select(NetworkApi).where(NetworkApi.kind.in_(("rest", "http"))))
        ).all()
        gateways = _gateway_routes(list(apis))
    if settings.network_balancers_enabled:
        groups = {
            row.arn: row.doc or {}
            for row in (await session.scalars(select(NetworkTargetGroup))).all()
        }
        for balancer in (await session.scalars(select(NetworkLoadBalancer))).all():
            doc = {**(balancer.doc or {}), "dnsName": balancer.dns_name}
            listeners.update(_rules(doc, groups))
    return proxy.Config(gateways=gateways, listeners=listeners)


def dns_name(name: str, region: str) -> str:
    """The name a load balancer answers to: `<name>.<region>.elb.<suffix>`."""
    return f"{name}.{region}.elb.{settings_amazon.network_settings().network_dns_suffix}".lower()
