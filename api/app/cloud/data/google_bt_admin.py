"""Bigtable's admin calls: instances, clusters, app profiles, tables and column families.

An instance has its clusters as rows, with their node counts kept as sent. Nothing is scheduled on
a real machine, so a cluster is ready when it is created. Long-running calls answer a finished
Operation with the result inside it, because there is no work left to wait for.
"""

import re
import secrets
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_bt_agg as agg
from app.cloud.data import google_bt_cells as cells_db
from app.cloud.data import google_bt_changes as changes
from app.cloud.data import google_bt_clusters as clusters
from app.cloud.data import google_bt_logical as logical
from app.cloud.data import google_names as n
from app.cloud.data.google_bt_cells import duration_micros
from app.cloud.data.google_bt_numbers import whole
from app.cloud.data.google_names import Scope
from app.cloud.data.google_values import b64, time_text
from app.cloud.data.tables_google import (
    BigtableCell,
    BigtableInstance,
    BigtableTable,
)

FAMILY_ID = re.compile(r"[-_.a-zA-Z0-9]{1,64}")
PREFIX = "type.googleapis.com/google.bigtable.admin.v2."
GRANULARITIES = ("MILLIS", "MICROS")
# A deleted table can be undeleted for this long; the sweep removes it after.
UNDELETE_WINDOW = timedelta(days=7)
# A change stream keeps its log for at most 7 days, and by default for 1 day (the default is not
# confirmed against the cloud).
MAX_RETENTION = 7 * 86_400 * 1_000_000
DEFAULT_RETENTION = 86_400 * 1_000_000
NODE_FACTORS = ("NODE_SCALING_FACTOR_1X", "NODE_SCALING_FACTOR_2X")
STORAGE = ("SSD", "HDD")


def _project_of(parent: str) -> str:
    if not parent.startswith("projects/") or "/" in parent[len("projects/") :]:
        raise n.bad("A parent is projects/PROJECT.")
    return parent[len("projects/") :]


def instance_json(row: BigtableInstance) -> dict[str, Any]:
    return {
        "name": f"projects/{row.project}/instances/{row.instance_id}",
        "displayName": row.display_name,
        "state": "READY",
        "type": row.type_,
        "edition": row.edition,
        "labels": dict(row.labels or {}),
        "tags": dict(row.tags or {}),
        "createTime": time_text(row.create_time),
    }


def table_json(instance: BigtableInstance, table: BigtableTable) -> dict[str, Any]:
    return {
        "name": (
            f"projects/{instance.project}/instances/{instance.instance_id}/tables/{table.table_id}"
        ),
        "granularity": table.granularity,
        "columnFamilies": table.column_families or {},
        "deletionProtection": table.deletion_protection,
        **_stream_json(table),
    }


def _stream_json(table: BigtableTable) -> dict[str, Any]:
    if table.change_stream_retention is None:
        return {}
    return {"changeStreamConfig": {"retentionPeriod": _seconds_text(table.change_stream_retention)}}


def _seconds_text(kept: int) -> str:
    """Micros as a Duration in JSON form, such as 86400s or 1.5s."""
    return f"{kept / 1_000_000:.6f}".rstrip("0").rstrip(".") + "s"


def _retention(config: dict[str, Any] | None) -> int | None:
    """The change stream config as the kept micros. No config (null) means streams are off."""
    if config is None:
        return None
    if not isinstance(config, dict):
        raise n.bad("A change stream config is an object with retentionPeriod.")
    period = config.get("retentionPeriod")
    kept = duration_micros(period) if period is not None else DEFAULT_RETENTION
    if not 0 < kept <= MAX_RETENTION:
        raise n.bad("A change stream keeps its log for more than 0 and at most 7 days.")
    return kept


async def _set_stream(
    session: AsyncSession, table: BigtableTable, config: dict[str, Any] | None
) -> None:
    table.change_stream_retention = _retention(config)
    if table.change_stream_retention is None:
        await changes.drop_all(session, table)


