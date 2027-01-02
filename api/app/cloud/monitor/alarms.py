"""Alarms: the evaluation step, the history of state changes, and the actions a change sends.

The base runs the steps. A part supplies, for its cloud, an evaluator: it reads the alarm's
window of points and says what state the window gives, with the cloud's own rule for missing
data and for "M of N" points. `judge` is the shared form of those rules.

Each alarm is evaluated in its own transaction, and a change of state is written with its history
row and its actions in that same transaction, so the actions are sent once, and only when the
change is kept.

Actions are one of three kinds. A "topic" goes to one of our own topics through the cloud's
publisher. A "push" goes to a web address through topics/push.py. An "email" goes to an address,
and only when CLOUD_TOPIC_EMAIL is on. Any other service is refused when the alarm is made.
"""

import json
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.monitor import metrics
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.cloud.topics import push as topic_push
from app.config import Settings
from app.models import CloudAlarm, CloudAlarmHistory

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
BATCH = 50
# Waits for a push to an address: the first try at once, then longer waits, up to eight tries.
DEFAULT_RETRY = topic_push.Retry(first=10.0, largest=600.0, doublings=2, attempts=8)
DEFAULT_ANSWERS = topic_push.Answers(ok=((200, 299),), retry=((429, 429), (500, 599)))
ACTION_KINDS = ("topic", "push", "email")


class State(StrEnum):
    OK = "OK"
    ALARM = "ALARM"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


class Missing(StrEnum):
    """What a missing point counts as. IGNORE keeps the state when the window has no points."""

    MISSING = "missing"
    BREACHING = "breaching"
    NOT_BREACHING = "not_breaching"
    IGNORE = "ignore"


@dataclass(frozen=True)
class Judgement:
    """`state` None keeps the alarm's state. `reason` is a sentence in plain words."""

    state: State | None
    reason: str


@dataclass(frozen=True)
class Action:
    kind: str
    # A topic's name, a web address, or an email address.
    target: str

    def as_json(self) -> dict[str, str]:
        return {"kind": self.kind, "target": self.target}

    @staticmethod
    def from_json(item: Mapping[str, str]) -> "Action":
        return Action(item["kind"], item["target"])


# Each cloud's publisher to its own topics: (session, topic name, body, now, settings) -> None.
# A part registers one in monitor/__init__.py, so the base can send to that cloud's topics. The
# server's settings come from the caller, so a publisher never reads a default set of them.
Publisher = Callable[[AsyncSession, str, bytes, datetime, Settings], Awaitable[None]]
# A part's evaluator: the judgement for the alarm at `now`.
Evaluator = Callable[[AsyncSession, CloudAlarm, datetime], Awaitable[Judgement]]
PUBLISHERS: dict[str, Publisher] = {}
EVALUATORS: dict[str, Evaluator] = {}


def judge(
    window: Sequence[float | None],
    breaching: Callable[[float], bool],
    *,
    need: int,
    missing: Missing,
) -> Judgement:
    """The state of a window of points, oldest first. `need` points must breach for an alarm
    ("M of N"; N is the length of the window). Missing points count by `missing`."""
    present = [value for value in window if value is not None]
    absent = len(window) - len(present)
    if missing is Missing.IGNORE:
        if not present:
            return Judgement(None, "The window has no points, so the state is kept.")
        counted = len(present)
        breaches = sum(1 for value in present if breaching(value))
    elif missing is Missing.BREACHING:
        counted = len(window)
        breaches = absent + sum(1 for value in present if breaching(value))
    elif missing is Missing.NOT_BREACHING:
        counted = len(window)
        breaches = sum(1 for value in present if breaching(value))
    else:
        counted = len(present)
        breaches = sum(1 for value in present if breaching(value))
    if counted == 0:
        return Judgement(State.INSUFFICIENT_DATA, "There is no data in the window.")
    state = State.ALARM if breaches >= need else State.OK
    return Judgement(state, f"{breaches} of {counted} datapoints breach; {need} are needed.")


