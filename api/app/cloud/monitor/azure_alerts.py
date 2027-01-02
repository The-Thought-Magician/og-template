"""Metric alerts, as Azure Resource Manager writes them: the rule's body, its checks, and the calls
that make, read, change, list and delete a rule, and read its status.

A rule is stored as the body the client sent, with its ID, and as the alarm that is evaluated
(azure_alarms.py). Only static threshold criteria run here. A dynamic threshold, a web test, and a
PromQL criterion are refused when the rule is made, in the words of the refusal.
"""

from collections.abc import Mapping
from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.monitor import alarms
from app.cloud.monitor.alarms import Action
from app.cloud.monitor.azure_alarms import ALARM_KIND, COMPARE, STATISTIC, find_alarm, group_actions
from app.cloud.monitor.azure_auth import allow
from app.cloud.monitor.azure_common import (
    NAME,
    arm_id,
    arm_key,
    find_item,
    list_items,
    list_of,
    object_body,
    text_of,
)
from app.cloud.monitor.azure_time import ALERT_MAX, ALERT_MIN, seconds_of, stamp
from app.cloud.monitor.common import Problem, Reply
from app.models import CloudAlarm, CloudMonitorItem

ARM_TYPE = "Microsoft.Insights/metricAlerts"
STATUS_TYPE = "Microsoft.Insights/metricAlerts/status"
CRITERIA_TYPES = frozenset(
    {
        "Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria",
        "Microsoft.Azure.Monitor.MultipleResourceMultipleMetricCriteria",
    }
)
DIMENSION_OPERATORS = frozenset({"Include", "Exclude", "StartsWith"})
OPERATORS = frozenset(COMPARE)
AGGREGATIONS = frozenset(STATISTIC)
# Limits this server sets, not facts: the resources one rule watches, its criteria, its action
# groups
# and the dimensions of one criterion (the facts give the metric limits, not these).
MAX_RULE_SCOPES = 100
MAX_CRITERIA = 20
MAX_ACTIONS = 20
MAX_DIMENSIONS = 10


def _dimensions(value: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if len(list_of(value or [], "dimensions")) > MAX_DIMENSIONS:
        raise Problem("invalid", f"A criterion may have at most {MAX_DIMENSIONS} dimensions.")
    for item in list_of(value or [], "dimensions"):
        if not isinstance(item, dict):
            raise Problem("invalid", "Each dimension must be an object.")
        operator = str(item.get("operator", "Include"))
        if operator not in DIMENSION_OPERATORS:
            raise Problem("invalid", "A dimension operator is Include, Exclude or StartsWith.")
        values = list_of(item.get("values") or [], "dimension values")
        if not all(isinstance(entry, str) for entry in values):
            raise Problem("invalid", "Dimension values must be text.")
        found.append(
            {
                "name": text_of(item.get("name"), "dimension name"),
                "operator": operator,
                "values": values,
            }
        )
    return found


def _static(item: Any) -> dict[str, Any]:
    """One static threshold criterion, checked and kept as this server reads it."""
    if not isinstance(item, dict):
        raise Problem("invalid", "Each criterion must be an object.")
    kind = item.get("criterionType")
    if kind == "DynamicThresholdCriterion":
        raise Problem("invalid", "Dynamic thresholds are not run by this server.")
    if kind != "StaticThresholdCriterion":
        raise Problem("invalid", f"The criterion type {kind!r} is not run by this server.")
    operator = item.get("operator")
    if operator not in OPERATORS:
        raise Problem(
            "invalid",
            "The operator must be one of GreaterThan, GreaterThanOrEqual, LessThan, "
            "LessThanOrEqual, Equals.",
        )
    # The namespace is optional in the ARM body; a criterion without one matches any namespace.
    namespace = item.get("metricNamespace") or ""
    if not isinstance(namespace, str):
        raise Problem("invalid", "The metric namespace must be text.")
    threshold = item.get("threshold")
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool):
        raise Problem("invalid", "The threshold must be a number.")
    aggregation = item.get("timeAggregation")
    if aggregation not in AGGREGATIONS:
        raise Problem(
            "invalid", "The time aggregation must be Average, Count, Minimum, Maximum or Total."
        )
    return {
        "name": text_of(item.get("name"), "criterion name"),
        "metric": text_of(item.get("metricName"), "metric name"),
        "namespace": namespace,
        "operator": operator,
        "threshold": float(threshold),
        "timeAggregation": aggregation,
        "dimensions": _dimensions(item.get("dimensions")),
    }