def _check_rule(rule: Any, depth: int = 0) -> None:
    """A GC rule: one of maxNumVersions, maxAge, intersection or union, nested at most 5 deep."""
    if depth > 5 or not isinstance(rule, dict) or len(rule) != 1:
        raise n.bad("A GC rule has one kind, nested at most 5 levels deep.")
    ((kind, body),) = rule.items()
    if kind == "maxNumVersions":
        if whole(body, "maxNumVersions") < 1:
            raise n.bad("maxNumVersions is at least 1.")
    elif kind == "maxAge":
        duration_micros(body)
    elif kind in ("intersection", "union"):
        for sub in (body or {}).get("rules", []):
            _check_rule(sub, depth + 1)
    else:
        raise n.bad("A GC rule is maxNumVersions, maxAge, intersection or union.")


def _family_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """A column family as kept: its GC rule, and its value type, raw or an Int64 aggregate."""
    if not isinstance(spec, dict):
        raise n.bad("A column family is an object.")
    out: dict[str, Any] = {}
    if spec.get("gcRule") is not None:
        _check_rule(spec["gcRule"])
        out["gcRule"] = spec["gcRule"]
    if spec.get("valueType"):
        out["valueType"] = agg.check_value_type(spec["valueType"])
    return out


def _families(given: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for family_id, spec in given.items():
        if not FAMILY_ID.fullmatch(family_id):
            raise n.bad(
                "A column family ID is 1 to 64 letters, digits, dots, dashes or underscores."
            )
        out[family_id] = _family_spec(spec or {})
    return out


def _refuse_table_extras(body: dict[str, Any]) -> None:
    if body.get("automatedBackupPolicy"):
        raise clusters.unbuilt("Automated backups")


async def create_instance(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    parent = request.get("parent", "")
    project = _project_of(parent)
    instance_id = n.check_instance_id(request.get("instanceId", ""))
    n.allowed(caller.bigtable_prefix, instance_id)
    body = request.get("instance") or {}
    cluster_specs = request.get("clusters") or {}
    if not cluster_specs:
        raise n.bad("An instance needs at least one cluster.")
    existing = await call.session.scalar(
        select(BigtableInstance.id).where(
            BigtableInstance.project == project, BigtableInstance.instance_id == instance_id
        )
    )
    if existing is not None:
        raise Refused("ALREADY_EXISTS", "An instance with that ID already exists.", 409)
    row = BigtableInstance(
        project=project,
        instance_id=instance_id,
        display_name=body.get("displayName") or instance_id,
        type_=body.get("type") or "PRODUCTION",
        edition=body.get("edition") or "EDITION_UNSPECIFIED",
        labels=dict(body.get("labels") or {}),
        tags=dict(body.get("tags") or {}),
        create_time=call.now,
    )
    await cells_db.add_new(call.session, row, "An instance with that ID already exists.")
    for cluster_id, spec in cluster_specs.items():
        await clusters.add_cluster(call.session, row, cluster_id, spec or {})
    return clusters.operation(parent, f"create-{instance_id}", "Instance", instance_json(row))


async def get_instance(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    return instance_json(await clusters.instance_of(call.session, request.get("name", ""), caller))


async def list_instances(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    project = _project_of(request.get("parent", ""))
    stmt = select(BigtableInstance).where(BigtableInstance.project == project)
    # The door refuses a key with no Bigtable prefix, so every key here has one ("" is every name).
    stmt = stmt.where(
        BigtableInstance.instance_id.startswith(caller.bigtable_prefix or "", autoescape=True)
    )
    rows = await n.listed(call.session, stmt.order_by(BigtableInstance.instance_id), "instances")
    return {"instances": [instance_json(r) for r in rows], "failedLocations": []}


async def update_instance(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    row = await clusters.instance_of(call.session, request.get("name", ""), caller)
    _apply_instance(row, request)
    return instance_json(row)


async def partial_update_instance(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    row = await clusters.instance_of(
        call.session, (request.get("instance") or {}).get("name", ""), caller
    )
    paths = n.mask_paths(request.get("updateMask"))
    body = request.get("instance") or {}
    _apply_instance(row, {k: body[k] for k in body if not paths or _wanted(k, paths)})
    return clusters.operation(
        f"projects/{row.project}", f"update-{row.instance_id}", "Instance", instance_json(row)
    )


def _wanted(key: str, paths: list[str]) -> bool:
    return key in paths or key.replace("_", "") in [p.replace("_", "") for p in paths]


def _apply_instance(row: BigtableInstance, body: dict[str, Any]) -> None:
    if "displayName" in body:
        row.display_name = body["displayName"]
    if "labels" in body:
        row.labels = dict(body["labels"] or {})
    if "tags" in body:
        row.tags = dict(body["tags"] or {})
    if "type" in body:
        row.type_ = body["type"]
    if "edition" in body:
        row.edition = body["edition"]


async def delete_instance(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    row = await clusters.instance_of(call.session, request.get("name", ""), caller)
    await call.session.execute(
        delete(BigtableCell).where(
            BigtableCell.table_id.in_(
                select(BigtableTable.id).where(BigtableTable.instance_id == row.id)
            )
        )
    )
    await call.session.delete(row)
    await call.session.flush()
    return {}


async def _table(
    session: AsyncSession, caller: Scope, name: str
) -> tuple[BigtableInstance, BigtableTable]:
    return await cells_db.table_row(session, caller, name)


async def create_table(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    parent = request.get("parent", "")
    instance = await clusters.instance_of(call.session, parent, caller)
    table_id = n.check_table_id(request.get("tableId", ""))
    n.allowed(caller.bigtable_prefix, table_id)
    body = request.get("table") or {}
    _refuse_table_extras(body)
    granularity = body.get("granularity") or "MILLIS"
    if granularity == "TIMESTAMP_GRANULARITY_UNSPECIFIED":
        granularity = "MILLIS"
    if granularity not in GRANULARITIES:
        raise n.bad("Granularity is MILLIS or MICROS.")
    exists = await call.session.scalar(
        select(BigtableTable.id).where(
            BigtableTable.instance_id == instance.id, BigtableTable.table_id == table_id
        )
    )
    if exists is not None or await logical.taken(call.session, instance.id, table_id):
        raise Refused("ALREADY_EXISTS", "A table or logical view with that ID already exists.", 409)
    row = BigtableTable(
        instance_id=instance.id,
        table_id=table_id,
        granularity=granularity,
        column_families=_families(body.get("columnFamilies") or {}),
        deletion_protection=bool(body.get("deletionProtection")),
        create_time=call.now,
        change_stream_retention=_retention(body.get("changeStreamConfig")),
    )
    try:
        # A savepoint, so that two creates of one ID race to a 409 and not to a server error.
        async with call.session.begin_nested():
            call.session.add(row)
            await call.session.flush()
    except IntegrityError:
        raise Refused("ALREADY_EXISTS", "A table with that ID already exists.", 409) from None
    return table_json(instance, row)


async def get_table(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    instance, table = await _table(call.session, caller, request.get("name", ""))
    return table_json(instance, table)


async def list_tables(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    instance = await clusters.instance_of(call.session, request.get("parent", ""), caller)
    stmt = select(BigtableTable).where(
        BigtableTable.instance_id == instance.id, BigtableTable.deleted_at.is_(None)
    )
    stmt = stmt.where(
        BigtableTable.table_id.startswith(caller.bigtable_prefix or "", autoescape=True)
    )
    rows = await n.listed(call.session, stmt.order_by(BigtableTable.table_id), "tables")
    return {"tables": [table_json(instance, r) for r in rows], "nextPageToken": ""}


async def update_table(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    body = request.get("table") or {}
    instance, table = await _table(call.session, caller, body.get("name", ""))
    _refuse_table_extras(body)
    # Without a mask, each field sent is a field to change; a field this server cannot change is
    # refused.
    paths = n.mask_paths(request.get("updateMask")) or [k for k in body if k != "name"]
    allowed = (
        "deletion_protection",
        "deletionProtection",
        "change_stream_config",
        "changeStreamConfig",
    )
    if any(p not in allowed for p in paths):
        raise clusters.unbuilt(
            "Changing that table field here (column families use ModifyColumnFamilies)"
        )
    if "deletionProtection" in body:
        table.deletion_protection = bool(body["deletionProtection"])
    if "changeStreamConfig" in body:
        await _set_stream(call.session, table, body["changeStreamConfig"])
    await call.session.flush()
    return clusters.operation(
        f"projects/{instance.project}",
        f"table-{table.table_id}",
        "Table",
        table_json(instance, table),
    )


async def delete_table(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """Marks the table deleted. Its cells stay for 7 days, so UndeleteTable can bring it back."""
    instance, table = await _table(call.session, caller, request.get("name", ""))
    if table.deletion_protection:
        raise Refused(
            "FAILED_PRECONDITION",
            "Deletion protection is on for this table. Turn it off first.",
            400,
        )
    table.deleted_at = call.now
    await call.session.flush()
    return {}


async def _deleted_table(
    session: AsyncSession, caller: Scope, name: str
) -> tuple[BigtableInstance, BigtableTable]:
    """A table that was deleted and is still inside the undelete window."""
    project, instance_id, table_id = n.table_parts(name)
    n.allowed(caller.bigtable_prefix, table_id)
    instance = await cells_db.instance_row(session, project, instance_id)
    table = await session.scalar(
        select(BigtableTable).where(
            BigtableTable.instance_id == instance.id,
            BigtableTable.table_id == table_id,
            BigtableTable.deleted_at.is_not(None),
        )
    )
    if table is None:
        raise n.missing(f"No deleted table {name} is waiting to be undeleted.")
    return instance, table


async def undelete_table(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    instance, table = await _deleted_table(call.session, caller, request.get("name", ""))
    if table.deleted_at is None or table.deleted_at + UNDELETE_WINDOW <= call.now:
        raise Refused(
            "FAILED_PRECONDITION",
            "This table was deleted more than 7 days ago, so it cannot be undeleted.",
            400,
        )
    table.deleted_at = None
    await call.session.flush()
    return clusters.operation(
        f"projects/{instance.project}",
        f"table-{table.table_id}",
        "Table",
        table_json(instance, table),
    )


async def sweep_tables(session: AsyncSession, now: datetime) -> None:
    """Removes the tables deleted more than 7 days ago; their cells go with them."""
    await session.execute(
        delete(BigtableTable).where(
            BigtableTable.deleted_at.is_not(None),
            BigtableTable.deleted_at + UNDELETE_WINDOW <= now,
        )
    )


async def modify_column_families(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    instance, table = await _table(call.session, caller, request.get("name", ""))
    await n.lock_row_of(call.session, BigtableTable, table.id)
    families = dict(table.column_families or {})
    for change in request.get("modifications") or []:
        family = change.get("id", "")
        if not FAMILY_ID.fullmatch(family):
            raise n.bad(
                "A column family ID is 1 to 64 letters, digits, dots, dashes or underscores."
            )
        if "create" in change:
            if family in families:
                raise Refused("ALREADY_EXISTS", f"Column family {family} exists.", 409)
            families[family] = _family_spec(change["create"] or {})
        elif "update" in change:
            if family not in families:
                raise n.missing(f"Column family {family} is not found.")
            spec = dict(change["update"] or {})
            paths = n.mask_paths(change.get("updateMask")) or ["gc_rule"]
            current = dict(families[family])
            if any(p.replace("_", "").lower() in ("gcrule",) for p in paths) and "gcRule" in spec:
                current["gcRule"] = spec["gcRule"]
            families[family] = _family_spec(current)
        elif change.get("drop"):
            if family not in families:
                raise n.missing(f"Column family {family} is not found.")
            del families[family]
            await call.session.execute(
                delete(BigtableCell).where(
                    BigtableCell.table_id == table.id, BigtableCell.family == family
                )
            )
        else:
            raise n.bad("A modification is create, update or drop.")
    table.column_families = families
    await call.session.flush()
    return table_json(instance, table)


async def drop_row_range(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    _, table = await _table(call.session, caller, request.get("name", ""))
    if request.get("deleteAllDataFromTable"):
        await call.session.execute(delete(BigtableCell).where(BigtableCell.table_id == table.id))
        return {}
    prefix = b64(request.get("rowKeyPrefix", ""))
    if not prefix:
        raise n.bad("A drop names a row key prefix, or deleteAllDataFromTable.")
    await call.session.execute(
        delete(BigtableCell).where(
            BigtableCell.table_id == table.id,
            func.substr(BigtableCell.row_key, 1, len(prefix)) == prefix,
        )
    )
    return {}


async def check_consistency(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    await _table(call.session, caller, request.get("name", ""))
    return {"consistent": True}


async def generate_consistency_token(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    await _table(call.session, caller, request.get("name", ""))
    return {"consistencyToken": secrets.token_urlsafe(24)}
