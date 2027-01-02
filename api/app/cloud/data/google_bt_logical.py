"""Bigtable's logical views: a saved SELECT that other SQL queries read like a table.

A logical view is kept as its query text, checked when it is created or changed: it must parse, it
must name its columns, its tables and views must exist and be named in the key's prefix, and it
takes no parameters. A view is read only with SQL (google_bt_sql); ReadRows does not read it. Its
name shares one space with the table names of the instance, so a table and a view cannot share an
ID. Definer rights apply: a reader needs the view's name, not the names of the tables under it.
"""

import base64
import binascii
import re
import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_bt_cells as cells_db
from app.cloud.data import google_bt_clusters as clusters
from app.cloud.data import google_bt_sql as sql
from app.cloud.data import google_names as n
from app.cloud.data import google_sql_eval as ev
from app.cloud.data.google_bt_numbers import whole
from app.cloud.data.google_names import Scope
from app.cloud.data.google_sql_parse import parse
from app.cloud.data.tables_google import BigtableInstance, BigtableTable, BigtableView

VIEW_ID = re.compile(r"[_a-zA-Z0-9][-_.a-zA-Z0-9]{0,49}")
MAX_PAGE = 1000
DEFAULT_PAGE = 100


def _name(instance_name: str, view_id: str) -> str:
    return f"{instance_name}/logicalViews/{view_id}"


def _split(name: str) -> tuple[str, str]:
    # The routes build the name as projects/P/instances/I/logicalViews/V, with no "/" in V.
    parent, _, view_id = name.rpartition("/logicalViews/")
    return parent, view_id


def _view_json(instance_name: str, row: BigtableView) -> dict[str, Any]:
    return {
        "name": _name(instance_name, row.view_id),
        "query": row.body.get("query", ""),
        "etag": row.etag,
        "deletionProtection": row.deletion_protection,
    }


async def taken(session: AsyncSession, instance_id: int, name: str) -> bool:
    """Whether a table or a logical view of the instance already has this ID. Deleted tables
    count."""
    table = await session.scalar(
        select(BigtableTable.id).where(
            BigtableTable.instance_id == instance_id, BigtableTable.table_id == name
        )
    )
    if table is not None:
        return True
    view = await session.scalar(
        select(BigtableView.id).where(
            BigtableView.instance_id == instance_id,
            BigtableView.kind == "logical",
            BigtableView.view_id == name,
        )
    )
    return view is not None


async def _check_query(session: AsyncSession, caller: Scope, instance_id: int, query: str) -> None:
    """The query of a view must parse and check, with every name it uses in the key's prefix.

    It is checked as a view: its columns are named, and it takes no parameters.
    """
    if not query:
        raise n.bad("A logical view has a query.")
    # Depth 1: the view being made is one level of its own, as it is when it is read, so a view
    # that can be made can always be read.
    await sql.compile_plan(
        session, caller, instance_id, parse(query), ev.Env(), 1, True, strict=True
    )


async def _instance(call: Call, caller: Scope, parent: str) -> BigtableInstance:
    project, instance_id = n.instance_parts(parent)
    return await cells_db.instance_row(call.session, project, instance_id)


async def _row(session: AsyncSession, instance_id: int, view_id: str) -> BigtableView:
    row = await session.scalar(
        select(BigtableView).where(
            BigtableView.instance_id == instance_id,
            BigtableView.kind == "logical",
            BigtableView.view_id == view_id,
        )
    )
    if row is None:
        raise n.missing(f"Logical view {view_id} is not found.")
    return row


