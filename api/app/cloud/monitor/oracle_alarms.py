"""Oracle's alarms: their calls, their evaluation, and the publisher to our Notifications topics.

An alarm is a row of the alarm store, named by its OCID, with its view in its settings. Its rules
are the BASE rule and any overrides; each rule has a query, a severity and a pending duration.
A rule is evaluated every minute over the last minutes its pending duration names, and it fires
only when every one of them breaches. Each series (each group of its query) has a state of its own,
kept with the rule, so ListDimensionStates and the status list can show them.

The alarm's own state is the worst of its rules: FIRING when any rule fires, OK when every rule is
OK, and INSUFFICIENT_DATA when none has data. Its destinations are OCIDs of our Notifications
topics, and each change of state goes to them once. A destination that is not one of our topics is
refused when the alarm is made. A suppression keeps the state while it lasts.
"""

import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor import alarms
from app.cloud.monitor import oracle_mql as mql
from app.cloud.monitor import oracle_mql_eval as summary
from app.cloud.monitor.alarms import Action, Judgement, Missing, State
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import LIST_LIMIT, Problem, Reply
from app.cloud.monitor.oracle_base import (
    CLOUD,
    SUPPRESSION,
    allowed,
    duration,
    item_rows,
    moment,
    no_body,
    no_conditions,
    now_text,
    paged,
    required_query,
    visible,
)
from app.cloud.topics.oracle_shape import Req, bounded, dict_of, flag_of, new_id, stamp, text_of
from app.config import Settings
from app.models import CloudAlarm, CloudAlarmHistory, CloudSubscription, CloudTopic

log = logging.getLogger("app.cloud")
SEVERITIES = ("CRITICAL", "ERROR", "WARNING", "INFO")
MESSAGE_FORMATS = ("RAW", "PRETTY_JSON", "ONS_OPTIMIZED")
HISTORY_TYPES = (
    "STATE_HISTORY",
    "STATE_TRANSITION_HISTORY",
    "RULE_HISTORY",
    "RULE_TRANSITION_HISTORY",
)
# Settings the view does not show: the base's action list and period, and the rule states.
INTERNAL = ("actions", "period", "rule_states")
# The evaluation step, in seconds. An alarm query is evaluated at this resolution.
STEP = 60
MAX_RULES = 10
# Oracle's alarm statuses, and the alarm state each one stands for.
STATUS = {State.ALARM: "FIRING", State.OK: "OK", State.INSUFFICIENT_DATA: "OK"}
KEYS: dict[str, Any] = {
    "TIMECREATED": lambda view: view["timeCreated"],
    "DISPLAYNAME": lambda view: view["displayName"],
}


def status_of(state: str) -> str:
    return STATUS[State(state)]


def _required(body: dict[str, Any], current: Mapping[str, Any], name: str) -> str:
    value = text_of(body, name) if name in body else current.get(name)
    if not value:
        raise Problem("invalid", f"{name} is required.")
    return str(value)


def _query_ok(text: str) -> None:
    """An alarm query is metric queries, each with a predicate and a one-minute interval."""
    for leaf in mql.leaves(mql.parse(text)):
        if leaf.predicate is None:
            raise Problem("invalid", "An alarm query needs a comparison, such as > 1.")
        if leaf.interval != STEP:
            raise Problem("invalid", "An alarm query's interval is 1m.")


def _severity(value: object) -> str:
    if value not in SEVERITIES:
        raise Problem("invalid", f"severity must be one of: {', '.join(SEVERITIES)}.")
    return str(value)


def _suppression(raw: object) -> dict[str, str] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise Problem("invalid", "suppression must be an object.")
    start = moment(raw.get("timeSuppressFrom"), "timeSuppressFrom")
    end = moment(raw.get("timeSuppressUntil"), "timeSuppressUntil")
    if end <= start:
        raise Problem("invalid", "timeSuppressUntil must be after timeSuppressFrom.")
    return {
        "description": str(raw.get("description") or ""),
        "timeSuppressFrom": stamp(start),
        "timeSuppressUntil": stamp(end),
    }


