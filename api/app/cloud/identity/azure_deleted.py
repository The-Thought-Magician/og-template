"""Deleted directory objects: an application, group, user or service principal that is deleted is
kept
for 30 days, as Graph keeps it, so that a restore call can bring it back.

A snapshot is the row as JSON. A datetime is text, and a secret (bytes) is base64 in a small object.
A restore makes the row again with the same id; if another object now has its unique value (a user
principal name, an appId), the restore is refused and nothing changes.
"""

import base64
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl

from sqlalchemy import DateTime, delete, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.identity import azure_delta
from app.cloud.identity import azure_odata as odata
from app.cloud.identity.azure_lists import BAD, NOT_FOUND, request_id
from app.cloud.identity.azure_objects import group_json, sp_json, user_json
from app.cloud.identity.tables_azure import (
    EntraApp,
    EntraAppSecret,
    EntraDeletedItem,
    EntraExtensionProperty,
    EntraGroup,
    EntraServicePrincipal,
    EntraUser,
)
from app.cloud.identity.tables_azure_signin import EntraAppRedirect

KEEP = timedelta(days=30)  # Graph keeps a recently deleted item for 30 days
KINDS = {
    "applications": EntraApp,
    "groups": EntraGroup,
    "users": EntraUser,
    "servicePrincipals": EntraServicePrincipal,
}
# The rows an application takes with it, by the name the snapshot gives them.
CHILDREN = {
    "secrets": EntraAppSecret,
    "redirects": EntraAppRedirect,
    "extensions": EntraExtensionProperty,
}
NOT_KEPT = "This server keeps deleted applications, groups, users and service principals only."
NOT_FOUND_ITEM = "The deleted item does not exist, or it can no longer be restored."
CONFLICT = "Another object already has one of these values, so it cannot be restored."


def _out(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bytes):
        return {"b64": base64.b64encode(value).decode()}
    return value


def columns_of(row: Any) -> dict[str, Any]:
    """The column values of one row, as JSON can hold them."""
    return {attr.key: _out(getattr(row, attr.key)) for attr in inspect(type(row)).column_attrs}


def _in(model: Any, name: str, raw: Any) -> Any:
    if isinstance(raw, dict) and set(raw) == {"b64"}:
        return base64.b64decode(raw["b64"])
    column = inspect(model).columns[name]
    if isinstance(column.type, DateTime) and isinstance(raw, str):
        return datetime.fromisoformat(raw)
    return raw


def rebuild(model: Any, values: dict[str, Any]) -> Any:
    """A row of `model` from its snapshot values. Only columns the model has are read."""
    known = {attr.key for attr in inspect(model).column_attrs}
    return model(**{name: _in(model, name, raw) for name, raw in values.items() if name in known})


async def keep(
    call: Call, kind: str, row: Any, children: dict[str, list[Any]] | None = None
) -> None:
    """Stores the row (and its children, for an application) as a deleted item. The caller deletes
    the row."""
    snapshot = {
        "row": columns_of(row),
        "children": {
            name: [columns_of(child) for child in rows] for name, rows in (children or {}).items()
        },
    }
    call.session.add(EntraDeletedItem(id=row.id, kind=kind, snapshot=snapshot, deleted_at=call.now))
    await call.session.flush()


async def restore(call: Call, object_id: str, kind: str | None) -> Any:
    """Makes a deleted item again. `kind` limits the item to one collection; None takes any kind."""
    item = await call.session.get(EntraDeletedItem, object_id)
    if (
        item is None
        or (kind is not None and item.kind != kind)
        or item.deleted_at + KEEP <= call.now
    ):
        raise Refused(NOT_FOUND, NOT_FOUND_ITEM, 404)
    snapshot = item.snapshot
    row = rebuild(KINDS[item.kind], snapshot["row"])
    call.session.add(row)
    for name, model_child in CHILDREN.items():
        for values in snapshot.get("children", {}).get(name, []):
            call.session.add(rebuild(model_child, values))
    await call.session.delete(item)
    try:
        await call.session.flush()
    except IntegrityError:
        raise Refused(BAD, CONFLICT, 400) from None
    await azure_delta.log_change(call, item.kind, row.id)
    return row


CASTS = {
    "microsoft.graph.application": "applications",
    "microsoft.graph.group": "groups",
    "microsoft.graph.user": "users",
    "microsoft.graph.servicePrincipal": "servicePrincipals",
}
CAST_PREFIX = "microsoft.graph."
LIST_OPTIONS = frozenset({"$top", "$orderby"})
DEFAULT_TOP = 100  # Graph returns 100 objects by default
MAX_TOP = 999  # and up to 999 with $top
MAX_LISTED = 999  # without paging, a list of more items is refused
ORDER_FIELDS = frozenset({"deletedDateTime", "displayName"})


def _options(call: Call) -> dict[str, str]:
    """The query options of a list, as given. Only $top and $orderby are read; any other is
    refused."""
    options = dict(parse_qsl(call.request.query, keep_blank_values=True))
    for name in options:
        if name not in LIST_OPTIONS:
            raise Refused(
                BAD, "The deleted items list takes $top and $orderby only on this server.", 400
            )
    return options


