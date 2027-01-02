"""Bigtable authorized views and schema bundles: their admin calls, and the subset an authorized
view
reads through.

An authorized view shows a part of one table: the rows that start with one of its row prefixes,
and the column families and qualifiers it names. A read through the view (ReadRows with
authorizedViewName) applies that subset; a write through a view is refused, because this server
keeps no separate write rules for views. Logical views are in `google_bt_logical.py`; materialized
views run SQL kept up to date in the background, so they are refused by name.
"""

import base64
import re
import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_bt_cells as cells_db
from app.cloud.data import google_bt_clusters as clusters
from app.cloud.data import google_names as n
from app.cloud.data.google_bt_filters import Cell
from app.cloud.data.google_names import Scope
from app.cloud.data.google_values import b64 as _b64
from app.cloud.data.tables_google import (
    BigtableSchemaBundle,
    BigtableTable,
    BigtableView,
)

FAMILY = re.compile(r"[-_.a-zA-Z0-9]{1,64}")
VIEW_ID = re.compile(r"[_a-zA-Z0-9][-_.a-zA-Z0-9]{0,49}")
BUNDLE_ID = re.compile(r"[_a-zA-Z0-9][-_.a-zA-Z0-9]{0,49}")


def _view_name(table_name: str, view_id: str) -> str:
    return f"{table_name}/authorizedViews/{view_id}"


def _bundle_name(table_name: str, bundle_id: str) -> str:
    return f"{table_name}/schemaBundles/{bundle_id}"


def _subset(body: dict[str, Any]) -> dict[str, Any]:
    """The subset of a view, checked: row prefixes and family subsets, as base64 text."""
    subset = body.get("subsetView")
    if not isinstance(subset, dict):
        raise n.bad("An authorized view needs a subset view.")
    for prefix in subset.get("rowPrefixes", []):
        _b64(prefix)
    families = subset.get("familySubsets") or {}
    if not isinstance(families, dict):
        raise n.bad("The family subsets of a view are a map.")
    for family, spec in families.items():
        if FAMILY.fullmatch(family) is None:
            raise n.bad("A column family of a view has a name that is not valid.")
        if not isinstance(spec, dict):
            raise n.bad("A family subset of a view is an object.")
        for qualifier in spec.get("qualifiers", []) + spec.get("qualifierPrefixes", []):
            _b64(qualifier)
    return subset


def row_allowed(subset: dict[str, Any], row_key: bytes) -> bool:
    """Whether a row is in the view: no prefixes means every row."""
    prefixes = [_b64(p) for p in subset.get("rowPrefixes", [])]
    return not prefixes or any(row_key.startswith(p) for p in prefixes)


def cells_allowed(subset: dict[str, Any], cells: list[Cell]) -> list[Cell]:
    """The cells a view shows. A family not named is not shown; a family with neither qualifiers
    nor qualifier prefixes shows all its qualifiers."""
    families = subset.get("familySubsets") or {}
    out: list[Cell] = []
    for cell in cells:
        spec = families.get(cell.family)
        if spec is None:
            continue
        exact = {_b64(q) for q in spec.get("qualifiers", [])}
        prefixes = [_b64(p) for p in spec.get("qualifierPrefixes", [])]
        if not exact and not prefixes:
            out.append(cell)
        elif cell.qualifier in exact or any(cell.qualifier.startswith(p) for p in prefixes):
            out.append(cell)
    return out


async def view_table(
    session: AsyncSession, caller: Scope, name: str
) -> tuple[BigtableTable, dict[str, Any]]:
    """The table a view reads, and the view's subset."""
    table_name, _, view_id = name.rpartition("/authorizedViews/")
    _, table = await cells_db.table_row(session, caller, table_name)
    row = await _view_row(session, table, view_id)
    return table, row.body["subsetView"]


async def _view_row(session: AsyncSession, table: BigtableTable, view_id: str) -> BigtableView:
    instance_id = table.instance_id
    row = await session.scalar(
        select(BigtableView).where(
            BigtableView.instance_id == instance_id,
            BigtableView.kind == "authorized",
            BigtableView.view_id == view_id,
            BigtableView.body["tableId"].astext == table.table_id,
        )
    )
    if row is None:
        raise n.missing(f"Authorized view {view_id} is not found.")
    return row