def _rule(raw: dict[str, Any], base: Mapping[str, Any]) -> dict[str, Any]:
    name = text_of(raw, "ruleName", required=True) or ""
    if name == "BASE":
        raise Problem("invalid", "The rule name BASE is reserved for the alarm's own rule.")
    query = text_of(raw, "query") or base["query"]
    _query_ok(query)
    pending = raw.get("pendingDuration") or base["pendingDuration"]
    if pending:
        duration(pending, "pendingDuration")
    return {
        "ruleName": name,
        "query": query,
        "severity": _severity(raw.get("severity", base["severity"])),
        "body": text_of(raw, "body") or base["body"],
        "pendingDuration": pending,
    }


def _rules(body: Mapping[str, Any], base: Mapping[str, Any]) -> list[dict[str, Any]]:
    overrides = body.get("overrides", [])
    if not isinstance(overrides, list) or len(overrides) >= MAX_RULES:
        raise Problem("invalid", f"overrides is a list of up to {MAX_RULES - 1} rules.")
    rules = [dict(base)]
    names = {"BASE"}
    for raw in overrides:
        if not isinstance(raw, dict):
            raise Problem("invalid", "Each override must be an object.")
        rule = _rule(raw, base)
        if rule["ruleName"] in names:
            raise Problem("exists", "Each rule name is used once.")
        names.add(rule["ruleName"])
        rules.append(rule)
    return rules