def _top(raw: str | None) -> int:
    if raw is None:
        return DEFAULT_TOP
    if not raw.isdigit() or not 1 <= int(raw) <= MAX_TOP:
        raise Refused(BAD, f"$top must be a number from 1 to {MAX_TOP}.", 400)
    return int(raw)


def _order(raw: str | None, kind: str) -> tuple[str, bool]:
    """The field and the direction of $orderby: (field, descending). Without it, the oldest delete
    comes first."""
    if raw is None:
        return "deletedDateTime", False
    words = raw.split()
    field = words[0] if words else ""
    allowed = ORDER_FIELDS | ({"userPrincipalName"} if kind == "users" else set())
    direction = words[1] if len(words) == 2 else "asc"
    if field not in allowed or direction not in ("asc", "desc") or len(words) > 2:
        raise Refused(
            BAD,
            "$orderby takes deletedDateTime or displayName (and userPrincipalName for users), "
            "then asc or desc.",
            400,
        )
    return field, direction == "desc"


def _sort_value(item: EntraDeletedItem, field: str) -> Any:
    row = item.snapshot["row"]
    if field == "deletedDateTime":
        return item.deleted_at
    if field == "userPrincipalName":
        return row.get("user_principal_name") or ""
    return row.get("display_name") or ""


def _listed(item: EntraDeletedItem, cast: str) -> dict[str, Any]:
    """One deleted item as the list shows it: the fields the snapshot keeps, not the whole
    object."""
    row = item.snapshot["row"]
    out: dict[str, Any] = {
        "@odata.type": f"#{cast}",
        "id": row["id"],
        "displayName": row.get("display_name"),
        "deletedDateTime": odata.stamp(item.deleted_at),
    }
    if cast == "microsoft.graph.user":
        out["userPrincipalName"] = row.get("user_principal_name")
    if cast in ("microsoft.graph.application", "microsoft.graph.servicePrincipal"):
        out["appId"] = row.get("app_id")
    return out


async def _list_deleted(call: Call, cast: str) -> Response:
    if cast not in CASTS:
        raise Refused(BAD, NOT_KEPT, 400)
    options = _options(call)
    top = _top(options.get("$top"))
    field, descending = _order(options.get("$orderby"), CASTS[cast])
    rows = await call.session.execute(
        select(EntraDeletedItem).where(
            EntraDeletedItem.kind == CASTS[cast], EntraDeletedItem.deleted_at > call.now - KEEP
        )
    )
    items = sorted(
        rows.scalars(), key=lambda item: (_sort_value(item, field), item.id), reverse=descending
    )
    if len(items) > MAX_LISTED:
        raise Refused(
            BAD, "There are more deleted items than one list can hold; purge some first.", 400
        )
    values = [_listed(item, cast) for item in items[:top]]
    return odata.json_response(200, {"value": values}, request_id(call))


async def _purge(call: Call, item_id: str) -> Response:
    """Removes a deleted item for good: it cannot be restored after this. Expired items count as
    gone."""
    item = await call.session.get(EntraDeletedItem, item_id)
    if item is None or item.deleted_at + KEEP <= call.now:
        raise Refused(NOT_FOUND, NOT_FOUND_ITEM, 404)
    await call.session.delete(item)
    await call.session.flush()
    return odata.no_content(request_id(call))


async def directory_route(call: Call, parts: list[str]) -> Response:
    """`/directory/deletedItems`: the list of one kind (the type is in the address), the permanent
    delete,
    and the restore of a deleted application, group, user or service principal."""
    match (call.request.method, parts):
        case ("GET", ["deletedItems"]):
            raise Refused(
                BAD,
                "The deleted items list needs its type in the address, "
                "such as microsoft.graph.user.",
                400,
            )
        case ("GET", ["deletedItems", cast]) if cast.startswith(CAST_PREFIX):
            return await _list_deleted(call, cast)
        case ("DELETE", ["deletedItems", item_id]):
            return await _purge(call, item_id)
        case ("POST", ["deletedItems", item_id, "restore"]):
            row = await restore(call, item_id, None)
            return odata.json_response(200, await _directory_json(call, row), request_id(call))
    raise Refused("NotImplemented", "This directory call is not built on this server.", 501)


async def _directory_json(call: Call, row: Any) -> dict[str, Any]:
    """The directoryObject a restore answers with: the same shape as the collection gives for that
    kind."""
    if isinstance(row, EntraUser):
        return user_json(row)
    if isinstance(row, EntraGroup):
        return group_json(row)
    if isinstance(row, EntraServicePrincipal):
        return sp_json(row)
    from app.cloud.identity import azure_apps  # imported here: azure_apps imports this module

    return (await azure_apps.json_of(call, [row]))[0]


async def expire(session: AsyncSession, now: datetime) -> None:
    """Removes the deleted items that are older than their 30 days. Run by the background loop."""
    await session.execute(delete(EntraDeletedItem).where(EntraDeletedItem.deleted_at <= now - KEEP))
