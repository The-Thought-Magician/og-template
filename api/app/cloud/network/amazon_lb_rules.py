"""Listeners and rules of a load balancer. A listener is one HTTP port, and the proxy names it
`<dns name>:<port>`, so a client picks a listener by the Host header it sends. Each listener has
a default action and rules, which are tried by priority; the default rule is tried last.

Served: HTTP listeners, and rules whose conditions are host-header, path-pattern or
http-request-method, whose actions are forward to a target group and fixed-response. Anything else
is refused, with its reason, before it is kept.
"""

from typing import Any

from sqlalchemy import select

from app.cloud.network.amazon_common import ALNUM_LOWER, clean_text, may_use, random_id
from app.cloud.network.amazon_lb_ops import (
    bad,
    balancer,
    group,
    int_of,
    items_of,
    owner_of,
    refuse,
)
from app.cloud.network.tables_amazon import NetworkLoadBalancer

MAX_LISTENERS = 50
MAX_RULES = 100
HTTPS_REFUSED = "Only HTTP listeners are served here: HTTPS is not."
FIXED_TYPES = ("text/plain", "text/css", "text/html", "application/javascript", "application/json")
FIELDS = {
    "host-header": ("HostHeaderConfig", "hosts"),
    "path-pattern": ("PathPatternConfig", "paths"),
    "http-request-method": ("HttpRequestMethodConfig", "methods"),
}
Result = dict[str, Any] | None


def _child_arn(parent: str, kind: str, segment: str) -> str:
    """The arn of a listener (under a balancer) or of a rule (under a listener), as ELB builds it:
    the parent's arn with its kind changed, and the new id last."""
    if ":loadbalancer/" in parent:
        base = parent.replace(":loadbalancer/", f":{kind}/", 1)
    else:
        base = parent.replace(":listener/", f":{kind}/", 1)
    return f"{base}/{segment}"


def _action_json(action: dict[str, Any], order: int = 1) -> dict[str, Any]:
    if action["type"] == "forward":
        return {"Type": "forward", "TargetGroupArn": action["target"], "Order": order}
    return {
        "Type": "fixed-response",
        "Order": order,
        "FixedResponseConfig": {
            "StatusCode": str(action["status"]),
            "ContentType": action["contentType"],
            "MessageBody": action["body"],
        },
    }


async def _store_action(ask: Any, raw: object) -> dict[str, Any]:
    """An action as it is kept. Forward goes to one target group; fixed-response is a fixed
    answer."""
    if not isinstance(raw, dict):
        raise bad("ValidationError", "An action must be a structure.")
    kind = raw.get("Type")
    if kind == "forward":
        target = raw.get("TargetGroupArn")
        config = raw.get("ForwardConfig") or {}
        if not target and config.get("TargetGroups"):
            groups = config["TargetGroups"]
            if len(groups) != 1 or "Weight" in groups[0]:
                raise refuse("Weighted forwarding is not served here.")
            target = groups[0].get("TargetGroupArn")
        if not target:
            raise bad("ValidationError", "A forward action needs a target group.")
        await group(ask, str(target))
        return {"type": "forward", "target": str(target)}
    if kind == "fixed-response":
        config = raw.get("FixedResponseConfig") or {}
        status = str(config.get("StatusCode", ""))
        if not (status.isdigit() and 200 <= int(status) <= 599):
            raise bad("ValidationError", "The status code must be from 200 to 599.")
        content = config.get("ContentType", "text/plain")
        if content not in FIXED_TYPES:
            raise bad("ValidationError", "That content type is not served here.")
        body = clean_text(config.get("MessageBody", ""), "MessageBody", 1024)
        return {
            "type": "fixed-response",
            "status": int(status),
            "contentType": content,
            "body": body,
        }
    raise refuse(f"The action {kind} is not served here: only forward and fixed-response are.")


def _one(raw: list[Any]) -> Any:
    if len(raw) != 1:
        raise bad("ValidationError", "A listener or rule takes exactly one action here.")
    return raw[0]