async def window_values(
    session: AsyncSession,
    metric_ids: Sequence[int],
    statistic: metrics.Statistic,
    *,
    period: int,
    end: datetime,
    count: int,
    budget: Budget,
) -> list[float | None]:
    """The statistic for each of the last `count` periods, oldest first. None where no point
    fell in the period."""
    start = end - timedelta(seconds=period * count)
    data = await metrics.points(session, metric_ids, start=start, end=end, budget=budget)
    slots = metrics.series(data, period, start, end)
    return [metrics.value_of(bucket, statistic) for bucket in slots]


def check_actions(cloud: str, actions: Sequence[Action], settings: Settings) -> None:
    """Refuses, when the alarm is made, an action this server cannot send."""
    for action in actions:
        if action.kind == "push":
            try:
                topic_push.split_url(action.target, settings.cloud_push_local)
            except topic_push.PushRefused as refused:
                raise Problem("invalid", str(refused)) from None
        elif action.kind == "email":
            if not settings.cloud_topic_email:
                raise Problem("invalid", topic_push.NO_MAIL)
        elif action.kind == "topic":
            if cloud not in PUBLISHERS:
                raise Problem("invalid", "Topics cannot be an alarm action for this cloud.")
        else:
            raise Problem(
                "invalid", f"The action {action.kind!r} needs a service this server does not have."
            )


def change_body(
    cloud: str, scope: str, name: str, previous: str, judgement: Judgement, now: datetime
) -> bytes:
    """The message an action receives: the alarm, its states and the reason, in plain words."""
    text = {
        "alarm": name,
        "cloud": cloud,
        "scope": scope,
        "previous_state": previous,
        "state": judgement.state,
        "reason": judgement.reason,
        "at": now.isoformat(),
    }
    return json.dumps(text, sort_keys=True).encode("utf-8")


async def _dispatch(
    session: AsyncSession,
    alarm: CloudAlarm,
    action: Action,
    body: bytes,
    now: datetime,
    settings: Settings,
) -> str | None:
    """Sends one action. Returns why it was not sent, or None when it was. A failed action is kept
    in the history, so a topic that was deleted does not stop the change of state."""
    if action.kind == "topic":
        try:
            await PUBLISHERS[alarm.cloud](session, action.target, body, now, settings)
        except Problem as gone:
            log.error("alarm action failed: %s", gone.message)
            return gone.message
        return None
    request: dict[str, Any] = (
        {"email": action.target} if action.kind == "email" else {"url": action.target}
    )
    try:
        await topic_push.enqueue(
            session,
            cloud=alarm.cloud,
            request=request,
            body=body,
            retry=DEFAULT_RETRY,
            answers=DEFAULT_ANSWERS,
            settings=settings,
            now=now,
        )
    except topic_push.PushRefused as refused:
        # Checked when the alarm was made; a refusal now is logged, and the change is kept.
        log.error("alarm action refused: %s", refused)
        return str(refused)
    return None


async def record_change(
    session: AsyncSession,
    alarm: CloudAlarm,
    judgement: Judgement,
    now: datetime,
    settings: Settings,
) -> bool:
    """Writes a change of state, its history row, and its actions. Returns False when nothing
    changed, which is also the case when the judgement keeps the state."""
    if judgement.state is None or judgement.state == alarm.state:
        return False
    previous = alarm.state
    body = change_body(alarm.cloud, alarm.scope, alarm.name, previous, judgement, now)
    actions = [Action.from_json(item) for item in alarm.settings.get("actions", [])]
    alarm.state = str(judgement.state)
    alarm.reason = judgement.reason
    alarm.changed_at = now
    sent: list[dict[str, str]] = []
    for action in actions:
        failed = await _dispatch(session, alarm, action, body, now, settings)
        sent.append(action.as_json() if failed is None else action.as_json() | {"failed": failed})
    session.add(
        CloudAlarmHistory(
            alarm_id=alarm.id,
            at=now,
            from_state=previous,
            to_state=str(judgement.state),
            reason=judgement.reason,
            actions=sent,
        )
    )
    return True


