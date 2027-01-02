"""Oracle's alarm suppressions: a window in which an alarm keeps its state and sends nothing.

A suppression is a stored item. It names an alarm (or none), and a window of two times. The alarm
evaluation reads it: while a window covers now, the alarm keeps its state, and its status reads
SUSPENDED. The calls below keep, list and remove them, and summarise an alarm's suppressions.
The facts file does not give the fields of a suppression, so the ones here are this server's.
"""

from typing import Any

from app.cloud.monitor.common import Problem, Reply
from app.cloud.monitor.oracle_alarms import public_of, row_of
from app.cloud.monitor.oracle_base import (
    SUPPRESSION,
    allowed,
    item_of,
    item_put,
    item_remove,
    item_rows,
    moment,
    no_body,
    no_conditions,
    now_text,
    paged,
    visible,
)
from app.cloud.topics.oracle_shape import Req, new_id, stamp, text_of

KEYS: dict[str, Any] = {
    "TIMECREATED": lambda view: view["timeCreated"],
    "DISPLAYNAME": lambda view: view["displayName"],
}


def _window(body: dict[str, Any]) -> tuple[str, str]:
    start = moment(body.get("timeSuppressFrom"), "timeSuppressFrom")
    end = moment(body.get("timeSuppressUntil"), "timeSuppressUntil")
    if end <= start:
        raise Problem("invalid", "timeSuppressUntil must be after timeSuppressFrom.")
    return stamp(start), stamp(end)


async def create_suppression(req: Req) -> dict[str, Any]:
    body = req.body
    start, end = _window(body)
    alarm_id = text_of(body, "alarmId")
    if alarm_id is not None:
        await row_of(req, alarm_id)
    name = text_of(body, "displayName") or "suppression"
    allowed(req, name)
    now = now_text(req)
    view = {
        "id": new_id("alarmsuppression"),
        "displayName": name,
        "alarmId": alarm_id,
        "compartmentId": text_of(body, "compartmentId") or "",
        "description": text_of(body, "description") or "",
        "level": text_of(body, "level") or "ALARM",
        "timeSuppressFrom": start,
        "timeSuppressUntil": end,
        "lifecycleState": "ACTIVE",
        "timeCreated": now,
        "timeUpdated": now,
    }
    await item_put(req.session, req.scope, SUPPRESSION, view["id"], view)
    return view


async def list_suppressions(req: Req) -> Reply:
    rows = await item_rows(req.session, req.scope, SUPPRESSION)
    views = [dict(row.settings) for row in rows]
    for query_name, view_name in (
        ("compartmentId", "compartmentId"),
        ("alarmId", "alarmId"),
        ("displayName", "displayName"),
        ("lifecycleState", "lifecycleState"),
        ("level", "level"),
    ):
        if query_name in req.query:
            views = [view for view in views if view.get(view_name) == req.query[query_name]]
    return paged(req, visible(req, views, lambda view: view["displayName"]), KEYS)


async def get_suppression(req: Req) -> dict[str, Any]:
    return await item_of(req, SUPPRESSION, req.args["alarmSuppressionId"])


async def delete_suppression(req: Req) -> Reply:
    no_conditions(req)
    ocid = req.args["alarmSuppressionId"]
    await item_of(req, SUPPRESSION, ocid)
    await item_remove(req.session, req.scope, SUPPRESSION, ocid)
    return no_body(204)


async def remove_suppression(req: Req) -> dict[str, Any]:
    """Ends an alarm's suppression now: the one named in the body, or each one that covers now.
    Returns the alarm, as Oracle does."""
    row = await row_of(req, req.args["alarmId"])
    named = text_of(req.body, "alarmSuppressionId")
    now = stamp(req.now)
    for item in await item_rows(req.session, req.scope, SUPPRESSION):
        if item.settings.get("alarmId") != row.name:
            continue
        # A suppression the key may not use is not removed, as if it were not there.
        if not req.caller.may_use_monitor(str(item.settings.get("displayName", ""))):
            continue
        if named is not None and item.name != named:
            continue
        covers_now = item.settings["timeSuppressFrom"] <= now < item.settings["timeSuppressUntil"]
        if named is None and not covers_now:
            continue
        await item_remove(req.session, req.scope, SUPPRESSION, item.name)
    if named is None:
        row.settings = {**row.settings, "suppression": None}
        await req.session.flush()
    return public_of(row)


async def summarize_history(req: Req) -> Reply:
    """The suppressions of an alarm, oldest first. The body's window, when given, keeps the ones
    that overlap it. The answer's shape is not in the facts file, so it is a plain list."""
    row = await row_of(req, req.args["alarmId"])
    body = req.body
    start = moment(body["timeStart"], "timeStart") if body.get("timeStart") else None
    end = moment(body["timeEnd"], "timeEnd") if body.get("timeEnd") else None
    found: list[dict[str, Any]] = []
    for item in await item_rows(req.session, req.scope, SUPPRESSION):
        view = item.settings
        if view.get("alarmId") != row.name:
            continue
        if not req.caller.may_use_monitor(str(view.get("displayName", ""))):
            continue
        if start is not None and view["timeSuppressUntil"] <= stamp(start):
            continue
        if end is not None and view["timeSuppressFrom"] >= stamp(end):
            continue
        found.append(
            {
                "alarmSuppressionId": item.name,
                "description": view.get("description", ""),
                "timeSuppressFrom": view["timeSuppressFrom"],
                "timeSuppressUntil": view["timeSuppressUntil"],
            }
        )
    found.sort(key=lambda entry: entry["timeSuppressFrom"])
    return Reply(200, found, {})
