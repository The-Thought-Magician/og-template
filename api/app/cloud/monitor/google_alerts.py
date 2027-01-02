"""Cloud Monitoring's alert policies and notification channels.

An alert policy is kept as an alarm of the monitor, with the policy's JSON in its settings, so the
background step evaluates it (google_alarms.py). A notification channel is stored as an item, and
the channel's actions are the alarm's actions. A channel's verification code is kept apart from the
channel, so a read of the channel never shows it.
"""

import hashlib
import hmac
import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.monitor import alarms, google_filter, google_series
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem
from app.cloud.monitor.google_alarms import COMPARE, PERIOD, channel_action
from app.cloud.monitor.google_config import find, item_split, new_id, within
from app.cloud.monitor.google_names import flag, mask_of, page_size, rfc3339, seal, text_of, unseal
from app.models import CloudAlarm, CloudAlarmHistory, CloudMonitorItem

NAME = "google"
CONDITIONS = ("conditionThreshold", "conditionAbsent", "conditionMatchedLog")
COMBINERS = ("COMBINE_UNSPECIFIED", "AND", "OR", "AND_WITH_MATCHING_RESOURCE")
SEVERITIES = ("SEVERITY_UNSPECIFIED", "CRITICAL", "ERROR", "WARNING")
CODE_LIFETIME = timedelta(minutes=10)
CHANNEL_KIND = "channel"
CODE_KIND = "channelCode"
# Wrong codes a channel takes before its code is thrown away. The count is kept in its own
# transaction, because a refusal undoes the call's transaction.
CODE_TRIES = 5
# Channels one policy may send to: each name is one lookup. Not confirmed: the facts file gives no
# limit.
MAX_CHANNELS = 50
# The fields a list may sort by, at the top of a policy or a channel.
SORTABLE = ("name", "displayName", "enabled", "combiner", "severity", "type")


def _condition(condition: Mapping[str, Any], policy_name: str, index: int) -> dict[str, Any]:
    """One condition, checked. A kind this server does not run is refused in plain words."""
    if not isinstance(condition, dict):
        raise Problem("invalid", "A condition must be an object.")
    kinds = [kind for kind in CONDITIONS if kind in condition]
    if len(kinds) != 1:
        raise Problem(
            "invalid",
            "A condition must be one threshold, absence or log match. "
            "MQL, PromQL and SQL conditions are not run here.",
        )
    kind = kinds[0]
    spec = condition[kind]
    if not isinstance(spec, dict):
        raise Problem("invalid", "A condition must be an object.")
    tree = google_filter.parse(text_of(spec, "filter", required=True, limit=20_000))
    if kind != "conditionMatchedLog":
        google_series._tree_type(tree)
        if not spec.get("duration"):
            raise Problem("invalid", "duration is required for a threshold or an absence.")
        google_series.duration(spec.get("duration"), "duration", limit=104 * 7 * 86_400)
    if kind == "conditionThreshold":
        if spec.get("comparison") not in COMPARE:
            raise Problem("invalid", "comparison must be one of the COMPARISON_ names.")
        if not isinstance(spec.get("thresholdValue", 0), int | float):
            raise Problem("invalid", "thresholdValue must be a number.")
    checked = dict(condition)
    checked[kind] = {**spec}
    checked.setdefault("name", f"{policy_name}/conditions/{index}")
    return checked


def _actions(channels: list[str], found: Mapping[str, CloudMonitorItem]) -> list[alarms.Action]:
    actions: list[alarms.Action] = []
    for channel in channels:
        item = found.get(channel)
        if item is None:
            raise Problem("missing", f"The notification channel {channel} does not exist.")
        actions.append(channel_action(item.settings))
    return actions