async def make(
    session: AsyncSession,
    cloud: str,
    scope: str,
    name: str,
    *,
    settings_json: dict[str, Any],
    actions: Sequence[Action],
    server: Settings,
    now: datetime,
) -> CloudAlarm:
    """Makes the alarm. `settings_json` keeps the cloud's own settings, and `period` (seconds
    between evaluations) is read from it. Refuses an action this server cannot send."""
    check_actions(cloud, actions, server)
    try:
        period = int(settings_json.get("period", 60))
    except (TypeError, ValueError):
        raise Problem(
            "invalid", "The evaluation period must be a whole number of seconds."
        ) from None
    if not 10 <= period <= metrics.MAX_PERIOD:
        raise Problem("invalid", "The evaluation period must be 10 to 86400 seconds.")
    alarm = CloudAlarm(
        cloud=cloud,
        scope=scope,
        name=name,
        settings={**settings_json, "period": period, "actions": [a.as_json() for a in actions]},
        state=str(State.INSUFFICIENT_DATA),
        reason="Not evaluated yet.",
        changed_at=now,
        evaluate_at=now,
    )
    session.add(alarm)
    await session.flush()
    return alarm


async def _evaluate_one(
    sessions: Sessions, alarm_id: int, now: datetime, settings: Settings
) -> None:
    """One alarm, in its own transaction. A failure moves its next look on, so one bad alarm does
    not keep the others waiting."""
    try:
        async with sessions.begin() as session:
            alarm = (
                await session.execute(
                    select(CloudAlarm)
                    .where(CloudAlarm.id == alarm_id, CloudAlarm.evaluate_at <= now)
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()
            if alarm is None:
                return
            judgement = await EVALUATORS[alarm.cloud](session, alarm, now)
            await record_change(session, alarm, judgement, now, settings)
            alarm.evaluate_at = now + timedelta(seconds=int(alarm.settings.get("period", 60)))
    except Exception as error:  # Only the type: a database error can quote a value.
        log.error("alarm evaluation failed: %s", type(error).__name__)
        async with sessions.begin() as session:
            alarm = await session.get(CloudAlarm, alarm_id)
            if alarm is not None:
                alarm.evaluate_at = now + timedelta(seconds=int(alarm.settings.get("period", 60)))


async def evaluate_due(
    sessions: Sessions, settings: Settings, now: datetime, *, limit: int = BATCH
) -> datetime | None:
    """Evaluates the alarms due at `now`, `limit` at a time. Returns when the next one is due."""
    async with sessions.begin() as session:
        due = (
            (
                await session.execute(
                    select(CloudAlarm.id)
                    .where(CloudAlarm.evaluate_at <= now)
                    .order_by(CloudAlarm.evaluate_at, CloudAlarm.id)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
    for alarm_id in due:
        await _evaluate_one(sessions, alarm_id, now, settings)
    async with sessions.begin() as session:
        return (await session.execute(select(func.min(CloudAlarm.evaluate_at)))).scalar_one()


async def history(
    session: AsyncSession,
    alarm: CloudAlarm,
    *,
    start: datetime | None,
    end: datetime | None,
    limit: int,
) -> list[CloudAlarmHistory]:
    """The newest `limit` rows in the window, oldest first."""
    statement = select(CloudAlarmHistory).where(CloudAlarmHistory.alarm_id == alarm.id)
    if start is not None:
        statement = statement.where(CloudAlarmHistory.at >= start)
    if end is not None:
        statement = statement.where(CloudAlarmHistory.at < end)
    # The newest rows are cut by the limit, then put back oldest first.
    statement = statement.order_by(CloudAlarmHistory.at.desc(), CloudAlarmHistory.id.desc()).limit(
        limit
    )
    rows = list((await session.execute(statement)).scalars().all())
    rows.reverse()
    return rows