def _conditions(raw: list[Any]) -> dict[str, list[str]]:
    """The conditions of a rule as lists of hosts, paths and methods, each field given once."""
    found: dict[str, list[str]] = {"hosts": [], "paths": [], "methods": []}
    seen: set[str] = set()
    for cond in raw:
        if not isinstance(cond, dict):
            raise bad("ValidationError", "A condition must be a structure.")
        field = cond.get("Field")
        if field not in FIELDS or field in seen:
            raise refuse(f"The condition {field} is not served here.")
        seen.add(field)
        config_name, key = FIELDS[field]
        config = cond.get(config_name) or {}
        values = cond.get("Values") or config.get("Values") or []
        if not isinstance(values, list) or not 1 <= len(values) <= 5:
            raise bad("ValidationError", "A condition has between 1 and 5 values.")
        clean = [clean_text(value, "condition value", 128, low=1) for value in values]
        if key == "hosts":
            clean = [value.lower() for value in clean]
        if key == "methods":
            clean = [value.upper() for value in clean]
        found[key] = clean
    if not seen:
        raise bad("ValidationError", "A rule needs at least one condition.")
    return found


def _listener_key(doc: dict[str, Any], arn: str) -> str:
    for key, listener in doc["listeners"].items():
        if listener["arn"] == arn:
            return key
    raise bad("ListenerNotFound", "The specified listener does not exist.")


def _listener_json(row: NetworkLoadBalancer, listener: dict[str, Any]) -> dict[str, Any]:
    return {
        "ListenerArn": listener["arn"],
        "LoadBalancerArn": row.arn,
        "Port": listener["port"],
        "Protocol": listener["protocol"],
        "DefaultActions": [_action_json(listener["defaultAction"])],
    }


def _check_port(doc: dict[str, Any], port: int, own: str | None) -> None:
    if any(item["port"] == port and item["arn"] != own for item in doc["listeners"].values()):
        raise bad("DuplicateListener", "A listener with that port already exists.")


async def create_listener(ask: Any) -> Result:
    params = ask.params
    for key in ("Certificates", "SslPolicy", "AlpnPolicy", "MutualAuthentication", "Tags"):
        if params.get(key):
            raise refuse("HTTPS, listener certificates and listener tags are not served here.")
    if params.get("Protocol", "HTTP") != "HTTP":
        raise refuse(HTTPS_REFUSED)
    row, doc = await balancer(ask, params.get("LoadBalancerArn", ""), lock=True)
    port = int_of(params.get("Port"), "Port", 1, 65535)
    _check_port(doc, port, None)
    if len(doc["listeners"]) >= MAX_LISTENERS:
        raise bad("TooManyListeners", "The listener limit of this server is reached.")
    default = await _store_action(ask, _one(items_of(params, "DefaultActions", 1)))
    arn = _child_arn(row.arn, "listener", random_id(ALNUM_LOWER, 16))
    doc["listeners"][arn] = {
        "arn": arn,
        "port": port,
        "protocol": "HTTP",
        "defaultAction": default,
        "defaultRuleArn": _child_arn(arn, "listener-rule", random_id(ALNUM_LOWER, 16)),
        "rules": {},
    }
    row.doc = doc
    return {"Listeners": [_listener_json(row, doc["listeners"][arn])]}


async def describe_listeners(ask: Any) -> Result:
    if "Marker" in ask.params:
        raise bad("InvalidNextToken", "No Marker is issued here: every listener is in one list.")
    if ask.params.get("LoadBalancerArn"):
        row, doc = await balancer(ask, ask.params["LoadBalancerArn"])
        pairs = [(row, doc)]
    else:
        rows = (await ask.session.scalars(select(NetworkLoadBalancer))).all()
        pairs = [(row, row.doc or {}) for row in rows if may_use(ask.caller, row.name)]
    wanted = items_of(ask.params, "ListenerArns", 50)
    found = [
        _listener_json(row, listener)
        for row, doc in pairs
        for listener in doc.get("listeners", {}).values()
        if not wanted or listener["arn"] in wanted
    ]
    if wanted and {item["ListenerArn"] for item in found} != set(wanted):
        raise bad("ListenerNotFound", "The specified listener does not exist.")
    return {"Listeners": found}


