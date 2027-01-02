"""CloudWatch alarms: metric alarms (one statistic over a window, against a threshold), composite
alarms (a rule over other alarms' states), their history, and the evaluation step.

The base keeps one action list per alarm and sends it on every change of state. AWS has one list
for each state (ALARM, OK, INSUFFICIENT_DATA). So `evaluate` puts the list of the state the alarm
moves to into `settings["actions"]` just before the base records the change. Only SNS topics are
actions; any other target needs another AWS service and is refused when the alarm is made.
"""

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import asc, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor import alarms, metrics
from app.cloud.monitor.alarms import Action, Judgement, Missing, State
from app.cloud.monitor.amazon_base import Ctx, Handler, tags_from_list
from app.cloud.monitor.amazon_metrics import metric_ids, moment_of, parse_dimensions
from app.cloud.monitor.amazon_ops import finite
from app.cloud.monitor.amazon_rules import parse_rule, truth
from app.cloud.monitor.amazon_store import names_of
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.config import Settings
from app.models import CloudAlarm, CloudAlarmHistory

NAME = "amazon"
STATE_NAMES = {"ALARM": State.ALARM, "OK": State.OK, "INSUFFICIENT_DATA": State.INSUFFICIENT_DATA}
OPERATORS = {
    "GreaterThanOrEqualToThreshold": lambda v, t: v >= t,
    "GreaterThanThreshold": lambda v, t: v > t,
    "LessThanThreshold": lambda v, t: v < t,
    "LessThanOrEqualToThreshold": lambda v, t: v <= t,
}
MISSING = {
    "missing": Missing.MISSING,
    "breaching": Missing.BREACHING,
    "notBreaching": Missing.NOT_BREACHING,
    "ignore": Missing.IGNORE,
}
ACTION_LIMIT = 5
PERIODS = (10, 20, 30)
# Our limits, not AWS's: the periods one alarm looks back over at each step, and the alarms one
# describe reads from the table in one query.
MAX_EVALUATION_PERIODS = 1440
DESCRIBE_LIMIT = 1000
# The most records one answer of a list holds, as AWS sets it.
MAX_RECORDS = 100
NOT_BUILT = "This call is not built on this server."
ANOTHER = "This call needs another AWS service, which this server does not have."


def _period_ok(value: int) -> bool:
    return value in PERIODS or (value >= 60 and value % 60 == 0)