def _criteria(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, dict):
        raise Problem("invalid", "The criteria must be an object.")
    kind = value.get("odata.type")
    if kind not in CRITERIA_TYPES:
        raise Problem("invalid", f"The criteria type {kind!r} is not run by this server.")
    items = list_of(value.get("allOf"), "allOf")
    if not items or len(items) > MAX_CRITERIA:
        raise Problem("invalid", f"The criteria need 1 to {MAX_CRITERIA} items in allOf.")
    return [_static(item) for item in items]


def _seconds(value: Any, what: str) -> int:
    seconds = seconds_of(value, what)
    if not ALERT_MIN <= seconds <= ALERT_MAX:
        raise Problem("invalid", f"The {what} must be 1 minute to 1 day.")
    return seconds


def parse_rule(body: Mapping[str, Any]) -> tuple[dict[str, Any], int, list[str]]:
    """The rule a body makes: the checked rule, the evaluation period in seconds, and the IDs of the
    action groups it names. Refused with a plain reason when something is missing or wrong."""
    props = body.get("properties")
    if not isinstance(props, dict):
        raise Problem("invalid", "The properties object is required.")
    severity = props.get("severity")
    if not isinstance(severity, int) or isinstance(severity, bool) or not 0 <= severity <= 4:
        raise Problem("invalid", "The severity must be a whole number from 0 to 4.")
    enabled = props.get("enabled")
    if not isinstance(enabled, bool):
        raise Problem("invalid", "The enabled flag must be true or false.")
    scopes = list_of(props.get("scopes"), "scopes")
    if (
        not scopes
        or len(scopes) > MAX_RULE_SCOPES
        or not all(
            isinstance(item, str) and item.lower().startswith("/subscriptions/") for item in scopes
        )
    ):
        raise Problem("invalid", "The scopes must be resource IDs, starting with /subscriptions/.")
    period = _seconds(props.get("evaluationFrequency"), "evaluation frequency")
    # The window size is optional in the ARM body; without one, the window is one evaluation period.
    window = (
        _seconds(props["windowSize"], "window size")
        if props.get("windowSize") is not None
        else period
    )
    if window < period:
        raise Problem("invalid", "The window size must be at least the evaluation frequency.")
    actions = list_of(props.get("actions") or [], "actions")
    if len(actions) > MAX_ACTIONS:
        raise Problem("invalid", f"A rule may name at most {MAX_ACTIONS} action groups.")
    action_ids: list[str] = []
    for action in actions:
        if not isinstance(action, dict):
            raise Problem("invalid", "Each action must be an object.")
        action_ids.append(text_of(action.get("actionGroupId"), "action group ID"))
    rule = {
        "enabled": enabled,
        "severity": severity,
        "scopes": [item.lower() for item in scopes],
        "window": window,
        "criteria": _criteria(props.get("criteria")),
    }
    return rule, period, action_ids


def _resource(arm_text: str, name: str, body: Mapping[str, Any]) -> dict[str, Any]:
    """The rule as Azure sends it back."""
    return {
        "id": arm_text,
        "name": name,
        "type": ARM_TYPE,
        "location": body.get("location", "global"),
        "tags": body.get("tags") or {},
        "properties": body.get("properties") or {},
    }


def _names(names: Mapping[str, str]) -> tuple[str, str, str, str]:
    """The subscription, group, rule name and the rule's ID, as the path names them."""
    text = arm_id(names["sub"], names["rg"], "metricAlerts", names["name"])
    return names["sub"], names["rg"], names["name"], text


async def _store(call: Call, text: str, body: Mapping[str, Any], name: str) -> dict[str, Any]:
    """Makes or changes a rule from its body, and its alarm with it. The ARM facts list 200 as the
    answer of a PUT, made or changed, so the rule is sent back with 200."""
    rule, period, action_ids = parse_rule(body)
    actions: list[Action] = await group_actions(call.session, action_ids)
    scope, key = arm_key(text, "metricalerts")
    resource = _resource(text, name, body)
    item = await find_item(call.session, ALARM_KIND, scope, key)
    alarm = await find_alarm(call.session, scope, key)
    settings = {"rule": rule, "period": period, "actions": [action.as_json() for action in actions]}
    if item is None:
        call.session.add(
            CloudMonitorItem(
                cloud=NAME,
                scope=scope,
                kind=ALARM_KIND,
                name=key,
                settings={"id": text, "resource": resource},
            )
        )
        await alarms.make(
            call.session,
            NAME,
            scope,
            key,
            settings_json={"rule": rule, "period": period},
            actions=actions,
            server=call.settings,
            now=call.now,
        )
        return resource
    item.settings = {"id": text, "resource": resource}
    if alarm is None:
        await alarms.make(
            call.session,
            NAME,
            scope,
            key,
            settings_json={"rule": rule, "period": period},
            actions=actions,
            server=call.settings,
            now=call.now,
        )
    else:
        alarms.check_actions(NAME, actions, call.settings)
        alarm.settings = settings
        alarm.evaluate_at = call.now
    return resource