def _view(body: dict[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    """The alarm's view from a body, over its current view when it has one. Checks every field."""
    pending = (
        body["pendingDuration"] if "pendingDuration" in body else current.get("pendingDuration")
    )
    if pending:
        duration(pending, "pendingDuration")
    query = _required(body, current, "query")
    _query_ok(query)
    base = {
        "ruleName": "BASE",
        "query": query,
        "severity": _severity(body.get("severity", current.get("severity"))),
        "body": text_of(body, "body") if "body" in body else current.get("body", ""),
        "pendingDuration": pending,
    }
    destinations = body["destinations"] if "destinations" in body else current.get("destinations")
    if (
        not isinstance(destinations, list)
        or not destinations
        or not all(isinstance(item, str) and item for item in destinations)
    ):
        raise Problem("invalid", "destinations is a list of topic OCIDs, with at least one.")
    freeform = (
        dict_of(body, "freeformTags") if "freeformTags" in body else current.get("freeformTags", {})
    )
    defined = (
        dict_of(body, "definedTags") if "definedTags" in body else current.get("definedTags", {})
    )
    # Without an `overrides` in the body, the current overrides are kept, and BASE follows the new
    # query.
    if "overrides" in body:
        extra: Any = body["overrides"]
    else:
        extra = [rule for rule in current.get("rules", []) if rule["ruleName"] != "BASE"]
    return {
        "displayName": _required(body, current, "displayName"),
        "compartmentId": _required(body, current, "compartmentId"),
        "metricCompartmentId": _required(body, current, "metricCompartmentId"),
        "metricCompartmentIdInSubtree": flag_of(
            body, "metricCompartmentIdInSubtree", current.get("metricCompartmentIdInSubtree", False)
        ),
        "namespace": _required(body, current, "namespace"),
        "resourceGroup": body.get("resourceGroup")
        if "resourceGroup" in body
        else current.get("resourceGroup"),
        "query": query,
        "rules": _rules({"overrides": extra}, base),
        "severity": base["severity"],
        "body": base["body"],
        "pendingDuration": pending,
        "isEnabled": flag_of(body, "isEnabled", current.get("isEnabled", True)),
        "destinations": destinations,
        "messageFormat": body.get("messageFormat", current.get("messageFormat", "RAW")),
        "suppression": _suppression(body["suppression"])
        if "suppression" in body
        else current.get("suppression"),
        "isNotificationsPerMetricDimensionEnabled": flag_of(
            body,
            "isNotificationsPerMetricDimensionEnabled",
            current.get("isNotificationsPerMetricDimensionEnabled", False),
        ),
        "freeformTags": freeform,
        "definedTags": defined,
    }


def _checked(view: dict[str, Any]) -> None:
    if view["messageFormat"] not in MESSAGE_FORMATS:
        raise Problem("invalid", f"messageFormat is one of: {', '.join(MESSAGE_FORMATS)}.")


async def _check_destinations(req: Req, destinations: list[str]) -> list[Action]:
    """Each destination must be one of this tenancy's topics that the key may use. A destination
    named twice is one action: otherwise each change of state would be sent twice."""
    actions: list[Action] = []
    for target in dict.fromkeys(destinations):
        found = (
            await req.session.execute(
                select(CloudTopic).where(
                    CloudTopic.cloud == CLOUD,
                    CloudTopic.scope == req.scope,
                    CloudTopic.settings["ocid"].astext == target,
                )
            )
        ).scalar_one_or_none()
        if found is None or not req.caller.may_use_queue(found.name):
            raise Problem("missing", "An alarm destination is not one of our Notifications topics.")
        actions.append(Action("topic", target))
    return actions


async def row_of(req: Req, ocid: str) -> CloudAlarm:
    statement = select(CloudAlarm).where(
        CloudAlarm.cloud == CLOUD, CloudAlarm.scope == req.scope, CloudAlarm.name == ocid
    )
    row = (await req.session.execute(statement)).scalar_one_or_none()
    if row is None:
        raise Problem("missing", "The alarm does not exist, or you cannot use it.")
    allowed(req, str(row.settings.get("displayName", "")))
    return row


def public_of(row: CloudAlarm) -> dict[str, Any]:
    view = {key: value for key, value in row.settings.items() if key not in INTERNAL}
    return {**view, "id": row.name, "lifecycleState": "ACTIVE"}


def _suppressed(view: Mapping[str, Any], now: datetime) -> bool:
    window = view.get("suppression")
    if not isinstance(window, dict):
        return False
    start = datetime.fromisoformat(str(window["timeSuppressFrom"]))
    end = datetime.fromisoformat(str(window["timeSuppressUntil"]))
    return start <= now < end


async def _suppressed_by_item(session: AsyncSession, scope: str, ocid: str, now: datetime) -> bool:
    """A suppression item that names this alarm and covers now."""
    for row in await item_rows(session, scope, SUPPRESSION):
        if row.settings.get("alarmId") != ocid:
            continue
        start = datetime.fromisoformat(str(row.settings["timeSuppressFrom"]))
        end = datetime.fromisoformat(str(row.settings["timeSuppressUntil"]))
        if start <= now < end:
            return True
    return False


# Calls ---------------------------------------------------------------------------------------


async def create_alarm(req: Req) -> dict[str, Any]:
    view = _view(req.body, {})
    _checked(view)
    allowed(req, view["displayName"])
    actions = await _check_destinations(req, view["destinations"])
    now = now_text(req)
    ocid = new_id("alarm")
    view.update({"id": ocid, "timeCreated": now, "timeUpdated": now, "lifecycleState": "ACTIVE"})
    await alarms.make(
        req.session,
        CLOUD,
        req.scope,
        ocid,
        settings_json={**view, "period": STEP, "rule_states": {}},
        actions=actions,
        server=req.call.settings,
        now=req.now,
    )
    return view


async def list_alarms(req: Req) -> Reply:
    compartment = required_query(req, "compartmentId")
    statement = (
        select(CloudAlarm)
        .where(CloudAlarm.cloud == CLOUD, CloudAlarm.scope == req.scope)
        .order_by(CloudAlarm.name)
        .limit(LIST_LIMIT)
    )
    views = [public_of(row) for row in (await req.session.execute(statement)).scalars().all()]
    views = [view for view in views if view["compartmentId"] == compartment]
    if "displayName" in req.query:
        views = [view for view in views if view["displayName"] == req.query["displayName"]]
    if "lifecycleState" in req.query:
        views = [view for view in views if view["lifecycleState"] == req.query["lifecycleState"]]
    return paged(req, visible(req, views, lambda view: view["displayName"]), KEYS)


async def get_alarm(req: Req) -> dict[str, Any]:
    return public_of(await row_of(req, req.args["alarmId"]))


async def update_alarm(req: Req) -> dict[str, Any]:
    no_conditions(req)
    row = await row_of(req, req.args["alarmId"])
    current = public_of(row)
    view = _view(req.body, current)
    _checked(view)
    allowed(req, view["displayName"])
    actions = await _check_destinations(req, view["destinations"])
    view.update(
        {
            "id": row.name,
            "timeCreated": current["timeCreated"],
            "timeUpdated": now_text(req),
            "lifecycleState": "ACTIVE",
        }
    )
    row.settings = {**row.settings, **view, "actions": [item.as_json() for item in actions]}
    await req.session.flush()
    return view


async def delete_alarm(req: Req) -> Reply:
    no_conditions(req)
    row = await row_of(req, req.args["alarmId"])
    await req.session.delete(row)
    await req.session.flush()
    return no_body(204)


async def change_alarm_compartment(req: Req) -> Reply:
    no_conditions(req)
    row = await row_of(req, req.args["alarmId"])
    target = text_of(req.body, "compartmentId", required=True) or ""
    row.settings = {**row.settings, "compartmentId": target, "timeUpdated": now_text(req)}
    await req.session.flush()
    return Reply(200)


def _entry(row: CloudAlarmHistory, view: Mapping[str, Any]) -> dict[str, Any]:
    status = status_of(row.to_state)
    return {
        "alarmSummary": str(view.get("alarmSummary", "")),
        "summary": f"The alarm state is {status}",
        "timestamp": stamp(row.at),
        "timestampTriggered": stamp(row.at) if status == "FIRING" else None,
    }


async def alarm_history(req: Req) -> dict[str, Any] | Reply:
    row = await row_of(req, req.args["alarmId"])
    view = public_of(row)
    kind = req.query.get("alarmHistorytype")
    if kind is not None and kind not in HISTORY_TYPES:
        raise Problem("invalid", f"alarmHistorytype is one of: {', '.join(HISTORY_TYPES)}.")
    # Rule-level history is not kept, so those kinds have no entries.
    if kind in ("RULE_HISTORY", "RULE_TRANSITION_HISTORY"):
        return {"entries": []}
    start = (
        moment(req.query["timestampGreaterThanOrEqualTo"], "timestampGreaterThanOrEqualTo")
        if "timestampGreaterThanOrEqualTo" in req.query
        else None
    )
    end = (
        moment(req.query["timestampLessThan"], "timestampLessThan")
        if "timestampLessThan" in req.query
        else None
    )
    limit = bounded(req.query, "limit", 1, 1000, 100)
    # One call reads at most LIST_LIMIT history rows, so a large page cannot make a long read.
    offset = bounded(req.query, "page", 0, LIST_LIMIT, 0)
    rows = await alarms.history(
        req.session, row, start=start, end=end, limit=min(offset + limit, LIST_LIMIT)
    )
    # The rows come oldest first; the page counts back from the newest, which is shown first.
    shown = list(reversed(rows))[offset : offset + limit]
    headers = {"opc-next-page": str(offset + limit)} if len(rows) > offset + limit else {}
    return Reply(200, {"entries": [_entry(item, view) for item in shown]}, headers)


async def status_list(req: Req) -> Reply:
    compartment = required_query(req, "compartmentId")
    statement = (
        select(CloudAlarm)
        .where(CloudAlarm.cloud == CLOUD, CloudAlarm.scope == req.scope)
        .order_by(CloudAlarm.name)
        .limit(LIST_LIMIT)
    )
    out: list[dict[str, Any]] = []
    for row in (await req.session.execute(statement)).scalars().all():
        view = public_of(row)
        if view["compartmentId"] != compartment or not req.caller.may_use_monitor(
            view["displayName"]
        ):
            continue
        for rule in view["rules"]:
            state = row.settings.get("rule_states", {}).get(rule["ruleName"], {})
            status = "SUSPENDED" if _suppressed(view, req.now) else state.get("status", "OK")
            out.append(
                {
                    "id": view["id"],
                    "displayName": view["displayName"],
                    "severity": rule["severity"],
                    "ruleName": rule["ruleName"],
                    "timestampTriggered": state.get("since") if status == "FIRING" else None,
                    "alarmSummary": view.get("alarmSummary", ""),
                    "status": status,
                    "suppression": view.get("suppression"),
                }
            )
    wanted = req.query.get("status")
    if wanted is not None:
        out = [item for item in out if item["status"] == wanted]
    return paged(req, out, {"DISPLAYNAME": lambda item: item["displayName"]})


async def retrieve_dimension_states(req: Req) -> Reply:
    row = await row_of(req, req.args["alarmId"])
    rule = text_of(req.body, "ruleName") or "BASE"
    states = row.settings.get("rule_states", {})
    entries = [dict(item) for item in states.get(rule, {}).get("dimensions", [])]
    # The page and limit query parameters are read as for every list.
    shown = paged(req, entries, {})
    return Reply(200, {"entries": shown.body}, shown.headers)


# Evaluation ----------------------------------------------------------------------------------


def _window_of(rule: Mapping[str, Any]) -> int:
    """Minutes in the pending window: the pending duration, or one minute."""
    pending = rule.get("pendingDuration")
    return max(1, duration(pending, "pendingDuration") // STEP) if pending else 1


def _selector(settings: Mapping[str, Any]) -> summary.Selector:
    return summary.Selector(
        str(settings["metricCompartmentId"]),
        settings.get("resourceGroup") or None,
        bool(settings.get("metricCompartmentIdInSubtree", False)),
    )


def _worst(states: list[State]) -> State:
    if State.ALARM in states:
        return State.ALARM
    if State.OK in states:
        return State.OK
    return State.INSUFFICIENT_DATA


async def _rule_state(
    session: AsyncSession,
    settings: Mapping[str, Any],
    rule: Mapping[str, Any],
    now: datetime,
    budget: Budget,
) -> tuple[State, dict[str, Any]]:
    """The state of one rule over its window, and the state of each of its series."""
    count = _window_of(rule)
    start = now - timedelta(seconds=count * STEP)
    node = mql.parse(str(rule["query"]))
    flags = await summary.flags(
        session, _selector(settings), str(settings["namespace"]), node, start, now, STEP, budget
    )
    states: list[State] = []
    dimensions: list[dict[str, Any]] = []
    for dims, window in flags.values():
        values = [None if flag is None else (1.0 if flag else 0.0) for flag in window[-count:]]
        judged = alarms.judge(
            values, lambda value: value >= 0.5, need=count, missing=Missing.MISSING
        )
        state = judged.state or State.INSUFFICIENT_DATA
        states.append(state)
        dimensions.append(
            {
                "dimensions": dims,
                "status": status_of(state),
                "timestamp": stamp(now),
                "ruleName": rule["ruleName"],
            }
        )
    if not states:
        states.append(State.INSUFFICIENT_DATA)
    worst = _worst(states)
    return worst, {"status": status_of(worst), "dimensions": dimensions}


async def evaluate(session: AsyncSession, alarm: CloudAlarm, now: datetime) -> Judgement:
    """The alarm's state: the worst of its rules. A disabled or suppressed alarm keeps its state."""
    settings = dict(alarm.settings)
    if not settings.get("isEnabled", True):
        return Judgement(None, "The alarm is disabled, so its state is kept.")
    view = {"suppression": settings.get("suppression")}
    if _suppressed(view, now) or await _suppressed_by_item(session, alarm.scope, alarm.name, now):
        return Judgement(None, "The alarm is suppressed now, so its state is kept.")
    budget = Budget()
    previous = settings.get("rule_states", {})
    rule_states: dict[str, Any] = {}
    worst_states: list[State] = []
    for rule in settings.get("rules", []):
        state, record = await _rule_state(session, settings, rule, now, budget)
        old = previous.get(rule["ruleName"], {})
        record["since"] = (
            old["since"] if old.get("status") == record["status"] and "since" in old else stamp(now)
        )
        rule_states[rule["ruleName"]] = record
        worst_states.append(state)
    alarm.settings = {**settings, "rule_states": rule_states}
    firing = [name for name, record in rule_states.items() if record["status"] == "FIRING"]
    state = _worst(worst_states)
    reason = f"{len(firing)} of {len(rule_states)} rules fire: {', '.join(firing) or 'none'}."
    return Judgement(state, reason)


async def publish(
    session: AsyncSession, target: str, body: bytes, now: datetime, settings: Settings
) -> None:
    """Sends an alarm's message to every active subscription of one of our Notifications topics.
    A topic that is gone is refused, and the base keeps the change with the action failed."""
    from app.cloud.topics import signing
    from app.cloud.topics.oracle_push import SIGN_NAME, notification

    topic = (
        await session.execute(
            select(CloudTopic).where(
                CloudTopic.cloud == CLOUD, CloudTopic.settings["ocid"].astext == target
            )
        )
    ).scalar_one_or_none()
    if topic is None:
        raise Problem("missing", "The topic of the alarm action does not exist.")
    private = await signing.private_key(session, settings, SIGN_NAME)
    subs = (
        (
            await session.execute(
                select(CloudSubscription)
                .where(CloudSubscription.topic_id == topic.id, CloudSubscription.state == "active")
                .limit(LIST_LIMIT)
            )
        )
        .scalars()
        .all()
    )
    for sub in subs:
        await notification(
            session,
            settings,
            now,
            sub,
            topic,
            body=body,
            title="Alarm",
            message_id=str(uuid.uuid4()),
            kind="RAW_TEXT",
            private=private,
        )