def _arns(raw: Any, name: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > ACTION_LIMIT:
        raise Problem("invalid", f"{name} holds at most {ACTION_LIMIT} actions.")
    for arn in raw:
        if not isinstance(arn, str) or not arn.startswith("arn:aws:sns:"):
            raise Problem(
                "invalid",
                "An action is an SNS topic ARN; other services are not built on this server.",
            )
    return list(raw)


def _secs(moment: datetime) -> float:
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


def _limit(body: dict[str, Any], default: int) -> int:
    """MaxRecords: at least 1 and at most MAX_RECORDS records in one answer."""
    value = int(body.get("MaxRecords", default))
    if not 1 <= value <= MAX_RECORDS:
        raise Problem("invalid", f"MaxRecords is 1 to {MAX_RECORDS}.")
    return value


def _dimension_list(dims: dict[str, str]) -> list[dict[str, str]]:
    return [{"Name": k, "Value": v} for k, v in sorted(dims.items())]


def _actions(ctx: Ctx, body: dict[str, Any]) -> dict[str, list[str]]:
    """The SNS topics of each state. Refuses an action this server cannot send."""
    by_state = {
        "ALARM": _arns(body.get("AlarmActions"), "AlarmActions"),
        "OK": _arns(body.get("OKActions"), "OKActions"),
        "INSUFFICIENT_DATA": _arns(body.get("InsufficientDataActions"), "InsufficientDataActions"),
    }
    unique = sorted({arn for arns in by_state.values() for arn in arns})
    alarms.check_actions(NAME, [Action("topic", arn) for arn in unique], ctx.call.settings)
    return by_state


def _view(alarm: CloudAlarm, ctx: Ctx) -> dict[str, Any]:
    s = alarm.settings
    by_state = s.get("actions_by_state", {})
    base = {
        "AlarmName": alarm.name,
        "AlarmArn": ctx.arn("alarm:", alarm.name),
        "AlarmDescription": s.get("description", ""),
        "ActionsEnabled": bool(s.get("actions_enabled", True)),
        "OKActions": by_state.get("OK", []),
        "AlarmActions": by_state.get("ALARM", []),
        "InsufficientDataActions": by_state.get("INSUFFICIENT_DATA", []),
        "StateValue": alarm.state,
        "StateReason": alarm.reason,
        "StateUpdatedTimestamp": _secs(alarm.changed_at),
        "AlarmConfigurationUpdatedTimestamp": _secs(alarm.updated_at),
    }
    if s.get("kind") == "composite":
        base.update({"AlarmRule": s["rule"], "ActionsSuppressor": s.get("suppressor", "")})
        return base
    base.update(
        {
            "MetricName": s["metric"],
            "Namespace": s["namespace"],
            "Statistic": s["statistic"],
            "Dimensions": s.get("dimensions", []),
            "Period": s["period_seconds"],
            "Unit": s.get("unit", "None"),
            "EvaluationPeriods": s["evaluation_periods"],
            "DatapointsToAlarm": s["datapoints"],
            "Threshold": s["threshold"],
            "ComparisonOperator": s["operator"],
            "TreatMissingData": s["missing"],
        }
    )
    return base


def _actions_for(settings: dict[str, Any], state: str) -> list[Action]:
    if not settings.get("actions_enabled", True):
        return []
    return [Action("topic", arn) for arn in settings.get("actions_by_state", {}).get(state, [])]


async def _find(ctx: Ctx, name: str) -> CloudAlarm:
    ctx.allow(name)
    found = await _find_row(ctx.session, name, ctx.region)
    if found is None:
        raise Problem("missing", "The alarm does not exist.")
    return found


async def _find_row(session: AsyncSession, name: str, scope: str) -> CloudAlarm | None:
    statement = select(CloudAlarm).where(
        CloudAlarm.cloud == NAME, CloudAlarm.scope == scope, CloudAlarm.name == name
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def put_metric_alarm(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    name = body["AlarmName"]
    ctx.allow(name)
    if body.get("Metrics"):
        raise Problem("invalid", "Metric math alarms are not built on this server.")
    if body.get("EvaluationCriteria"):
        raise Problem("invalid", "PromQL alarms are not built on this server.")
    for member in (
        "MetricName",
        "Namespace",
        "Period",
        "EvaluationPeriods",
        "Threshold",
        "ComparisonOperator",
    ):
        if body.get(member) in (None, ""):
            raise Problem("invalid", f"The member {member} is required.")
    ctx.allow(body["Namespace"])
    if not body.get("Statistic") and not body.get("ExtendedStatistic"):
        raise Problem("invalid", "Give a Statistic or an ExtendedStatistic.")
    metrics.parse_statistic(body.get("Statistic") or body["ExtendedStatistic"])
    period = int(body["Period"])
    raw_interval = body.get("EvaluationInterval")
    interval = period if raw_interval is None else int(raw_interval)
    if not _period_ok(period) or not _period_ok(interval):
        raise Problem("invalid", "A period is 10, 20, 30, or a multiple of 60 seconds.")
    periods = int(body["EvaluationPeriods"])
    if not 1 <= periods <= MAX_EVALUATION_PERIODS:
        raise Problem("invalid", f"EvaluationPeriods is 1 to {MAX_EVALUATION_PERIODS}.")
    raw_datapoints = body.get("DatapointsToAlarm")
    datapoints = periods if raw_datapoints is None else int(raw_datapoints)
    if not 1 <= datapoints <= periods:
        raise Problem("invalid", "DatapointsToAlarm is from 1 to EvaluationPeriods.")
    operator = body["ComparisonOperator"]
    if operator not in OPERATORS:
        raise Problem("invalid", "The comparison is not built on this server.")
    missing = body.get("TreatMissingData", "missing")
    if missing not in MISSING:
        raise Problem("invalid", "TreatMissingData is missing, breaching, notBreaching or ignore.")
    by_state = _actions(ctx, body)
    settings = {
        "kind": "metric",
        "description": body.get("AlarmDescription", ""),
        "actions_enabled": bool(body.get("ActionsEnabled", True)),
        "actions_by_state": by_state,
        "metric": body["MetricName"],
        "namespace": body["Namespace"],
        "statistic": body.get("Statistic") or body["ExtendedStatistic"],
        "dimensions": _dimension_list(parse_dimensions(body.get("Dimensions"))),
        "unit": str(body.get("Unit", "None")),
        "period_seconds": period,
        "period": interval,
        "evaluation_periods": periods,
        "datapoints": datapoints,
        "threshold": finite(body["Threshold"]),
        "operator": operator,
        "missing": missing,
        "tags": tags_from_list(body.get("Tags")),
    }
    await _upsert(ctx, name, settings)
    return {}


async def _upsert(ctx: Ctx, name: str, settings: dict[str, Any]) -> None:
    existing = await _find_row(ctx.session, name, ctx.region)
    if existing is not None and existing.settings.get("kind") != settings["kind"]:
        raise Problem("exists", "An alarm of another kind has this name.")
    if existing is None:
        # The actions of each state are read by `evaluate`; the base's list starts empty.
        await alarms.make(
            ctx.session,
            NAME,
            ctx.region,
            name,
            settings_json={**settings, "actions": []},
            actions=[],
            server=ctx.call.settings,
            now=ctx.now,
        )
        return
    existing.settings = {**settings, "actions": existing.settings.get("actions", [])}
    existing.evaluate_at = ctx.now
    existing.updated_at = ctx.now
    await ctx.session.flush()


async def put_composite_alarm(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    name = body["AlarmName"]
    ctx.allow(name)
    tree, refs = parse_rule(body["AlarmRule"])
    for ref in refs:
        ctx.allow(ref)
        if await _find_row(ctx.session, ref, ctx.region) is None:
            raise Problem("missing", f"The alarm {ref} named in the rule does not exist.")
    by_state = _actions(ctx, body)
    settings = {
        "kind": "composite",
        "rule": body["AlarmRule"],
        "refs": refs,
        "tree": tree,
        "description": body.get("AlarmDescription", ""),
        "actions_enabled": bool(body.get("ActionsEnabled", True)),
        "actions_by_state": by_state,
        "suppressor": body.get("ActionsSuppressor", ""),
        "period_seconds": 60,
        "period": 60,
        "tags": tags_from_list(body.get("Tags")),
    }
    await _upsert(ctx, name, settings)
    return {}


async def _composite(session: AsyncSession, alarm: CloudAlarm, now: datetime) -> Judgement:
    states: dict[str, str] = {}
    for ref in alarm.settings["refs"]:
        other = await _find_row(session, ref, alarm.scope)
        states[ref] = other.state if other is not None else "INSUFFICIENT_DATA"
    if states and all(state == "INSUFFICIENT_DATA" for state in states.values()):
        return Judgement(State.INSUFFICIENT_DATA, "Every alarm the rule names has no data.")
    result = truth(alarm.settings["tree"], states)
    state = State.ALARM if result else State.OK
    return Judgement(state, "The alarm rule is true." if result else "The alarm rule is false.")


async def evaluate(session: AsyncSession, alarm: CloudAlarm, now: datetime) -> Judgement:
    """One step of the loop for an alarm. Sets the actions of the state it moves to, then the base
    records the change and sends them."""
    settings = alarm.settings
    if settings.get("kind") == "composite":
        judgement = await _composite(session, alarm, now)
    else:
        judgement = await _metric(session, alarm, now)
    if judgement.state is not None:
        alarm.settings = {
            **settings,
            "actions": [a.as_json() for a in _actions_for(settings, str(judgement.state))],
        }
    return judgement


async def _metric(session: AsyncSession, alarm: CloudAlarm, now: datetime) -> Judgement:
    s = alarm.settings
    dims = {d["Name"]: d["Value"] for d in s["dimensions"]}
    ids = await metric_ids(session, alarm.scope, s["namespace"], s["metric"], dims)
    stat = metrics.parse_statistic(s["statistic"])
    window = await alarms.window_values(
        session,
        ids,
        stat,
        period=int(s["period_seconds"]),
        end=now,
        count=int(s["evaluation_periods"]),
        budget=Budget(),
    )
    threshold, compare = float(s["threshold"]), OPERATORS[s["operator"]]
    return alarms.judge(
        window,
        lambda value: compare(value, threshold),
        need=int(s["datapoints"]),
        missing=MISSING[s["missing"]],
    )


async def publish(
    session: AsyncSession, target: str, body: bytes, now: datetime, settings: Settings
) -> None:
    """Puts an alarm's message in every subscription of one of our SNS topics."""
    # Imported here, so that loading the monitor does not load the topics part.
    from app.cloud.call import Call, Refused, Request
    from app.cloud.topics import amazon_publish
    from app.cloud.topics.amazon_common import Ask

    request = Request(method="POST", raw_path="/", query="", headers={}, body=b"", request_id="")
    call = Call(request, session, settings, now)
    try:
        await amazon_publish.publish(
            Ask(call, None, {"TopicArn": target, "Message": body.decode("utf-8")})
        )
    except Refused as refused:
        # A topic that was deleted is refused here, and the base keeps the change with it failed.
        raise Problem("invalid", refused.message) from None


async def _own_alarms(
    ctx: Ctx,
    statement: Any,
    *,
    names: Any = None,
    prefix: str = "",
    after: str = "",
    state: str = "",
) -> list[CloudAlarm]:
    """The alarms of the statement that the key may use, read in the query and cut at the limit. The
    names, the prefix, the name after a page token and the state are put in the query as well."""
    if ctx.caller.monitor_prefix is None:
        return []
    statement = statement.where(
        CloudAlarm.name.startswith(ctx.caller.monitor_prefix, autoescape=True)
    )
    if prefix:
        statement = statement.where(CloudAlarm.name.startswith(prefix, autoescape=True))
    if after:
        statement = statement.where(CloudAlarm.name > after)
    if names:
        statement = statement.where(CloudAlarm.name.in_([str(name) for name in names]))
    if state:
        statement = statement.where(CloudAlarm.state == state)
    rows = (await ctx.session.execute(statement.limit(DESCRIBE_LIMIT))).scalars().all()
    return list(rows)


async def _named_alarm(ctx: Ctx, name: str) -> CloudAlarm | None:
    ctx.allow(name)
    return await _find_row(ctx.session, name, ctx.region)


async def describe(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    names = names_of(body["AlarmNames"]) if body.get("AlarmNames") else []
    prefix = str(body.get("AlarmNamePrefix") or "")
    types = body.get("AlarmTypes") or ["MetricAlarm"]
    state_filter = str(body.get("StateValue") or "")
    action_prefix = str(body.get("ActionPrefix") or "")
    limit = _limit(body, 50)
    after = str(body.get("NextToken") or "")
    # The alarms a parent names as its children, or the composites that name the given alarm.
    children = str(body.get("ChildrenOfAlarmName") or "")
    parents = str(body.get("ParentsOfAlarmName") or "")
    child_names: set[str] = set()
    if children:
        parent = await _named_alarm(ctx, children)
        if parent is not None and parent.settings.get("kind") == "composite":
            child_names = set(parent.settings.get("refs", []))
    if parents:
        ctx.allow(parents)
    statement = (
        select(CloudAlarm)
        .where(CloudAlarm.cloud == NAME, CloudAlarm.scope == ctx.region)
        .order_by(CloudAlarm.name)
    )
    found = await _own_alarms(
        ctx, statement, names=names, prefix=prefix, after=after, state=state_filter
    )
    matched: list[tuple[CloudAlarm, dict[str, Any]]] = []
    for alarm in found:
        composite = alarm.settings.get("kind") == "composite"
        if children and alarm.name not in child_names:
            continue
        if parents and (not composite or parents not in alarm.settings.get("refs", [])):
            continue
        if "CompositeAlarm" not in types if composite else "MetricAlarm" not in types:
            continue
        view = _view(alarm, ctx)
        if action_prefix and not any(
            a.startswith(action_prefix)
            for a in view["AlarmActions"] + view["OKActions"] + view["InsufficientDataActions"]
        ):
            continue
        matched.append((alarm, view))
    page = matched[:limit]
    out: dict[str, Any] = {
        "MetricAlarms": [view for alarm, view in page if alarm.settings.get("kind") != "composite"],
        "CompositeAlarms": [
            view for alarm, view in page if alarm.settings.get("kind") == "composite"
        ],
        "LogAlarms": [],
    }
    if len(matched) > limit or len(found) >= DESCRIBE_LIMIT:
        out["NextToken"] = page[-1][0].name if page else found[-1].name
    return out


async def describe_for_metric(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    wanted = parse_dimensions(body.get("Dimensions"))
    out = []
    statement = select(CloudAlarm).where(CloudAlarm.cloud == NAME, CloudAlarm.scope == ctx.region)
    for alarm in await _own_alarms(ctx, statement):
        s = alarm.settings
        if s.get("kind") != "metric":
            continue
        dims = {d["Name"]: d["Value"] for d in s["dimensions"]}
        if (
            s["metric"] != body["MetricName"]
            or s["namespace"] != body["Namespace"]
            or dims != wanted
        ):
            continue
        if body.get("Statistic") and s["statistic"] != body["Statistic"]:
            continue
        if body.get("ExtendedStatistic") and s["statistic"] != body["ExtendedStatistic"]:
            continue
        if body.get("Period") is not None and s["period_seconds"] != int(body["Period"]):
            continue
        if body.get("Unit") and s["unit"] != body["Unit"]:
            continue
        out.append(_view(alarm, ctx))
    return {"MetricAlarms": out}


async def delete_alarms(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    for name in names_of(body["AlarmNames"]):
        ctx.allow(name)
        alarm = await _find_row(ctx.session, name, ctx.region)
        if alarm is not None:
            await ctx.session.delete(alarm)
    await ctx.session.flush()
    return {}


async def _set_actions(ctx: Ctx, body: dict[str, Any], enabled: bool) -> dict[str, Any]:
    for name in names_of(body["AlarmNames"]):
        alarm = await _find(ctx, name)
        alarm.settings = {**alarm.settings, "actions_enabled": enabled}
        await ctx.session.flush()
    return {}


async def enable_actions(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    return await _set_actions(ctx, body, True)


async def disable_actions(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    return await _set_actions(ctx, body, False)


async def set_state(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    alarm = await _find(ctx, body["AlarmName"])
    target = body["StateValue"]
    alarm.settings = {
        **alarm.settings,
        "actions": [a.as_json() for a in _actions_for(alarm.settings, target)],
    }
    await alarms.record_change(
        ctx.session,
        alarm,
        Judgement(STATE_NAMES[target], body["StateReason"]),
        ctx.now,
        ctx.call.settings,
    )
    return {}


async def history(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    alarm = await _find(ctx, body["AlarmName"])
    if body.get("HistoryItemType") not in (None, "StateUpdate"):
        return {"AlarmHistoryItems": []}
    start = moment_of(body["StartDate"]) if body.get("StartDate") is not None else None
    end = moment_of(body["EndDate"]) if body.get("EndDate") is not None else None
    newest = body.get("ScanBy", "TimestampDescending") == "TimestampDescending"
    order = desc if newest else asc
    statement = select(CloudAlarmHistory).where(CloudAlarmHistory.alarm_id == alarm.id)
    if start is not None:
        statement = statement.where(CloudAlarmHistory.at >= start)
    if end is not None:
        statement = statement.where(CloudAlarmHistory.at < end)
    statement = statement.order_by(order(CloudAlarmHistory.at), order(CloudAlarmHistory.id)).limit(
        _limit(body, 50)
    )
    rows = (await ctx.session.execute(statement)).scalars().all()
    return {"AlarmHistoryItems": [_history_view(alarm, row) for row in rows]}


def _history_view(alarm: CloudAlarm, row: CloudAlarmHistory) -> dict[str, Any]:
    return {
        "AlarmName": alarm.name,
        "AlarmType": "CompositeAlarm"
        if alarm.settings.get("kind") == "composite"
        else "MetricAlarm",
        "Timestamp": _secs(row.at),
        "HistoryItemType": "StateUpdate",
        "HistorySummary": f"Alarm updated from {row.from_state} to {row.to_state}",
        "HistoryData": json.dumps({"oldState": row.from_state, "newState": row.to_state}),
    }


async def contributors(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    await _find(ctx, body["AlarmName"])
    return {"AlarmContributors": []}


async def put_log_alarm(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    raise Problem("invalid", NOT_BUILT)


HANDLERS: dict[str, Handler] = {
    "PutMetricAlarm": put_metric_alarm,
    "PutCompositeAlarm": put_composite_alarm,
    "PutLogAlarm": put_log_alarm,
    "DescribeAlarms": describe,
    "DescribeAlarmsForMetric": describe_for_metric,
    "DeleteAlarms": delete_alarms,
    "EnableAlarmActions": enable_actions,
    "DisableAlarmActions": disable_actions,
    "SetAlarmState": set_state,
    "DescribeAlarmHistory": history,
    "DescribeAlarmContributors": contributors,
}
