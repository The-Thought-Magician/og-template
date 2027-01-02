"""Target groups of Elastic Load Balancing: create, describe, modify and delete, their targets,
and their attributes.

A target is an IP address and a port. It must pass the same address rule as a push (`check_target`):
a public address, or a private one only when the server's push_local setting allows it. Health
checks are recorded as the owner gives them, but they are not run: every target therefore stays
`initial` until it is deregistered, which is what ELB shows before the first check. Instance,
Lambda and ALB targets are refused, as there are no instances here.
"""

import ipaddress
from typing import Any

from sqlalchemy import select

from app.cloud.network import proxy
from app.cloud.network.amazon_common import ALNUM_LOWER, clean_text, may_use, random_id
from app.cloud.network.amazon_lb_ops import (
    bad,
    balancer,
    elb_name,
    group,
    group_in_use,
    int_of,
    items_of,
    refuse,
    tags_of,
)
from app.cloud.network.tables_amazon import NetworkTargetGroup

MAX_GROUPS = 100
MAX_TARGETS = 1000
MAX_REGISTER = 500
HTTP_ONLY = "Only HTTP target groups are served here: HTTPS, TCP and UDP are not."
SERVED_ATTRIBUTES = {
    "load_balancing.algorithm.type": "round_robin",
    "stickiness.enabled": "false",
}
HEALTH_FIELDS = (
    "HealthCheckEnabled",
    "HealthCheckPath",
    "HealthCheckIntervalSeconds",
    "HealthCheckTimeoutSeconds",
    "HealthyThresholdCount",
    "UnhealthyThresholdCount",
)
Result = dict[str, Any] | None


def _group_json(row: NetworkTargetGroup) -> dict[str, Any]:
    doc = row.doc or {}
    health = doc.get("health", {})
    return {
        "TargetGroupArn": row.arn,
        "TargetGroupName": row.name,
        "Protocol": "HTTP",
        "Port": doc.get("port", 80),
        "VpcId": doc.get("vpcId"),
        "HealthCheckProtocol": "HTTP",
        "HealthCheckPort": "traffic-port",
        "HealthCheckEnabled": health.get("HealthCheckEnabled", True),
        "HealthCheckPath": health.get("HealthCheckPath", "/"),
        "HealthCheckIntervalSeconds": health.get("HealthCheckIntervalSeconds", 30),
        "HealthCheckTimeoutSeconds": health.get("HealthCheckTimeoutSeconds", 5),
        "HealthyThresholdCount": health.get("HealthyThresholdCount", 5),
        "UnhealthyThresholdCount": health.get("UnhealthyThresholdCount", 2),
        "Matcher": {"HttpCode": doc.get("matcher", "200")},
        "TargetType": "ip",
        "ProtocolVersion": "HTTP1",
        "IpAddressType": "ipv4",
    }


def _health_from(params: dict[str, Any], old: dict[str, Any]) -> dict[str, Any]:
    """The recorded health settings, with the owner's new values where they are given."""
    health = dict(old)
    for key in HEALTH_FIELDS:
        if key in params:
            health[key] = params[key]
    if "HealthCheckEnabled" in health:
        health["HealthCheckEnabled"] = str(health["HealthCheckEnabled"]).lower() == "true"
    for key in (
        "HealthCheckIntervalSeconds",
        "HealthCheckTimeoutSeconds",
        "HealthyThresholdCount",
        "UnhealthyThresholdCount",
    ):
        if key in health:
            health[key] = int_of(health[key], key, 2, 300)
    if "HealthCheckPath" in health:
        health["HealthCheckPath"] = clean_text(
            health["HealthCheckPath"], "HealthCheckPath", 1024, low=1
        )
    return health


def _refuse_kinds(params: dict[str, Any]) -> None:
    if params.get("TargetType", "ip") != "ip":
        raise refuse("Only IP address targets are served here: there are no instances to register.")
    if params.get("ProtocolVersion", "HTTP1") != "HTTP1":
        raise refuse("Only HTTP/1 target groups are served here.")
    if params.get("IpAddressType", "ipv4") != "ipv4":
        raise refuse("Only the IPv4 address type is served here.")
    if params.get("TargetControlPort") or params.get("QuicCidEncryptionEnabled"):
        raise refuse("Target control ports and QUIC are not served here.")
    if (
        params.get("Protocol", "HTTP") != "HTTP"
        or params.get("HealthCheckProtocol", "HTTP") != "HTTP"
    ):
        raise refuse(HTTP_ONLY)