def _view_json(table_name: str, row: BigtableView) -> dict[str, Any]:
    body = {k: v for k, v in row.body.items() if k != "tableId"}
    return {
        **body,
        "name": _view_name(table_name, row.view_id),
        "etag": row.etag,
        "deletionProtection": row.deletion_protection,
    }


async def create_authorized_view(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    table_name = request.get("parent", "")
    _, table = await cells_db.table_row(call.session, caller, table_name)
    view_id = request.get("authorizedViewId", "")
    if not VIEW_ID.fullmatch(view_id):
        raise n.bad("A view ID is 1 to 50 letters, digits, dots, dashes or underscores.")
    body = request.get("authorizedView") or {}
    subset = _subset(body)
    if await _exists(call.session, table.instance_id, view_id):
        raise Refused("ALREADY_EXISTS", "A view with this ID already exists.", 409)
    etag = secrets.token_hex(8)
    row = BigtableView(
        instance_id=table.instance_id,
        kind="authorized",
        view_id=view_id,
        etag=etag,
        deletion_protection=bool(body.get("deletionProtection")),
        body={"tableId": table.table_id, "subsetView": subset},
    )
    await cells_db.add_new(call.session, row, "A view with this ID already exists.")
    return clusters.operation(
        table_name, "createview", "AuthorizedView", _view_json(table_name, row)
    )


async def _exists(session: AsyncSession, instance_id: int, view_id: str) -> bool:
    found = await session.scalar(
        select(BigtableView.id).where(
            BigtableView.instance_id == instance_id,
            BigtableView.kind == "authorized",
            BigtableView.view_id == view_id,
        )
    )
    return found is not None


async def get_authorized_view(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    table_name, view_id = _split(name)
    _, table = await cells_db.table_row(call.session, caller, table_name)
    row = await _view_row(call.session, table, view_id)
    return _view_json(table_name, row)


def _split(name: str) -> tuple[str, str]:
    # The routes build the name as .../tables/T/authorizedViews/V, with no "/" in V.
    table_name, _, view_id = name.rpartition("/authorizedViews/")
    return table_name, view_id


async def list_authorized_views(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    table_name = request.get("parent", "")
    _, table = await cells_db.table_row(call.session, caller, table_name)
    rows = await n.listed(
        call.session,
        select(BigtableView)
        .where(
            BigtableView.instance_id == table.instance_id,
            BigtableView.kind == "authorized",
            BigtableView.body["tableId"].astext == table.table_id,
        )
        .order_by(BigtableView.view_id),
        "authorized views",
    )
    return {"authorizedViews": [_view_json(table_name, row) for row in rows], "nextPageToken": ""}


async def update_authorized_view(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    body = request.get("authorizedView") or {}
    table_name, view_id = _split(body.get("name", request.get("name", "")))
    _, table = await cells_db.table_row(call.session, caller, table_name)
    row = await _view_row(call.session, table, view_id)
    await n.lock_row_of(call.session, BigtableView, row.id)
    # A stale etag means the view changed since it was read: refused, as the schema bundle is.
    if body.get("etag") and body["etag"] != row.etag:
        raise Refused("ABORTED", "The authorized view changed since it was read.", 409)
    paths = _paths(request)
    if "subsetView" in paths or not paths:
        row.body = {**row.body, "subsetView": _subset(body)}
    if "deletionProtection" in paths:
        row.deletion_protection = bool(body.get("deletionProtection"))
    row.etag = secrets.token_hex(8)
    await call.session.flush()
    return clusters.operation(
        table_name, "updateview", "AuthorizedView", _view_json(table_name, row)
    )


def _paths(request: dict[str, Any]) -> list[str]:
    mask = request.get("updateMask") or []
    if isinstance(mask, str):
        return [p for p in mask.split(",") if p]
    if isinstance(mask, dict):
        return list(mask.get("paths") or mask.get("fieldPaths") or [])
    return list(mask)


async def delete_authorized_view(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    table_name, view_id = _split(request.get("name", ""))
    _, table = await cells_db.table_row(call.session, caller, table_name)
    row = await _view_row(call.session, table, view_id)
    if row.deletion_protection:
        raise Refused("FAILED_PRECONDITION", "Deletion protection is on for this view.", 400)
    await call.session.delete(row)
    await call.session.flush()
    return {}


# Schema bundles: the descriptor bytes of a table's protocol buffer schema, kept as sent.


async def _bundle_row(
    session: AsyncSession, table: BigtableTable, bundle_id: str
) -> BigtableSchemaBundle:
    row = await session.scalar(
        select(BigtableSchemaBundle).where(
            BigtableSchemaBundle.table_id == table.id,
            BigtableSchemaBundle.bundle_id == bundle_id,
        )
    )
    if row is None:
        raise n.missing(f"Schema bundle {bundle_id} is not found.")
    return row


def _bundle_json(table_name: str, row: BigtableSchemaBundle) -> dict[str, Any]:
    return {
        "name": _bundle_name(table_name, row.bundle_id),
        "protoSchema": {"protoDescriptors": base64.b64encode(row.proto).decode("ascii")},
        "etag": row.etag,
    }


def _bundle_bytes(body: dict[str, Any]) -> bytes:
    schema = body.get("protoSchema")
    if not isinstance(schema, dict) or not isinstance(schema.get("protoDescriptors"), str):
        raise n.bad("A schema bundle has a proto schema with its descriptors.")
    raw = _b64(schema["protoDescriptors"])
    if not raw or len(raw) > 10 * 1024 * 1024:
        raise n.bad("The descriptors of a schema bundle are 1 byte to 10 MiB.")
    return raw


async def create_schema_bundle(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    table_name = request.get("parent", "")
    _, table = await cells_db.table_row(call.session, caller, table_name)
    bundle_id = request.get("schemaBundleId", "")
    if not BUNDLE_ID.fullmatch(bundle_id):
        raise n.bad("A schema bundle ID is 1 to 50 letters, digits, dots, dashes or underscores.")
    body = request.get("schemaBundle") or {}
    proto = _bundle_bytes(body)
    found = await call.session.scalar(
        select(BigtableSchemaBundle.id).where(
            BigtableSchemaBundle.table_id == table.id,
            BigtableSchemaBundle.bundle_id == bundle_id,
        )
    )
    if found is not None:
        raise Refused("ALREADY_EXISTS", "A schema bundle with this ID already exists.", 409)
    row = BigtableSchemaBundle(
        table_id=table.id, bundle_id=bundle_id, proto=proto, etag=secrets.token_hex(8)
    )
    await cells_db.add_new(call.session, row, "A schema bundle with this ID already exists.")
    return clusters.operation(
        table_name, "createbundle", "SchemaBundle", _bundle_json(table_name, row)
    )


async def get_schema_bundle(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    table_name, bundle_id = _split_bundle(request.get("name", ""))
    _, table = await cells_db.table_row(call.session, caller, table_name)
    return _bundle_json(table_name, await _bundle_row(call.session, table, bundle_id))


def _split_bundle(name: str) -> tuple[str, str]:
    # The routes build the name as .../tables/T/schemaBundles/B, with no "/" in B.
    table_name, _, bundle_id = name.rpartition("/schemaBundles/")
    return table_name, bundle_id


async def list_schema_bundles(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    table_name = request.get("parent", "")
    _, table = await cells_db.table_row(call.session, caller, table_name)
    rows = await n.listed(
        call.session,
        select(BigtableSchemaBundle)
        .where(BigtableSchemaBundle.table_id == table.id)
        .order_by(BigtableSchemaBundle.bundle_id),
        "schema bundles",
    )
    return {"schemaBundles": [_bundle_json(table_name, row) for row in rows], "nextPageToken": ""}


async def update_schema_bundle(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    body = request.get("schemaBundle") or {}
    table_name, bundle_id = _split_bundle(body.get("name", request.get("name", "")))
    _, table = await cells_db.table_row(call.session, caller, table_name)
    row = await _bundle_row(call.session, table, bundle_id)
    await n.lock_row_of(call.session, BigtableSchemaBundle, row.id)
    if body.get("etag") and body["etag"] != row.etag:
        raise Refused("ABORTED", "The schema bundle changed since it was read.", 409)
    row.proto = _bundle_bytes(body)
    row.etag = secrets.token_hex(8)
    await call.session.flush()
    return clusters.operation(
        table_name, "updatebundle", "SchemaBundle", _bundle_json(table_name, row)
    )


async def delete_schema_bundle(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    table_name, bundle_id = _split_bundle(request.get("name", ""))
    _, table = await cells_db.table_row(call.session, caller, table_name)
    await call.session.delete(await _bundle_row(call.session, table, bundle_id))
    await call.session.flush()
    return {}