async def create_logical_view(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    parent = request.get("parent", "")
    instance = await _instance(call, caller, parent)
    view_id = request.get("logicalViewId", "")
    if not VIEW_ID.fullmatch(view_id):
        raise n.bad("A logical view ID is 1 to 50 letters, digits, dots, dashes or underscores.")
    n.allowed(caller.bigtable_prefix, view_id)
    body = request.get("logicalView") or {}
    query = str(body.get("query") or "")
    await _check_query(call.session, caller, instance.id, query)
    if await taken(call.session, instance.id, view_id):
        raise Refused("ALREADY_EXISTS", "A table or logical view with this ID already exists.", 409)
    row = BigtableView(
        instance_id=instance.id,
        kind="logical",
        view_id=view_id,
        etag=secrets.token_hex(8),
        deletion_protection=bool(body.get("deletionProtection")),
        body={"query": query},
    )
    try:
        async with call.session.begin_nested():
            call.session.add(row)
            await call.session.flush()
    except IntegrityError:
        raise Refused(
            "ALREADY_EXISTS", "A table or logical view with this ID already exists.", 409
        ) from None
    return clusters.operation(parent, "createlogicalview", "LogicalView", _view_json(parent, row))


async def get_logical_view(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    parent, view_id = _split(request.get("name", ""))
    instance = await _instance(call, caller, parent)
    n.allowed(caller.bigtable_prefix, view_id)
    return _view_json(parent, await _row(call.session, instance.id, view_id))


async def list_logical_views(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """The views the key may use, by ID, a page at a time. The page token is the last ID of a
    page."""
    parent = request.get("parent", "")
    instance = await _instance(call, caller, parent)
    size = min(whole(request.get("pageSize") or DEFAULT_PAGE, "pageSize"), MAX_PAGE)
    if size < 1:
        raise n.bad("A page is at least 1 view.")
    after = _page_token(request.get("pageToken") or "")
    stmt = (
        select(BigtableView)
        .where(BigtableView.instance_id == instance.id, BigtableView.kind == "logical")
        .order_by(BigtableView.view_id)
        .limit(size + 1)
    )
    if caller.bigtable_prefix:
        stmt = stmt.where(BigtableView.view_id.startswith(caller.bigtable_prefix, autoescape=True))
    if after:
        stmt = stmt.where(BigtableView.view_id > after)
    rows = list((await call.session.execute(stmt)).scalars())
    shown = rows[:size]
    token = _token_of(shown[-1].view_id) if len(rows) > size and shown else ""
    return {"logicalViews": [_view_json(parent, row) for row in shown], "nextPageToken": token}


def _page_token(token: str) -> str:
    if not token:
        return ""
    try:
        return base64.b64decode(token, validate=True).decode()
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise n.bad("A page token is the one this server gave.") from None


def _token_of(view_id: str) -> str:
    return base64.b64encode(view_id.encode()).decode()


async def update_logical_view(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    body = request.get("logicalView") or {}
    parent, view_id = _split(body.get("name", request.get("name", "")))
    instance = await _instance(call, caller, parent)
    n.allowed(caller.bigtable_prefix, view_id)
    row = await _row(call.session, instance.id, view_id)
    await n.lock_row_of(call.session, BigtableView, row.id)
    if body.get("etag") and body["etag"] != row.etag:
        raise Refused("ABORTED", "The view changed since it was read; read it again.", 409)
    paths = n.mask_paths(request.get("updateMask")) or ["query", "deletionProtection"]
    if "query" in paths:
        query = str(body.get("query") or "")
        await _check_query(call.session, caller, instance.id, query)
        row.body = {**row.body, "query": query}
    if "deletionProtection" in paths:
        row.deletion_protection = bool(body.get("deletionProtection"))
    row.etag = secrets.token_hex(8)
    await call.session.flush()
    return clusters.operation(parent, "updatelogicalview", "LogicalView", _view_json(parent, row))


async def delete_logical_view(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    parent, view_id = _split(request.get("name", ""))
    instance = await _instance(call, caller, parent)
    n.allowed(caller.bigtable_prefix, view_id)
    row = await _row(call.session, instance.id, view_id)
    await n.lock_row_of(call.session, BigtableView, row.id)
    if row.deletion_protection:
        raise Refused("FAILED_PRECONDITION", "Deletion protection is on for this view.", 400)
    await call.session.delete(row)
    await call.session.flush()
    return {}
