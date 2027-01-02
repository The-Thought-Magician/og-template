"""Load balancers of Elastic Load Balancing: create, list, delete, attributes and tags, and the
helpers that the listener, rule and target group modules share. Listeners and rules are in
amazon_lb_rules.py, target groups and targets in amazon_lb_groups.py.

A balancer's listeners and rules are kept in its document. Listings return every item at once, as
a balancer holds at most 50 balancers per server and 50 listeners and 100 rules per balancer; a call
that sends a Marker is refused, because no Marker is ever issued.
"""

import copy
from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.network import amazon_routes
from app.cloud.network.amazon_common import (
    ALNUM_LOWER,
    ELB_NAME,
    Ask,
    clean_text,
    may_use,
    random_id,
)
from app.cloud.network.tables_amazon import NetworkLoadBalancer, NetworkTargetGroup

MAX_BALANCERS = 50
MAX_TAGS = 50
SERVED_ATTRIBUTES = ("deletion_protection.enabled",)
Result = dict[str, Any] | None


def bad(code: str, message: str) -> Refused:
    return Refused(code, message, 400)


def refuse(message: str) -> Refused:
    return Refused("OperationNotPermitted", message, 400)


def int_of(value: object, label: str, low: int, high: int) -> int:
    text = str(value) if value is not None else ""
    if not text.isdigit() or not low <= int(text) <= high:
        raise bad("ValidationError", f"{label} must be a whole number from {low} to {high}.")
    return int(text)


def items_of(params: dict[str, Any], key: str, high: int) -> list[Any]:
    """A list parameter, which the form gives as one value or as a list of them."""
    value = params.get(key, [])
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or len(value) > high:
        raise bad("ValidationError", f"{key} must have at most {high} items.")
    return value


def elb_name(value: object) -> str:
    name = clean_text(value, "Name", 32, low=1)
    if ELB_NAME.fullmatch(name) is None:
        raise bad(
            "ValidationError",
            "Names use letters, digits and hyphens, and do not start or end with one.",
        )
    return name


def tags_of(params: dict[str, Any], key: str = "Tags") -> dict[str, str]:
    tags: dict[str, str] = {}
    for item in items_of(params, key, MAX_TAGS):
        if not isinstance(item, dict) or set(item) - {"Key", "Value"}:
            raise bad("ValidationError", "A tag has a Key and a Value.")
        name = clean_text(item.get("Key"), "tag key", 128, low=1)
        tags[name] = clean_text(item.get("Value", ""), "tag value", 256)
    return tags


def tag_list(tags: dict[str, str]) -> list[dict[str, str]]:
    return [{"Key": key, "Value": value} for key, value in tags.items()]


def copied(doc: dict[str, Any] | None) -> dict[str, Any]:
    return copy.deepcopy(doc or {})


async def balancer(
    ask: Ask, arn: str, lock: bool = False
) -> tuple[NetworkLoadBalancer, dict[str, Any]]:
    """The balancer a call names, or LoadBalancerNotFound. A name the key may not use is not
    found."""
    query = select(NetworkLoadBalancer).where(NetworkLoadBalancer.arn == arn)
    if lock:
        query = query.with_for_update()
    row = await ask.session.scalar(query)
    if row is None or not may_use(ask.caller, row.name):
        raise bad("LoadBalancerNotFound", "The specified load balancer does not exist.")
    return row, copied(row.doc)


async def owner_of(
    ask: Ask, arn: str, label: str = "listener"
) -> tuple[NetworkLoadBalancer, dict[str, Any]]:
    """The balancer that holds a listener or a rule, found by the arn the call names."""
    for row in (await ask.session.scalars(select(NetworkLoadBalancer).with_for_update())).all():
        doc = copied(row.doc)
        if may_use(ask.caller, row.name) and holds(doc, arn):
            return row, doc
    raise bad(
        "ListenerNotFound" if label == "listener" else "RuleNotFound",
        f"The specified {label} does not exist.",
    )