async def get(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    _, _, name, text = _names(names)
    allow(caller, text.lower())
    scope, key = arm_key(text, "metricalerts")
    item = await find_item(call.session, ALARM_KIND, scope, key)
    if item is None:
        raise Problem("missing", "The metric alert rule does not exist.")
    return item.settings["resource"]


async def put(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> Reply:
    _, _, name, text = _names(names)
    allow(caller, text.lower())
    resource = await _store(call, text, object_body(call.request), name)
    return Reply(200, body=resource)


async def patch(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> Reply:
    """Changes the properties a patch names, and keeps the rest of the rule."""
    _, _, name, text = _names(names)
    allow(caller, text.lower())
    scope, key = arm_key(text, "metricalerts")
    item = await find_item(call.session, ALARM_KIND, scope, key)
    if item is None:
        raise Problem("missing", "The metric alert rule does not exist.")
    patch_body = object_body(call.request)
    current = dict(item.settings["resource"])
    merged = {
        "location": current.get("location"),
        "tags": patch_body.get("tags", current.get("tags")),
        "properties": {**current.get("properties", {}), **(patch_body.get("properties") or {})},
    }
    resource = await _store(call, text, merged, name)
    return Reply(200, body=resource)


async def delete(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> Reply:
    _, _, _, text = _names(names)
    allow(caller, text.lower())
    scope, key = arm_key(text, "metricalerts")
    item = await find_item(call.session, ALARM_KIND, scope, key)
    if item is None:
        raise Problem("missing", "The metric alert rule does not exist.")
    await call.session.delete(item)
    alarm = await find_alarm(call.session, scope, key)
    if alarm is not None:
        await call.session.delete(alarm)
    return Reply(200)


async def list_in_subscription(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    return await list_items(
        call, caller, ALARM_KIND, f"/subscriptions/{names['sub'].lower()}", exact=False
    )


async def list_in_group(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    scope = f"/subscriptions/{names['sub'].lower()}/resourcegroups/{names['rg'].lower()}"
    return await list_items(call, caller, ALARM_KIND, scope, exact=True)


def _status_of(text: str, resource_id: str, alarm: CloudAlarm | None) -> dict[str, Any]:
    """One status for one monitored resource: Fired while the alarm is in alarm, else Resolved."""
    state = alarm.state if alarm is not None else "OK"
    short = resource_id.rstrip("/").rsplit("/", 1)[-1]
    return {
        "name": short,
        "type": STATUS_TYPE,
        "id": f"{text}/status/{short}",
        "properties": {
            "monitorCondition": "Fired" if state == "ALARM" else "Resolved",
            "monitoredObjectList": [{"id": resource_id}],
            "lastUpdatedDateTime": stamp(alarm.changed_at) if alarm is not None else None,
            "reason": alarm.reason if alarm is not None else "",
        },
    }


async def _statuses(call: Call, caller: Caller, names: Mapping[str, str]) -> list[dict[str, Any]]:
    _, _, name, text = _names(names)
    allow(caller, text.lower())
    scope, key = arm_key(text, "metricalerts")
    item = await find_item(call.session, ALARM_KIND, scope, key)
    if item is None:
        raise Problem("missing", "The metric alert rule does not exist.")
    alarm = await find_alarm(call.session, scope, key)
    rule = alarm.settings.get("rule", {}) if alarm is not None else {}
    scopes = rule.get("scopes") or item.settings["resource"]["properties"].get("scopes") or []
    return [_status_of(text, resource_id, alarm) for resource_id in scopes]


async def status_list(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    return {"value": await _statuses(call, caller, names)}


async def status_one(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    wanted = names["statusName"]
    for status in await _statuses(call, caller, names):
        if status["name"] == wanted:
            return status
    raise Problem("missing", "The status does not exist.")
