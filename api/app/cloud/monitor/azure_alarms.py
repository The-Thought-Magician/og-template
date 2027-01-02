"""Metric alerts at evaluation time: each criterion's state over the window, the rule's "all
criteria"
test for each resource, and the actions its action groups send.

A static criterion reads the points of its metric on each of the rule's resources, keeps the series
whose dimensions the criterion names, and aggregates them over the window (the rule's window size,
counted back from now). The criterion breaches when that value compares with its threshold. A
resource breaches when every criterion does, and the rule is in alarm when any resource does. A
window with no points keeps the state (not confirmed, see the docs).
"""

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor import alarms, metrics
from app.cloud.monitor.alarms import Action, Judgement, Missing, State
from app.cloud.monitor.azure_common import NAME, arm_key, find_item
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import LIST_LIMIT, Problem
from app.models import CloudAlarm, CloudMetric

ALARM_KIND = "metric_alert"
GROUP_KIND = "action_group"
COMPARE = {
    "GreaterThan": lambda value, limit: value > limit,
    "GreaterThanOrEqual": lambda value, limit: value >= limit,
    "LessThan": lambda value, limit: value < limit,
    "LessThanOrEqual": lambda value, limit: value <= limit,
    "Equals": lambda value, limit: value == limit,
}
# The time aggregation of a criterion, and the statistic it reads.
STATISTIC = {
    "Average": "Average",
    "Count": "SampleCount",
    "Minimum": "Minimum",
    "Maximum": "Maximum",
    "Total": "Sum",
}
# The receivers of an action group, as the kind of action each one needs. A kind this server has no
# service for is refused when the alert is made, by the base.
RECEIVER_KINDS = {
    "smsReceivers": "sms",
    "voiceReceivers": "voice",
    "itsmReceivers": "itsm",
    "azureAppPushReceivers": "apppush",
    "automationRunbookReceivers": "runbook",
    "logicAppReceivers": "logicapp",
    "azureFunctionReceivers": "function",
    "armRoleReceivers": "armrole",
    "eventHubReceivers": "eventhub",
}


def _dimension_ok(labels: Mapping[str, str], dimension: Mapping[str, Any]) -> bool:
    """One dimension filter: Include (values, or * for any present value), Exclude, or
    StartsWith."""
    name = str(dimension.get("name", ""))
    operator = str(dimension.get("operator", "Include"))
    values = [str(value) for value in dimension.get("values") or []]
    present = labels.get(name)
    if operator == "Exclude":
        return present is None or present not in values
    if operator == "StartsWith":
        return present is not None and any(present.startswith(value) for value in values)
    if "*" in values:
        return present is not None
    return present is not None and present in values


def labels_pass(labels: Mapping[str, str], dimensions: Sequence[Mapping[str, Any]]) -> bool:
    """Whether a series' labels pass every dimension filter of a criterion."""
    return all(_dimension_ok(labels, dimension) for dimension in dimensions)


async def _series(
    session: AsyncSession, scope: str, criterion: Mapping[str, Any]
) -> list[CloudMetric]:
    """The metrics of a resource with the criterion's namespace and name, and passing its
    dimensions."""
    conditions = [
        CloudMetric.cloud == NAME,
        CloudMetric.scope == scope,
        CloudMetric.name == criterion["metric"],
    ]
    # A criterion with no namespace matches the metric in any namespace.
    if criterion["namespace"]:
        conditions.append(CloudMetric.namespace == criterion["namespace"])
    found = (
        (await session.execute(select(CloudMetric).where(*conditions).limit(LIST_LIMIT)))
        .scalars()
        .all()
    )
    return [
        metric
        for metric in found
        if labels_pass(metric.labels or {}, criterion.get("dimensions") or [])
    ]


async def _criterion(
    session: AsyncSession,
    scope: str,
    criterion: Mapping[str, Any],
    window: int,
    now: Any,
    budget: Budget,
) -> Judgement:
    """The state of one criterion on one resource, over the last window."""
    found = await _series(session, scope, criterion)
    compare = COMPARE[str(criterion["operator"])]
    threshold = float(criterion["threshold"])
    values: list[float | None] = [None]
    if found:
        statistic = metrics.Statistic(STATISTIC[str(criterion["timeAggregation"])])
        values = await alarms.window_values(
            session,
            [metric.id for metric in found],
            statistic,
            period=window,
            end=now,
            count=1,
            budget=budget,
        )
    return alarms.judge(
        values, lambda value: compare(value, threshold), need=1, missing=Missing.IGNORE
    )


async def evaluate(session: AsyncSession, alarm: CloudAlarm, now: Any) -> Judgement:
    """The state of one metric alert at `now`."""
    rule = alarm.settings.get("rule") or {}
    if not rule.get("enabled", True):
        return Judgement(None, "The alert rule is disabled, so the state is kept.")
    window = int(rule["window"])
    budget = Budget()
    in_alarm: list[str] = []
    judged: list[str] = []
    for scope in rule["scopes"]:
        parts = [
            await _criterion(session, scope, criterion, window, now, budget)
            for criterion in rule["criteria"]
        ]
        if all(part.state is None for part in parts):
            continue
        judged.append(scope)
        if all(part.state == State.ALARM for part in parts):
            in_alarm.append(scope)
    if not judged:
        return Judgement(None, "No resource has data in the window, so the state is kept.")
    if in_alarm:
        return Judgement(
            State.ALARM, f"{len(in_alarm)} of {len(judged)} resources breach every criterion."
        )
    return Judgement(State.OK, f"No resource breaches every criterion; {len(judged)} were judged.")


def actions_of(properties: Sequence[Mapping[str, Any]]) -> list[Action]:
    """The actions of action groups, as the base sends them. A web address is a push, an email is an
    email, and a receiver of another kind becomes an action the base refuses when the alert is
    made."""
    actions: list[Action] = []
    for group in properties:
        if not group.get("enabled", True):
            continue
        for receiver in group.get("webhookReceivers") or []:
            if _enabled(receiver):
                actions.append(Action("push", str(receiver.get("serviceUri", ""))))
        for receiver in group.get("emailReceivers") or []:
            if _enabled(receiver):
                actions.append(Action("email", str(receiver.get("emailAddress", ""))))
        for key, kind in RECEIVER_KINDS.items():
            for receiver in group.get(key) or []:
                if _enabled(receiver):
                    actions.append(Action(kind, str(receiver.get("name", key))))
    return actions


def _enabled(receiver: Mapping[str, Any]) -> bool:
    return str(receiver.get("status", "Enabled")).lower() != "disabled"


async def group_actions(session: AsyncSession, arm_ids: Sequence[str]) -> list[Action]:
    """The actions of the action groups an alert names. A group that is not stored is refused."""
    properties: list[Mapping[str, Any]] = []
    for arm_id in arm_ids:
        scope, name = arm_key(arm_id, "actiongroups")
        item = await find_item(session, GROUP_KIND, scope, name)
        if item is None:
            raise Problem("invalid", "An action group of the alert does not exist.")
        properties.append(item.settings["resource"]["properties"])
    return actions_of(properties)


async def find_alarm(session: AsyncSession, scope: str, name: str) -> CloudAlarm | None:
    statement = select(CloudAlarm).where(
        CloudAlarm.cloud == NAME, CloudAlarm.scope == scope, CloudAlarm.name == name
    )
    return (await session.execute(statement)).scalar_one_or_none()