def holds(doc: dict[str, Any], arn: str) -> bool:
    for listener in doc.get("listeners", {}).values():
        if listener["arn"] == arn or arn in listener["rules"] or arn == listener["defaultRuleArn"]:
            return True
    return False


async def group(ask: Ask, arn: str, lock: bool = False) -> NetworkTargetGroup:
    query = select(NetworkTargetGroup).where(NetworkTargetGroup.arn == arn)
    if lock:
        query = query.with_for_update()
    row = await ask.session.scalar(query)
    if row is None or not may_use(ask.caller, row.name):
        raise bad("TargetGroupNotFound", "The specified target group does not exist.")
    return row


async def group_in_use(ask: Ask, arn: str) -> bool:
    """Whether a listener default or a rule forwards to the target group."""
    for row in (await ask.session.scalars(select(NetworkLoadBalancer))).all():
        for listener in (row.doc or {}).get("listeners", {}).values():
            actions = [
                listener["defaultAction"],
                *(r["action"] for r in listener["rules"].values()),
            ]
            if any(action.get("target") == arn for action in actions):
                return True
    return False


async def tagged(ask: Ask, arn: str, lock: bool) -> Any:
    """The row that holds the tags of a balancer or a target group."""
    if ":loadbalancer/" in arn:
        row, _ = await balancer(ask, arn, lock=lock)
        return row
    if ":targetgroup/" in arn:
        return await group(ask, arn, lock=lock)
    raise Refused(
        "UnsupportedOperation", "Tags are served for balancers and target groups only.", 400
    )


def _lb_json(row: NetworkLoadBalancer, doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "LoadBalancerArn": row.arn,
        "DNSName": row.dns_name,
        "CreatedTime": row.created_at.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "LoadBalancerName": row.name,
        "Scheme": doc.get("scheme", "internet-facing"),
        "VpcId": None,
        "State": {"Code": "active"},
        "Type": "application",
        "AvailabilityZones": [],
        "SecurityGroups": doc.get("securityGroups", []),
        "IpAddressType": "ipv4",
    }


async def create_load_balancer(ask: Ask) -> Result:
    params = ask.params
    if any(params.get(key) for key in ("SubnetMappings", "IpamPools", "CustomerOwnedIpv4Pool")):
        raise refuse("Subnet mappings and IP pools are not served here.")
    if params.get("Type", "application") != "application":
        raise refuse("Only application load balancers are served here.")
    if params.get("IpAddressType", "ipv4") != "ipv4":
        raise refuse("Only the IPv4 address type is served here.")
    name = elb_name(params.get("Name"))
    if not may_use(ask.caller, name):
        raise refuse("This key may not make a balancer with that name.")
    if await ask.session.scalar(
        select(NetworkLoadBalancer).where(NetworkLoadBalancer.name == name)
    ):
        raise bad("DuplicateLoadBalancerName", "A load balancer with that name already exists.")
    if len((await ask.session.scalars(select(NetworkLoadBalancer))).all()) >= MAX_BALANCERS:
        raise bad("TooManyLoadBalancers", "The load balancer limit of this server is reached.")
    scheme = params.get("Scheme", "internet-facing")
    if scheme not in ("internet-facing", "internal"):
        raise bad("ValidationError", "Scheme must be internet-facing or internal.")
    region = ask.settings.cloud_region
    arn = (
        f"arn:aws:elasticloadbalancing:{region}:{ask.settings.cloud_account_id}"
        f":loadbalancer/app/{name}/{random_id(ALNUM_LOWER, 16)}"
    )
    doc = {
        "scheme": scheme,
        "subnets": items_of(params, "Subnets", 20),
        "securityGroups": items_of(params, "SecurityGroups", 5),
        "listeners": {},
        "attributes": {"deletion_protection.enabled": "false"},
    }
    row = NetworkLoadBalancer(
        arn=arn,
        name=name,
        dns_name=amazon_routes.dns_name(name, region),
        doc=doc,
        tags=tags_of(params),
        created_at=ask.now,
    )
    ask.session.add(row)
    return {"LoadBalancers": [_lb_json(row, doc)]}


