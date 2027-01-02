"""Oracle's logging management: log groups, logs, saved searches, unified agent configurations,
work requests and the services that have logs.

A log group and a saved search or agent configuration are stored items, which the server keeps and
reads back. A log is a row of the log store, so it takes entries; its name is its OCID, and its
settings are its view. Display names are unique inside a compartment (a group) or a log group (a
log). Work requests are never made, because every call here finishes when it answers, so their
reads answer that there is none.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.cloud.monitor import oracle_lql as lql
from app.cloud.monitor.common import LIST_LIMIT, Problem, Reply
from app.cloud.monitor.oracle_base import (
    AGENT,
    CLOUD,
    GROUP,
    SAVED,
    allowed,
    item_of,
    item_put,
    item_remove,
    item_rows,
    log_of,
    logs_in,
    no_body,
    no_conditions,
    now_text,
    paged,
    required_query,
    retention_days,
    visible,
)
from app.cloud.topics.oracle_shape import Req, dict_of, flag_of, int_field, new_id, tags_of, text_of
from app.models import CloudLogGroup

Build = Callable[[dict[str, Any], Mapping[str, Any]], dict[str, Any]]
KEYS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "TIMECREATED": lambda view: view["timeCreated"],
    "DISPLAYNAME": lambda view: view.get("displayName", view.get("name", "")),
}


def _required(body: dict[str, Any], current: Mapping[str, Any], name: str) -> str:
    """A text field: from the body when sent, else from the current view. Required when neither."""
    value = text_of(body, name) if name in body else current.get(name)
    if not value:
        raise Problem("invalid", f"{name} is required.")
    return str(value)


def _tags(body: dict[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "freeformTags": dict_of(body, "freeformTags")
        if "freeformTags" in body
        else current.get("freeformTags", {}),
        "definedTags": dict_of(body, "definedTags")
        if "definedTags" in body
        else current.get("definedTags", {}),
    }


def _filtered(
    req: Req, views: list[dict[str, Any]], pairs: tuple[tuple[str, str], ...]
) -> list[dict[str, Any]]:
    """Keeps the views whose field equals the query's value, for each pair (query name, view
    name)."""
    for query_name, view_name in pairs:
        if query_name in req.query:
            views = [view for view in views if view.get(view_name) == req.query[query_name]]
    return views


async def _name_taken(req: Req, kind: str, compartment: str, name: str, own: str | None) -> bool:
    rows = await item_rows(req.session, req.scope, kind)
    return any(
        row.name != own
        and row.settings.get("compartmentId") == compartment
        and row.settings.get("displayName") == name
        for row in rows
    )


# Log groups ----------------------------------------------------------------------------------


async def create_group(req: Req) -> dict[str, Any]:
    body = req.body
    compartment = text_of(body, "compartmentId", required=True) or ""
    name = text_of(body, "displayName", required=True) or ""
    allowed(req, name)
    if await _name_taken(req, GROUP, compartment, name, None):
        raise Problem("exists", "A log group with this name already exists in the compartment.")
    freeform, defined = tags_of(body)
    now = now_text(req)
    view = {
        "id": new_id("loggroup"),
        "compartmentId": compartment,
        "displayName": name,
        "description": text_of(body, "description") or "",
        "freeformTags": freeform,
        "definedTags": defined,
        "lifecycleState": "ACTIVE",
        "timeCreated": now,
        "timeLastModified": now,
    }
    await item_put(req.session, req.scope, GROUP, view["id"], view)
    return view


async def list_groups(req: Req) -> Reply:
    compartment = required_query(req, "compartmentId")
    rows = await item_rows(req.session, req.scope, GROUP)
    views = [dict(row.settings) for row in rows if row.settings.get("compartmentId") == compartment]
    views = _filtered(req, views, (("displayName", "displayName"),))
    return paged(req, visible(req, views, lambda view: view["displayName"]), KEYS)


async def get_group(req: Req) -> dict[str, Any]:
    return await item_of(req, GROUP, req.args["logGroupId"])


async def update_group(req: Req) -> dict[str, Any]:
    no_conditions(req)
    ocid = req.args["logGroupId"]
    view = await item_of(req, GROUP, ocid)
    body = req.body
    name = text_of(body, "displayName") or view["displayName"]
    allowed(req, name)
    if name != view["displayName"] and await _name_taken(
        req, GROUP, view["compartmentId"], name, ocid
    ):
        raise Problem("exists", "A log group with this name already exists in the compartment.")
    view["displayName"] = name
    if "description" in body:
        view["description"] = text_of(body, "description") or ""
    view.update(_tags(body, view))
    view["timeLastModified"] = now_text(req)
    await item_put(req.session, req.scope, GROUP, ocid, view)
    return view


async def delete_group(req: Req) -> Reply:
    no_conditions(req)
    ocid = req.args["logGroupId"]
    await item_of(req, GROUP, ocid)
    if await logs_in(req.session, req.scope, ocid):
        raise Problem("exists", "The log group still has logs. Delete them first.")
    await item_remove(req.session, req.scope, GROUP, ocid)
    return no_body(204)


async def change_group_compartment(req: Req) -> Reply:
    no_conditions(req)
    ocid = req.args["logGroupId"]
    view = await item_of(req, GROUP, ocid)
    target = text_of(req.body, "compartmentId", required=True) or ""
    if await _name_taken(req, GROUP, target, view["displayName"], ocid):
        raise Problem("exists", "A log group with this name already exists in the compartment.")
    view["compartmentId"] = target
    view["timeLastModified"] = now_text(req)
    await item_put(req.session, req.scope, GROUP, ocid, view)
    for row in await logs_in(req.session, req.scope, ocid):
        row.settings = {**row.settings, "compartmentId": target}
    await req.session.flush()
    return Reply(200)


# Logs ----------------------------------------------------------------------------------------


def _log_view(
    ocid: str,
    group: Mapping[str, Any],
    body: dict[str, Any],
    now: str,
    current: Mapping[str, Any],
) -> dict[str, Any]:
    configuration = (
        dict_of(body, "configuration")
        if "configuration" in body
        else current.get("configuration", {})
    )
    source = configuration.get("source") if isinstance(configuration, dict) else None
    source = source if isinstance(source, dict) else {}
    return {
        "id": ocid,
        "logGroupId": group["id"],
        "compartmentId": group["compartmentId"],
        "displayName": text_of(body, "displayName") or current.get("displayName", ""),
        "logType": current.get("logType", ""),
        "isEnabled": flag_of(body, "isEnabled", current.get("isEnabled", True)),
        "configuration": configuration,
        "sourceService": source.get("service"),
        "sourceResource": source.get("resource"),
        "lifecycleState": "ACTIVE",
        **_tags(body, current),
        "timeCreated": current.get("timeCreated", now),
        "timeLastModified": now,
    }


async def _log_name_taken(req: Req, group: str, name: str, own: str | None) -> bool:
    rows = await logs_in(req.session, req.scope, group)
    return any(row.name != own and row.settings.get("displayName") == name for row in rows)


async def _log_in_group(req: Req) -> CloudLogGroup:
    row = await log_of(req, req.args["logId"])
    if row.settings.get("logGroupId") != req.args["logGroupId"]:
        raise Problem("missing", "The log does not exist in this log group.")
    return row


async def create_log(req: Req) -> dict[str, Any]:
    group = await item_of(req, GROUP, req.args["logGroupId"])
    body = req.body
    name = text_of(body, "displayName", required=True) or ""
    log_type = text_of(body, "logType", required=True)
    if log_type not in ("CUSTOM", "SERVICE"):
        raise Problem("invalid", "logType must be CUSTOM or SERVICE.")
    allowed(req, name)
    if await _log_name_taken(req, group["id"], name, None):
        raise Problem("exists", "A log with this name already exists in the log group.")
    retention = retention_days(int_field(body, "retentionDuration", 30, 180, 30))
    ocid = new_id("log")
    view = _log_view(ocid, group, body, now_text(req), {"logType": log_type})
    view["retentionDuration"] = retention
    req.session.add(
        CloudLogGroup(
            cloud=CLOUD, scope=req.scope, name=ocid, settings=view, retention_days=retention
        )
    )
    await req.session.flush()
    return view


async def list_logs(req: Req) -> Reply:
    group = await item_of(req, GROUP, req.args["logGroupId"])
    rows = await logs_in(req.session, req.scope, group["id"])
    views = [dict(row.settings) for row in rows]
    views = _filtered(
        req,
        views,
        (
            ("logType", "logType"),
            ("sourceService", "sourceService"),
            ("sourceResource", "sourceResource"),
            ("displayName", "displayName"),
            ("lifecycleState", "lifecycleState"),
        ),
    )
    return paged(req, visible(req, views, lambda view: view["displayName"]), KEYS)


async def get_log(req: Req) -> dict[str, Any]:
    row = await _log_in_group(req)
    return dict(row.settings)


async def update_log(req: Req) -> dict[str, Any]:
    no_conditions(req)
    row = await _log_in_group(req)
    body = req.body
    current = dict(row.settings)
    name = text_of(body, "displayName") or current["displayName"]
    allowed(req, name)
    if name != current["displayName"] and await _log_name_taken(
        req, req.args["logGroupId"], name, row.name
    ):
        raise Problem("exists", "A log with this name already exists in the log group.")
    group = {"id": current["logGroupId"], "compartmentId": current["compartmentId"]}
    view = _log_view(row.name, group, body, now_text(req), current)
    view["displayName"] = name
    if "retentionDuration" in body:
        row.retention_days = retention_days(int_field(body, "retentionDuration", 30, 180, None))
    view["retentionDuration"] = row.retention_days
    row.settings = view
    await req.session.flush()
    return view


async def delete_log(req: Req) -> Reply:
    no_conditions(req)
    row = await _log_in_group(req)
    await req.session.delete(row)
    await req.session.flush()
    return no_body(204)


async def change_log_group(req: Req) -> Reply:
    no_conditions(req)
    row = await _log_in_group(req)
    target = await item_of(req, GROUP, text_of(req.body, "logGroupId", required=True) or "")
    if await _log_name_taken(req, target["id"], row.settings["displayName"], row.name):
        raise Problem("exists", "A log with this name already exists in the target log group.")
    row.settings = {
        **row.settings,
        "logGroupId": target["id"],
        "compartmentId": target["compartmentId"],
    }
    await req.session.flush()
    return Reply(200)


# Stored items: saved searches and unified agent configurations --------------------------------


@dataclass(frozen=True)
class Store:
    """A kind of stored item: how its view is built from a body, how its name is seen, and which
    query filters a list takes. Their wire fields are not in the facts file, so these are chosen."""

    kind: str
    ocid: str
    build: Build
    name_of: Callable[[dict[str, Any]], str]
    filters: tuple[tuple[str, str], ...]


def _saved(body: dict[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    query = _required(body, current, "query")
    lql.parse(query)
    return {
        "name": _required(body, current, "name"),
        "query": query,
        "description": text_of(body, "description")
        if "description" in body
        else current.get("description", ""),
        "compartmentId": _required(body, current, "compartmentId"),
        **_tags(body, current),
    }


def _agent(body: dict[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    configuration = (
        dict_of(body, "configuration")
        if "configuration" in body
        else current.get("configuration", {})
    )
    return {
        "displayName": _required(body, current, "displayName"),
        "compartmentId": _required(body, current, "compartmentId"),
        "logId": text_of(body, "logId") if "logId" in body else current.get("logId"),
        "logGroupId": text_of(body, "logGroupId")
        if "logGroupId" in body
        else current.get("logGroupId"),
        "isEnabled": flag_of(body, "isEnabled", current.get("isEnabled", True)),
        "configuration": configuration,
        **_tags(body, current),
    }


SAVED_STORE = Store(
    SAVED,
    "logsavedsearch",
    _saved,
    lambda view: view["name"],
    (("logSavedSearchId", "id"), ("name", "name")),
)
AGENT_STORE = Store(
    AGENT,
    "unifiedagentconfiguration",
    _agent,
    lambda view: view["displayName"],
    (
        ("log_id", "logId"),
        ("group_id", "logGroupId"),
        ("displayName", "displayName"),
        ("lifecycleState", "lifecycleState"),
    ),
)


async def store_create(req: Req, store: Store) -> dict[str, Any]:
    now = now_text(req)
    built = store.build(req.body, {})
    view = {
        "id": new_id(store.ocid),
        **built,
        "lifecycleState": "ACTIVE",
        "timeCreated": now,
        "timeLastModified": now,
    }
    allowed(req, store.name_of(view))
    await item_put(req.session, req.scope, store.kind, view["id"], view)
    return view


async def store_list(req: Req, store: Store) -> Reply:
    rows = await item_rows(req.session, req.scope, store.kind)
    views = _filtered(req, [dict(row.settings) for row in rows], store.filters)
    return paged(req, visible(req, views, store.name_of), KEYS)


async def store_get(req: Req, store: Store, ocid: str) -> dict[str, Any]:
    return await item_of(req, store.kind, ocid)


async def store_update(req: Req, store: Store, ocid: str) -> dict[str, Any]:
    no_conditions(req)
    current = await item_of(req, store.kind, ocid)
    view = {**current, **store.build(req.body, current), "timeLastModified": now_text(req)}
    allowed(req, store.name_of(view))
    await item_put(req.session, req.scope, store.kind, ocid, view)
    return view


async def store_delete(req: Req, store: Store, ocid: str) -> Reply:
    no_conditions(req)
    await item_of(req, store.kind, ocid)
    await item_remove(req.session, req.scope, store.kind, ocid)
    return no_body(204)


async def store_move(req: Req, store: Store, ocid: str) -> dict[str, Any]:
    no_conditions(req)
    current = await item_of(req, store.kind, ocid)
    view = {
        **current,
        "compartmentId": _required(req.body, current, "compartmentId"),
        "timeLastModified": now_text(req),
    }
    await item_put(req.session, req.scope, store.kind, ocid, view)
    return view


# Work requests and services ------------------------------------------------------------------


async def list_work_requests(req: Req) -> Reply:
    """No work request is made: every call here finishes when it answers. So the list is empty."""
    return paged(req, [], {})


async def list_services(req: Req) -> Reply:
    """The services that have logs in the compartment, by their source service name. Only the logs
    the key may use count. Oracle's ServiceSummary fields are not in the facts file, so only the
    name is given."""
    compartment = required_query(req, "compartmentId")
    statement = (
        select(CloudLogGroup)
        .where(
            CloudLogGroup.cloud == CLOUD,
            CloudLogGroup.scope == req.scope,
            CloudLogGroup.settings["compartmentId"].astext == compartment,
        )
        .limit(LIST_LIMIT)
    )
    rows = (await req.session.execute(statement)).scalars().all()
    usable = [
        row for row in rows if req.caller.may_use_monitor(str(row.settings.get("displayName", "")))
    ]
    names = sorted(
        {str(row.settings["sourceService"]) for row in usable if row.settings.get("sourceService")}
    )
    return Reply(200, [{"name": name} for name in names], {})
