"""Cloud Monitoring's alert policies at evaluation time: each condition's state, the policy's
combiner, the actions of a notification channel, and the publisher to our own Pub/Sub topics.

A threshold condition reads the points of each matching series over its duration, and a series
breaches when its aligned value crosses the threshold. The trigger count is "M of N" per series.
An absence condition alarms when a series has no point in its duration. A log match condition
alarms when an entry matches its filter in the last minute. An MQL or PromQL condition is not run
here, and is refused when the policy is made.
"""

import math
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.monitor import alarms, google_entries, google_filter, google_series, metrics
from app.cloud.monitor.alarms import Action, Judgement, Missing, State
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.cloud.monitor.google_names import split_topic
from app.config import Settings
from app.models import CloudAlarm, CloudFeed, CloudLogGroup, CloudMetric, CloudTopic

NAME = "google"
PERIOD = 60
COMPARE = {
    "COMPARISON_GT": lambda v, t: v > t,
    "COMPARISON_GE": lambda v, t: v >= t,
    "COMPARISON_LT": lambda v, t: v < t,
    "COMPARISON_LE": lambda v, t: v <= t,
    "COMPARISON_EQ": lambda v, t: v == t,
    "COMPARISON_NE": lambda v, t: v != t,
}
MISSING = {
    "UNSPECIFIED": Missing.MISSING,
    "INACTIVE": Missing.NOT_BREACHING,
    "ACTIVE": Missing.BREACHING,
    "NO_OP": Missing.IGNORE,
}


def channel_action(channel: Mapping[str, Any]) -> Action:
    """The action a notification channel sends to, as one of ours. Refuses a channel type this
    server does not have a service for, with the reason, in plain words."""
    kind = str(channel.get("type", ""))
    labels = channel.get("labels") or {}
    if kind == "pubsub" and labels.get("channel_name"):
        return Action("topic", str(labels["channel_name"]))
    if kind == "webhook_tokenauth" and labels.get("url"):
        return Action("push", str(labels["url"]))
    if kind == "email" and labels.get("email_address"):
        return Action("email", str(labels["email_address"]))
    raise Problem(
        "invalid",
        f"The notification channel type {kind!r} needs a service this server does not have.",
    )


def _trigger_need(trigger: Mapping[str, Any], total: int) -> int:
    """How many points of a series must breach: a count, or a percent of the points."""
    if "percent" in trigger:
        return max(1, math.ceil(float(trigger["percent"]) / 100 * total))
    return max(1, int(trigger.get("count", 1)))


def _statistic(aggregations: Sequence[Mapping[str, Any]]) -> metrics.Statistic:
    aligner = "ALIGN_MEAN"
    if aggregations and aggregations[0].get("perSeriesAligner"):
        aligner = str(aggregations[0]["perSeriesAligner"])
    return google_series._aligned(metrics.Statistic("Average"), PERIOD, aligner)


def _seconds(text: Any) -> int:
    if text in (None, ""):
        return 0
    return google_series.duration(str(text), "duration", limit=104 * 7 * 86_400)


async def _series(
    session: AsyncSession, parent: str, wanted: str, tree: tuple[Any, ...] | None
) -> list[CloudMetric]:
    found = (
        (
            await session.execute(
                select(CloudMetric).where(
                    CloudMetric.cloud == NAME,
                    CloudMetric.scope == parent,
                    CloudMetric.name == wanted,
                )
            )
        )
        .scalars()
        .all()
    )
    budget = Budget()
    flags = await google_filter.evaluate(
        tree, [google_series.metric_view(m) for m in found], budget
    )
    return [metric for metric, keep in zip(found, flags, strict=True) if keep]