async def create_target_group(ask: Any) -> Result:
    params = ask.params
    _refuse_kinds(params)
    name = elb_name(params.get("Name"))
    if not may_use(ask.caller, name):
        raise refuse("This key may not make a target group with that name.")
    if await ask.session.scalar(select(NetworkTargetGroup).where(NetworkTargetGroup.name == name)):
        raise bad("DuplicateTargetGroupName", "A target group with that name already exists.")
    if len((await ask.session.scalars(select(NetworkTargetGroup))).all()) >= MAX_GROUPS:
        raise bad("TooManyTargetGroups", "The target group limit of this server is reached.")
    port = int_of(params.get("Port", 80), "Port", 1, 65535)
    matcher = params.get("Matcher")
    code = matcher.get("HttpCode", "200") if isinstance(matcher, dict) else "200"
    region = ask.settings.cloud_region
    arn = (
        f"arn:aws:elasticloadbalancing:{region}:{ask.settings.cloud_account_id}"
        f":targetgroup/{name}/{random_id(ALNUM_LOWER, 16)}"
    )
    doc = {
        "protocol": "HTTP",
        "port": port,
        "vpcId": params.get("VpcId"),
        "targetType": "ip",
        "health": _health_from(params, {}),
        "matcher": clean_text(code, "Matcher", 32, low=1),
        "targets": [],
        "attributes": dict(SERVED_ATTRIBUTES),
    }
    row = NetworkTargetGroup(arn=arn, name=name, doc=doc, tags=tags_of(params), created_at=ask.now)
    ask.session.add(row)
    return {"TargetGroups": [_group_json(row)]}


async def describe_target_groups(ask: Any) -> Result:
    if "Marker" in ask.params:
        raise bad(
            "InvalidNextToken", "No Marker is issued here: every target group is in one list."
        )
    arns = items_of(ask.params, "TargetGroupArns", 20)
    names = items_of(ask.params, "Names", 20)
    rows = [
        row
        for row in (
            await ask.session.scalars(select(NetworkTargetGroup).order_by(NetworkTargetGroup.name))
        ).all()
        if may_use(ask.caller, row.name)
    ]
    for wanted, key in [(arns, "arn"), (names, "name")]:
        for value in wanted:
            if not any(getattr(row, key) == value for row in rows):
                raise bad("TargetGroupNotFound", "The specified target group does not exist.")
    chosen = [
        row for row in rows if (not arns or row.arn in arns) and (not names or row.name in names)
    ]
    if ask.params.get("LoadBalancerArn"):
        chosen = [
            row for row in chosen if await _serves(ask, ask.params["LoadBalancerArn"], row.arn)
        ]
    return {"TargetGroups": [_group_json(row) for row in chosen]}


async def _serves(ask: Any, lb_arn: str, group_arn: str) -> bool:
    _, doc = await balancer(ask, lb_arn)
    actions = [listener["defaultAction"] for listener in doc["listeners"].values()]
    for listener in doc["listeners"].values():
        actions += [rule["action"] for rule in listener["rules"].values()]
    return any(action.get("target") == group_arn for action in actions)


async def modify_target_group(ask: Any) -> Result:
    row = await group(ask, ask.params.get("TargetGroupArn", ""), lock=True)
    doc = dict(row.doc or {})
    doc["health"] = _health_from(ask.params, doc.get("health", {}))
    if "Matcher" in ask.params:
        matcher = ask.params["Matcher"]
        if not isinstance(matcher, dict):
            raise bad("ValidationError", "Matcher is a structure with an HttpCode.")
        doc["matcher"] = clean_text(matcher.get("HttpCode", "200"), "Matcher", 32, low=1)
    row.doc = doc
    return {"TargetGroups": [_group_json(row)]}


async def delete_target_group(ask: Any) -> Result:
    row = await group(ask, ask.params.get("TargetGroupArn", ""), lock=True)
    if await group_in_use(ask, row.arn):
        raise bad("ResourceInUse", "A listener or rule still forwards to the target group.")
    await ask.session.delete(row)
    return None


def _target_of(raw: object, default_port: int) -> tuple[str, int]:
    """An IP address and a port from one target. The address must be an IP address."""
    if not isinstance(raw, dict):
        raise bad("ValidationError", "A target is an Id and, optionally, a Port.")
    ident = clean_text(raw.get("Id"), "Id", 64, low=1)
    try:
        ipaddress.ip_address(ident)
    except ValueError:
        raise bad(
            "InvalidTarget", "A target must be an IP address: instances are not served here."
        ) from None
    port = int_of(raw.get("Port", default_port), "Port", 1, 65535)
    return ident, port