async def _validated(
    session: AsyncSession, caller: Caller, parent: str, name: str, body: Mapping[str, Any]
) -> tuple[dict[str, Any], list[alarms.Action]]:
    """The policy as it is stored, and the actions its channels give."""
    conditions = body.get("conditions")
    if not isinstance(conditions, list) or not conditions or len(conditions) > 20:
        raise Problem("invalid", "A policy needs one to twenty conditions.")
    policy: dict[str, Any] = {
        k: v for k, v in body.items() if k not in ("name", "creationRecord", "mutationRecord")
    }
    policy["name"] = name
    policy["displayName"] = text_of(body, "displayName", limit=512)
    policy["enabled"] = True if body.get("enabled") is None else flag(body.get("enabled"))
    combiner = body.get("combiner") or "OR"
    if combiner not in COMBINERS:
        raise Problem("invalid", "combiner must be OR, AND or AND_WITH_MATCHING_RESOURCE.")
    policy["combiner"] = combiner
    severity = body.get("severity") or "SEVERITY_UNSPECIFIED"
    if severity not in SEVERITIES:
        raise Problem("invalid", "severity is not one this server knows.")
    policy["severity"] = severity
    policy["conditions"] = [_condition(c, name, i) for i, c in enumerate(conditions)]
    strategy = body.get("alertStrategy") or {}
    if any("conditionMatchedLog" in c for c in policy["conditions"]) and not strategy.get(
        "notificationRateLimit"
    ):
        raise Problem("invalid", "A log-based policy needs alertStrategy.notificationRateLimit.")
    policy["alertStrategy"] = strategy
    channels = body.get("notificationChannels") or []
    if not isinstance(channels, list) or not all(isinstance(c, str) for c in channels):
        raise Problem("invalid", "notificationChannels must be a list of names.")
    if len(channels) > MAX_CHANNELS:
        raise Problem("too_large", f"A policy may send to at most {MAX_CHANNELS} channels.")
    found: dict[str, CloudMonitorItem] = {}
    for channel in channels:
        # A policy may only send to channels this key may use, so a channel outside the prefix
        # is refused, the same way as a channel that does not exist.
        if not caller.may_use_monitor(channel):
            raise Problem("missing", f"The notification channel {channel} does not exist.")
        row = await find(session, CHANNEL_KIND, parent, channel)
        if row is not None:
            found[channel] = row
    policy["notificationChannels"] = channels
    return policy, _actions(channels, found)