async def _threshold(
    session: AsyncSession, parent: str, spec: Mapping[str, Any], now: datetime
) -> Judgement:
    tree = google_filter.parse(str(spec.get("filter", "")))
    wanted = google_series._tree_type(tree)
    count = max(1, _seconds(spec.get("duration")) // PERIOD)
    stat = _statistic(spec.get("aggregations") or [])
    compare = COMPARE.get(str(spec.get("comparison", "")))
    if compare is None:
        raise Problem("invalid", "The comparison is not one this server does.")
    threshold = float(spec.get("thresholdValue", 0))
    missing = MISSING.get(
        str(spec.get("evaluationMissingData", "UNSPECIFIED")).removeprefix(
            "EVALUATION_MISSING_DATA_"
        ),
        Missing.MISSING,
    )
    series = await _series(session, parent, wanted, tree)
    end = now
    budget = Budget()
    states: list[Judgement] = []
    for metric in series:
        window = await alarms.window_values(
            session, [metric.id], stat, period=PERIOD, end=end, count=count, budget=budget
        )
        states.append(
            alarms.judge(
                window,
                lambda value: compare(value, threshold),
                need=_trigger_need(spec.get("trigger") or {}, 1),
                missing=missing,
            )
        )
    if not series:
        window = [None] * count
        return alarms.judge(
            window,
            lambda value: compare(value, threshold),
            need=1,
            missing=missing,
        )
    breaching = [item for item in states if item.state == State.ALARM]
    if "percent" in (spec.get("trigger") or {}):
        need = _trigger_need(spec["trigger"], len(series))
        state = State.ALARM if len(breaching) >= need else State.OK
        return Judgement(
            state, f"{len(breaching)} of {len(series)} series breach; {need} are needed."
        )
    if breaching:
        return Judgement(State.ALARM, breaching[0].reason)
    return Judgement(State.OK, f"No series breaches in {count} periods.")


async def _absence(
    session: AsyncSession, parent: str, spec: Mapping[str, Any], now: datetime
) -> Judgement:
    tree = google_filter.parse(str(spec.get("filter", "")))
    wanted = google_series._tree_type(tree)
    count = max(1, _seconds(spec.get("duration")) // PERIOD)
    series = await _series(session, parent, wanted, tree)
    if not series:
        return Judgement(State.ALARM, "No series has a point in the duration.")
    budget = Budget()
    for metric in series:
        window = await alarms.window_values(
            session,
            [metric.id],
            metrics.Statistic("Average"),
            period=PERIOD,
            end=now,
            count=count,
            budget=budget,
        )
        if all(value is None for value in window):
            return Judgement(State.ALARM, "A series has no point in the duration.")
    return Judgement(State.OK, "Every series has a point in the duration.")


async def _log_match(
    session: AsyncSession, parent: str, spec: Mapping[str, Any], now: datetime
) -> Judgement:
    tree = google_filter.parse(str(spec.get("filter", "")))
    groups = {
        group.id: group
        for group in (
            await session.execute(
                select(CloudLogGroup).where(
                    CloudLogGroup.cloud == NAME, CloudLogGroup.scope == parent
                )
            )
        )
        .scalars()
        .all()
    }
    if not groups:
        return Judgement(State.OK, "No log matches the filter.")
    kept, _ = await google_entries.scan(
        session,
        groups,
        tree,
        Budget(),
        size=1,
        newest=True,
        after=None,
        since=now - timedelta(seconds=PERIOD),
    )
    if kept:
        return Judgement(State.ALARM, "A log entry matches the filter.")
    return Judgement(State.OK, "No log entry matches the filter in the last minute.")


def _combine(states: Sequence[State | None], combiner: str) -> State | None:
    known = [state for state in states if state is not None]
    if not known:
        return None
    if combiner in ("AND", "AND_WITH_MATCHING_RESOURCE"):
        if all(state == State.ALARM for state in known):
            return State.ALARM
    elif any(state == State.ALARM for state in known):
        return State.ALARM
    if all(state == State.INSUFFICIENT_DATA for state in known):
        return State.INSUFFICIENT_DATA
    return State.OK


async def evaluate(session: AsyncSession, alarm: CloudAlarm, now: datetime) -> Judgement:
    """The state of one alert policy, from its conditions, at `now`."""
    policy = alarm.settings.get("policy") or {}
    parent = alarm.scope
    if not policy.get("enabled", True):
        return Judgement(State.OK, "The policy is disabled.")
    judged: list[Judgement] = []
    for condition in policy.get("conditions") or []:
        if "conditionThreshold" in condition:
            judged.append(await _threshold(session, parent, condition["conditionThreshold"], now))
        elif "conditionAbsent" in condition:
            judged.append(await _absence(session, parent, condition["conditionAbsent"], now))
        elif "conditionMatchedLog" in condition:
            judged.append(await _log_match(session, parent, condition["conditionMatchedLog"], now))
        else:
            raise Problem("invalid", "This condition is not run by this server.")
    state = _combine([item.state for item in judged], str(policy.get("combiner", "OR")))
    reason = "; ".join(item.reason for item in judged) or "The policy has no conditions."
    return Judgement(state, reason)


def topic_target(name: str) -> tuple[str, str]:
    """(project, topic) of a channel's topic name `projects/P/topics/T`."""
    return split_topic(name)


async def publish(
    session: AsyncSession, target: str, body: bytes, now: datetime, settings: Settings
) -> None:
    """Puts an alarm's message in every subscription of one of our Pub/Sub topics."""
    # Imported here, so that loading the monitor does not load the Pub/Sub part.
    from app.cloud.call import Call, Request
    from app.cloud.topics import google_pubsub
    from app.cloud.topics.google_pubsub import Item

    project, topic = topic_target(target)
    row = (
        await session.execute(
            select(CloudTopic).where(
                CloudTopic.cloud == "google", CloudTopic.scope == project, CloudTopic.name == topic
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise Problem("missing", "The topic of the alarm action does not exist.")
    request = Request(method="POST", raw_path="", query="", headers={}, body=b"", request_id="")
    call = Call(request, session, settings, now)
    item = Item(data=body, attributes={}, key=None)
    subs = list(
        (await session.execute(select(CloudFeed).where(CloudFeed.topic_id == row.id))).scalars()
    )
    await google_pubsub.fan_out(call, project, row, item, uuid.uuid4(), subs)