async def modify_listener(ask: Any) -> Result:
    row, doc = await owner_of(ask, ask.params.get("ListenerArn", ""))
    arn = ask.params["ListenerArn"]
    listener = doc["listeners"][_listener_key(doc, arn)]
    if "Protocol" in ask.params and ask.params["Protocol"] != "HTTP":
        raise refuse(HTTPS_REFUSED)
    if "Port" in ask.params:
        port = int_of(ask.params["Port"], "Port", 1, 65535)
        _check_port(doc, port, arn)
        listener["port"] = port
    if "DefaultActions" in ask.params:
        listener["defaultAction"] = await _store_action(
            ask, _one(items_of(ask.params, "DefaultActions", 1))
        )
    row.doc = doc
    return {"Listeners": [_listener_json(row, listener)]}


async def delete_listener(ask: Any) -> Result:
    row, doc = await owner_of(ask, ask.params.get("ListenerArn", ""))
    del doc["listeners"][_listener_key(doc, ask.params["ListenerArn"])]
    row.doc = doc
    return None


def _rule_json(rule: dict[str, Any]) -> dict[str, Any]:
    conditions = []
    for field, (config_name, key) in FIELDS.items():
        values = rule["conditions"].get(key)
        if values:
            conditions.append({"Field": field, "Values": values, config_name: {"Values": values}})
    return {
        "RuleArn": rule["arn"],
        "Priority": "default" if rule["isDefault"] else str(rule["priority"]),
        "Conditions": conditions,
        "Actions": [_action_json(rule["action"])],
        "IsDefault": rule["isDefault"],
    }


def _all_rules(listener: dict[str, Any]) -> list[dict[str, Any]]:
    """The rules of a listener in priority order, with the default rule last."""
    rules = sorted(listener["rules"].values(), key=lambda rule: rule["priority"])
    default = {
        "arn": listener["defaultRuleArn"],
        "priority": 0,
        "isDefault": True,
        "conditions": {},
        "action": listener["defaultAction"],
    }
    return [*rules, default]


def _find_rule(doc: dict[str, Any], rule_arn: str) -> tuple[dict[str, Any], dict[str, Any]]:
    for listener in doc["listeners"].values():
        if rule_arn in listener["rules"]:
            return listener, listener["rules"][rule_arn]
        if listener["defaultRuleArn"] == rule_arn:
            return listener, {
                "arn": rule_arn,
                "isDefault": True,
                "conditions": {},
                "action": listener["defaultAction"],
                "priority": 0,
            }
    raise bad("RuleNotFound", "The specified rule does not exist.")


def _check_priority(listener: dict[str, Any], priority: int, own: str | None) -> None:
    if any(rule["priority"] == priority and arn != own for arn, rule in listener["rules"].items()):
        raise bad("PriorityInUse", "That priority is already used on this listener.")


async def create_rule(ask: Any) -> Result:
    params = ask.params
    if params.get("Tags") or params.get("Transforms"):
        raise refuse("Rule tags and transforms are not served here.")
    row, doc = await owner_of(ask, params.get("ListenerArn", ""))
    listener = doc["listeners"][_listener_key(doc, params["ListenerArn"])]
    priority = int_of(params.get("Priority"), "Priority", 1, 50000)
    _check_priority(listener, priority, None)
    if len(listener["rules"]) >= MAX_RULES:
        raise bad("TooManyRules", "The rule limit of this server is reached.")
    arn = _child_arn(listener["arn"], "listener-rule", random_id(ALNUM_LOWER, 16))
    rule = {
        "arn": arn,
        "priority": priority,
        "isDefault": False,
        "conditions": _conditions(items_of(params, "Conditions", 5)),
        "action": await _store_action(ask, _one(items_of(params, "Actions", 1))),
    }
    listener["rules"][arn] = rule
    row.doc = doc
    return {"Rules": [_rule_json(rule)]}