async def describe_load_balancers(ask: Ask) -> Result:
    if "Marker" in ask.params:
        raise bad("InvalidNextToken", "No Marker is issued here: every balancer is in one list.")
    arns = items_of(ask.params, "LoadBalancerArns", 20)
    names = items_of(ask.params, "Names", 20)
    found = await ask.session.scalars(
        select(NetworkLoadBalancer).order_by(NetworkLoadBalancer.name)
    )
    rows = [row for row in found if may_use(ask.caller, row.name)]
    for wanted, key in [(arns, "arn"), (names, "name")]:
        for value in wanted:
            if not any(getattr(row, key) == value for row in rows):
                raise bad("LoadBalancerNotFound", "The specified load balancer does not exist.")
    chosen = [
        row for row in rows if (not arns or row.arn in arns) and (not names or row.name in names)
    ]
    return {"LoadBalancers": [_lb_json(row, row.doc or {}) for row in chosen]}


async def delete_load_balancer(ask: Ask) -> Result:
    row, doc = await balancer(ask, ask.params.get("LoadBalancerArn", ""), lock=True)
    if doc.get("attributes", {}).get("deletion_protection.enabled") == "true":
        raise bad("OperationNotPermitted", "Deletion protection is on for this balancer.")
    await ask.session.delete(row)
    return None


def _attributes(doc: dict[str, Any]) -> list[dict[str, str]]:
    found = doc.get("attributes", {})
    return [{"Key": key, "Value": found.get(key, "false")} for key in SERVED_ATTRIBUTES]


async def describe_load_balancer_attributes(ask: Ask) -> Result:
    _, doc = await balancer(ask, ask.params.get("LoadBalancerArn", ""))
    return {"Attributes": _attributes(doc)}


async def modify_load_balancer_attributes(ask: Ask) -> Result:
    row, doc = await balancer(ask, ask.params.get("LoadBalancerArn", ""), lock=True)
    for item in items_of(ask.params, "Attributes", len(SERVED_ATTRIBUTES)):
        if not isinstance(item, dict):
            raise bad("ValidationError", "An attribute has a Key and a Value.")
        key, value = item.get("Key"), item.get("Value")
        if key not in SERVED_ATTRIBUTES or value not in ("true", "false"):
            raise bad("InvalidConfigurationRequest", f"The attribute {key} is not served here.")
        doc.setdefault("attributes", {})[key] = value
    row.doc = doc
    return {"Attributes": _attributes(doc)}


async def describe_tags(ask: Ask) -> Result:
    descriptions = []
    for arn in items_of(ask.params, "ResourceArns", 20):
        row = await tagged(ask, arn, lock=False)
        descriptions.append({"ResourceArn": arn, "Tags": tag_list(dict(row.tags or {}))})
    return {"TagDescriptions": descriptions}


async def add_tags(ask: Ask) -> Result:
    tags = tags_of(ask.params)
    for arn in items_of(ask.params, "ResourceArns", 20):
        row = await tagged(ask, arn, lock=True)
        merged = {**dict(row.tags or {}), **tags}
        if len(merged) > MAX_TAGS:
            raise bad("TooManyTags", "A resource holds at most 50 tags.")
        row.tags = merged
    return None


async def remove_tags(ask: Ask) -> Result:
    keys = items_of(ask.params, "TagKeys", MAX_TAGS)
    for arn in items_of(ask.params, "ResourceArns", 20):
        row = await tagged(ask, arn, lock=True)
        row.tags = {k: v for k, v in dict(row.tags or {}).items() if k not in keys}
    return None


HANDLERS: dict[str, Any] = {
    "CreateLoadBalancer": create_load_balancer,
    "DescribeLoadBalancers": describe_load_balancers,
    "DeleteLoadBalancer": delete_load_balancer,
    "DescribeLoadBalancerAttributes": describe_load_balancer_attributes,
    "ModifyLoadBalancerAttributes": modify_load_balancer_attributes,
    "DescribeTags": describe_tags,
    "AddTags": add_tags,
    "RemoveTags": remove_tags,
}