def _check_target(ident: str, port: int, local: bool) -> None:
    """A target is reached over plain http, which the address rule allows only for local targets."""
    host = f"[{ident}]" if ":" in ident else ident
    try:
        proxy.check_target(f"http://{host}:{port}", local)
    except proxy.TargetRefused as refused:
        raise bad(
            "InvalidTarget",
            "Targets are reached over plain http, which is allowed only when CLOUD_PUSH_LOCAL "
            f"is true. {refused}",
        ) from None


async def register_targets(ask: Any) -> Result:
    row = await group(ask, ask.params.get("TargetGroupArn", ""), lock=True)
    doc = dict(row.doc or {})
    raw = items_of(ask.params, "Targets", MAX_REGISTER)
    targets = list(doc.get("targets", []))
    local = ask.settings.cloud_push_local
    for item in raw:
        ident, port = _target_of(item, doc.get("port", 80))
        _check_target(ident, port, local)
        existing = [t for t in targets if t["id"] == ident and t["port"] == port]
        if not existing:
            if len(targets) >= MAX_TARGETS:
                raise bad("TooManyTargets", "The target limit of this server is reached.")
            targets.append({"id": ident, "port": port, "state": "initial"})
    doc["targets"] = targets
    row.doc = doc
    return None


async def deregister_targets(ask: Any) -> Result:
    row = await group(ask, ask.params.get("TargetGroupArn", ""), lock=True)
    doc = dict(row.doc or {})
    gone = {
        _target_of(item, doc.get("port", 80))
        for item in items_of(ask.params, "Targets", MAX_REGISTER)
    }
    doc["targets"] = [t for t in doc.get("targets", []) if (t["id"], t["port"]) not in gone]
    row.doc = doc
    return None


async def describe_target_health(ask: Any) -> Result:
    row = await group(ask, ask.params.get("TargetGroupArn", ""))
    known = {(t["id"], t["port"]): t for t in (row.doc or {}).get("targets", [])}
    asked = items_of(ask.params, "Targets", MAX_REGISTER)
    wanted = (
        [_target_of(item, (row.doc or {}).get("port", 80)) for item in asked]
        if asked
        else list(known)
    )
    found = []
    for ident, port in wanted:
        target = {"Id": ident, "Port": port}
        if (ident, port) in known:
            health = {
                "State": "initial",
                "Reason": "Elb.InitialHealthChecking",
                "Description": "Health checks are not run on this server.",
            }
        else:
            health = {
                "State": "unused",
                "Reason": "Target.NotRegistered",
                "Description": "Target is not registered to the target group.",
            }
        found.append({"Target": target, "TargetHealth": health})
    return {"TargetHealthDescriptions": found}


async def describe_target_group_attributes(ask: Any) -> Result:
    row = await group(ask, ask.params.get("TargetGroupArn", ""))
    attributes = dict(SERVED_ATTRIBUTES) | dict((row.doc or {}).get("attributes", {}))
    return {"Attributes": [{"Key": k, "Value": v} for k, v in attributes.items()]}


async def modify_target_group_attributes(ask: Any) -> Result:
    row = await group(ask, ask.params.get("TargetGroupArn", ""), lock=True)
    doc = dict(row.doc or {})
    attributes = dict(doc.get("attributes", {}))
    for item in items_of(ask.params, "Attributes", len(SERVED_ATTRIBUTES)):
        if not isinstance(item, dict):
            raise bad("ValidationError", "An attribute has a Key and a Value.")
        key, value = item.get("Key"), item.get("Value")
        if not isinstance(key, str):
            raise bad("ValidationError", "An attribute has a Key and a Value.")
        if SERVED_ATTRIBUTES.get(key) != value:
            raise bad(
                "InvalidConfigurationRequest", f"The attribute {key}={value} is not served here."
            )
        attributes[key] = value
    doc["attributes"] = attributes
    row.doc = doc
    return {"Attributes": [{"Key": k, "Value": v} for k, v in attributes.items()]}


HANDLERS: dict[str, Any] = {
    "CreateTargetGroup": create_target_group,
    "DescribeTargetGroups": describe_target_groups,
    "ModifyTargetGroup": modify_target_group,
    "DeleteTargetGroup": delete_target_group,
    "RegisterTargets": register_targets,
    "DeregisterTargets": deregister_targets,
    "DescribeTargetHealth": describe_target_health,
    "DescribeTargetGroupAttributes": describe_target_group_attributes,
    "ModifyTargetGroupAttributes": modify_target_group_attributes,
}