async def describe_rules(ask: Any) -> Result:
    if "Marker" in ask.params:
        raise bad("InvalidNextToken", "No Marker is issued here: every rule is in one list.")
    wanted = items_of(ask.params, "RuleArns", 20)
    if ask.params.get("ListenerArn"):
        row, doc = await owner_of(ask, ask.params["ListenerArn"])
        listeners = [(row, doc["listeners"][_listener_key(doc, ask.params["ListenerArn"])])]
    else:
        rows = (await ask.session.scalars(select(NetworkLoadBalancer))).all()
        listeners = [
            (row, listener)
            for row in rows
            if may_use(ask.caller, row.name)
            for listener in (row.doc or {}).get("listeners", {}).values()
        ]
    found = [
        _rule_json(rule)
        for row, listener in listeners
        for rule in _all_rules(listener)
        if not wanted or rule["arn"] in wanted
    ]
    if wanted and {item["RuleArn"] for item in found} != set(wanted):
        raise bad("RuleNotFound", "The specified rule does not exist.")
    return {"Rules": found}


async def modify_rule(ask: Any) -> Result:
    row, doc = await owner_of(ask, ask.params.get("RuleArn", ""), "rule")
    _, rule = _find_rule(doc, ask.params["RuleArn"])
    if rule["isDefault"]:
        raise refuse("The default rule cannot be changed here: change the default action.")
    if "Conditions" in ask.params:
        rule["conditions"] = _conditions(items_of(ask.params, "Conditions", 5))
    if "Actions" in ask.params:
        rule["action"] = await _store_action(ask, _one(items_of(ask.params, "Actions", 1)))
    row.doc = doc
    return {"Rules": [_rule_json(rule)]}


async def delete_rule(ask: Any) -> Result:
    row, doc = await owner_of(ask, ask.params.get("RuleArn", ""), "rule")
    listener, rule = _find_rule(doc, ask.params["RuleArn"])
    if rule["isDefault"]:
        raise refuse("The default rule cannot be deleted.")
    del listener["rules"][rule["arn"]]
    row.doc = doc
    return None


async def set_rule_priorities(ask: Any) -> Result:
    """Moves rules to new priorities. The balancer's document is read once, so every move of the
    call is kept; all moves are made before they are checked, so two rules may swap."""
    docs: dict[str, tuple[NetworkLoadBalancer, dict[str, Any]]] = {}
    moved: list[tuple[dict[str, Any], dict[str, Any], int]] = []
    for item in items_of(ask.params, "RulePriorities", 10):
        if not isinstance(item, dict):
            raise bad("ValidationError", "A priority is a rule and a number.")
        rule_arn = str(item.get("RuleArn", ""))
        row, doc = await owner_of(ask, rule_arn, "rule")
        row, doc = docs.setdefault(row.arn, (row, doc))
        listener, rule = _find_rule(doc, rule_arn)
        if rule["isDefault"]:
            raise refuse("The default rule has no priority.")
        moved.append((listener, rule, int_of(item.get("Priority"), "Priority", 1, 50000)))
    for _, rule, priority in moved:
        rule["priority"] = priority
    for listener, rule, _ in moved:
        _check_priority(listener, rule["priority"], rule["arn"])
    for row, doc in docs.values():
        row.doc = doc
    return {"Rules": [_rule_json(rule) for _, rule, _ in moved]}


HANDLERS: dict[str, Any] = {
    "CreateListener": create_listener,
    "DescribeListeners": describe_listeners,
    "ModifyListener": modify_listener,
    "DeleteListener": delete_listener,
    "CreateRule": create_rule,
    "DescribeRules": describe_rules,
    "ModifyRule": modify_rule,
    "DeleteRule": delete_rule,
    "SetRulePriorities": set_rule_priorities,
}