async def _alarm(session: AsyncSession, name: str) -> CloudAlarm:
    parent, _ = item_split(name, "alertPolicies")
    row = (
        await session.execute(
            select(CloudAlarm).where(
                CloudAlarm.cloud == NAME, CloudAlarm.scope == parent, CloudAlarm.name == name
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise Problem("missing", "The alert policy does not exist.")
    return row


async def policy_create(
    call: Call, caller: Caller, parent: str, body: Mapping[str, Any]
) -> dict[str, Any]:
    name = f"{parent}/alertPolicies/{new_id()}"
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not make that policy.")
    policy, actions = await _validated(call.session, caller, parent, name, body)
    await alarms.make(
        call.session,
        NAME,
        parent,
        name,
        settings_json={"policy": policy, "period": PERIOD},
        actions=actions,
        server=call.settings,
        now=call.now,
    )
    return policy


async def policy_get(call: Call, caller: Caller, name: str) -> dict[str, Any]:
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not read that policy.")
    return dict((await _alarm(call.session, name)).settings["policy"])


def _first(query: Mapping[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    return values[0] if values else None


def _order(text: str) -> list[tuple[str, bool]]:
    """The sort keys of orderBy: a comma list of fields, with `-` before a field to sort it down."""
    keys: list[tuple[str, bool]] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        desc = part.startswith("-")
        field_name = part[1:] if desc else part
        if field_name not in SORTABLE:
            raise Problem("invalid", f"orderBy cannot sort by {field_name!r}.")
        keys.append((field_name, desc))
    return keys


def _sort_value(row: Mapping[str, Any], name: str) -> tuple[bool, Any]:
    """Missing values sort last in one field: the flag is True for them, so no two kinds meet."""
    value = google_filter.field(row, name)
    return (value is None, "" if value is None else value)


async def _page(
    rows: list[dict[str, Any]], query: Mapping[str, list[str]]
) -> tuple[list[dict[str, Any]], int, str | None]:
    """One page of the rows that pass the filter, in the order orderBy asks for, the count that
    pass, and the token of the next page. A token is for one filter and order, and is refused
    for any other, so a page never mixes two lists."""
    text = _first(query, "filter") or ""
    order = _first(query, "orderBy") or ""
    tag = hashlib.sha256(f"{text}\n{order}".encode()).hexdigest()[:16]
    token = unseal(_first(query, "pageToken"))
    start = 0
    if token:
        if token.get("for") != tag or not isinstance(token.get("at"), int) or token["at"] < 0:
            raise Problem("invalid", "The page token is not for this list.")
        start = token["at"]
    tree = google_filter.parse(text)
    keep = await google_filter.evaluate(tree, rows, Budget())
    matched = [row for row, ok in zip(rows, keep, strict=True) if ok]
    # A stable sort per key, last key first, gives the keys in the order they were named.
    for name, desc in reversed(_order(order)):
        matched.sort(key=lambda row, name=name: _sort_value(row, name), reverse=desc)
    size = page_size(_first(query, "pageSize"))
    page = matched[start : start + size]
    more = start + size < len(matched)
    return page, len(matched), seal({"at": start + size, "for": tag}) if more else None


def _listing(key: str, page: list[dict[str, Any]], total: int, token: str | None) -> dict[str, Any]:
    result: dict[str, Any] = {key: page, "totalSize": total}
    if token is not None:
        result["nextPageToken"] = token
    return result


async def policy_list(
    call: Call, caller: Caller, parent: str, query: Mapping[str, list[str]]
) -> dict[str, Any]:
    """The policies under the parent that the key may see: filtered, ordered and paged."""
    statement = (
        select(CloudAlarm)
        .where(CloudAlarm.cloud == NAME, CloudAlarm.scope == parent)
        .order_by(CloudAlarm.name)
    )
    rows = (await call.session.execute(within(statement, caller, CloudAlarm.name))).scalars().all()
    page, total, token = await _page([dict(row.settings["policy"]) for row in rows], query)
    return _listing("alertPolicies", page, total, token)


async def policy_patch(
    call: Call, caller: Caller, name: str, body: Mapping[str, Any], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    """Changes the fields named in updateMask, or replaces the policy when the mask is empty."""
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not change that policy.")
    row = await _alarm(call.session, name)
    names = mask_of((query.get("updateMask") or [""])[0])
    base = dict(row.settings["policy"])
    if names is None:
        base = dict(body)
    else:
        base.update({key: body[key] for key in (n.split(".")[0] for n in names) if key in body})
    policy, actions = await _validated(call.session, caller, row.scope, name, base)
    alarms.check_actions(NAME, actions, call.settings)
    row.settings = {**row.settings, "policy": policy, "actions": [a.as_json() for a in actions]}
    await call.session.flush()
    return policy


async def policy_delete(call: Call, caller: Caller, name: str) -> dict[str, Any]:
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not delete that policy.")
    row = await _alarm(call.session, name)
    await call.session.execute(
        delete(CloudAlarmHistory).where(CloudAlarmHistory.alarm_id == row.id)
    )
    await call.session.delete(row)
    return {}


def _channel_settings(body: Mapping[str, Any], name: str) -> dict[str, Any]:
    kind = text_of(body, "type", required=True, limit=64)
    labels = body.get("labels") or {}
    if not isinstance(labels, dict) or not all(isinstance(v, str) for v in labels.values()):
        raise Problem("invalid", "labels must map names to text.")
    return {
        "name": name,
        "type": kind,
        "labels": labels,
        "userLabels": body.get("userLabels") or {},
        "displayName": text_of(body, "displayName", limit=512),
        "description": text_of(body, "description", limit=8000),
        "enabled": True if body.get("enabled") is None else flag(body.get("enabled")),
        "verificationStatus": "UNVERIFIED",
    }


async def channel_create(
    call: Call, caller: Caller, parent: str, body: Mapping[str, Any]
) -> dict[str, Any]:
    name = f"{parent}/notificationChannels/{new_id()}"
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not make that channel.")
    settings = _channel_settings(body, name)
    call.session.add(
        CloudMonitorItem(cloud=NAME, scope=parent, kind=CHANNEL_KIND, name=name, settings=settings)
    )
    await call.session.flush()
    return settings


async def _channel(session: AsyncSession, caller: Caller, name: str) -> CloudMonitorItem:
    parent, _ = item_split(name, "notificationChannels")
    if not caller.may_use_monitor(name):
        raise Problem("denied", "This key may not use that channel.")
    row = await find(session, CHANNEL_KIND, parent, name)
    if row is None:
        raise Problem("missing", "The notification channel does not exist.")
    return row


async def channel_get(call: Call, caller: Caller, name: str) -> dict[str, Any]:
    return dict((await _channel(call.session, caller, name)).settings)


async def channel_list(
    call: Call, caller: Caller, parent: str, query: Mapping[str, list[str]]
) -> dict[str, Any]:
    """The channels under the parent that the key may see: filtered, ordered and paged."""
    statement = (
        select(CloudMonitorItem)
        .where(
            CloudMonitorItem.cloud == NAME,
            CloudMonitorItem.scope == parent,
            CloudMonitorItem.kind == CHANNEL_KIND,
        )
        .order_by(CloudMonitorItem.name)
    )
    rows = (
        (await call.session.execute(within(statement, caller, CloudMonitorItem.name)))
        .scalars()
        .all()
    )
    page, total, token = await _page([dict(row.settings) for row in rows], query)
    return _listing("notificationChannels", page, total, token)


async def channel_patch(
    call: Call, caller: Caller, name: str, body: Mapping[str, Any], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    row = await _channel(call.session, caller, name)
    names = mask_of((query.get("updateMask") or [""])[0])
    merged = dict(row.settings)
    if names is None:
        merged = dict(body)
    else:
        merged.update({key: body[key] for key in (n.split(".")[0] for n in names) if key in body})
    # The status is kept by the server: only a code check changes it.
    status = row.settings.get("verificationStatus", "UNVERIFIED")
    row.settings = {**_channel_settings(merged, name), "verificationStatus": status}
    await call.session.flush()
    return dict(row.settings)


async def channel_delete(call: Call, caller: Caller, name: str) -> dict[str, Any]:
    row = await _channel(call.session, caller, name)
    stored = await find(call.session, CODE_KIND, row.scope, row.name)
    if stored is not None:
        await call.session.delete(stored)
    await call.session.delete(row)
    return {}


async def send_code(call: Call, caller: Caller, name: str) -> dict[str, Any]:
    """Makes a code for the channel and keeps it. Nothing is sent: see the docs."""
    row = await _channel(call.session, caller, name)
    code = f"{secrets.randbelow(10**6):06d}"
    await _put_code(call, row, code)
    return {}


async def _put_code(call: Call, row: CloudMonitorItem, code: str) -> None:
    settings = {"code": code, "tries": 0, "expires": (call.now + CODE_LIFETIME).isoformat()}
    existing = await find(call.session, CODE_KIND, row.scope, row.name)
    if existing is None:
        call.session.add(
            CloudMonitorItem(
                cloud=NAME, scope=row.scope, kind=CODE_KIND, name=row.name, settings=settings
            )
        )
    else:
        existing.settings = settings
    await call.session.flush()


async def _count_wrong(call: Call, code_id: int) -> int:
    """Counts one wrong code in its own transaction, so the refusal that follows keeps the count.
    At CODE_TRIES the code is deleted, and a new one must be asked for."""
    if call.sessions is None:
        raise Problem("limit", "Too many wrong codes. Ask for a new code.")
    async with call.sessions.begin() as other:
        item = (
            await other.execute(
                select(CloudMonitorItem).where(CloudMonitorItem.id == code_id).with_for_update()
            )
        ).scalar_one_or_none()
        # Gone already (another call used it up): nothing to count.
        if item is None:
            return 0
        tries = int(item.settings.get("tries", 0)) + 1
        if tries >= CODE_TRIES:
            await other.delete(item)
        else:
            item.settings = {**item.settings, "tries": tries}
        return tries


async def verify(call: Call, caller: Caller, name: str, body: Mapping[str, Any]) -> dict[str, Any]:
    row = await _channel(call.session, caller, name)
    code = text_of(body, "code", required=True, limit=64)
    stored = await find(call.session, CODE_KIND, row.scope, row.name)
    if stored is None or call.now >= datetime.fromisoformat(
        str(stored.settings.get("expires", ""))
    ):
        raise Problem(
            "invalid", "No code is waiting for this channel, or it has expired. Ask for a new code."
        )
    if int(stored.settings.get("tries", 0)) >= CODE_TRIES:
        raise Problem("limit", "Too many wrong codes. Ask for a new code.")
    if not hmac.compare_digest(code.encode(), str(stored.settings.get("code", "")).encode()):
        await _count_wrong(call, stored.id)
        raise Problem("invalid", "The verification code is not right.")
    # A right code works once: it is deleted as the channel is verified.
    await call.session.delete(stored)
    row.settings = {**row.settings, "verificationStatus": "VERIFIED"}
    await call.session.flush()
    return dict(row.settings)


async def get_code(call: Call, caller: Caller, name: str) -> dict[str, Any]:
    row = await _channel(call.session, caller, name)
    if row.settings.get("verificationStatus") != "VERIFIED":
        raise Problem("invalid", "Only a verified channel gives a code.")
    code = f"{secrets.randbelow(10**6):06d}"
    await _put_code(call, row, code)
    return {"code": code, "expireTime": rfc3339(call.now + CODE_LIFETIME)}
