"""Bigtable snapshots, backups and the tables restored from them.

A snapshot or a backup is a copy of a table's cells at one time, kept in our Postgres until its
expiry time; a sweep removes it after that. Creating a table from a snapshot, restoring a table
from a backup and copying a backup all copy the cells again, so the copy is its own. Backups are
kept for the time the client asks, and the copy is the only copy there is: losing the database
loses them too.
"""

import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, insert, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_bt_admin as admin
from app.cloud.data import google_bt_cells as cells_db
from app.cloud.data import google_bt_clusters as clusters
from app.cloud.data import google_names as n
from app.cloud.data import google_values as v
from app.cloud.data.google_names import Scope
from app.cloud.data.tables_google import (
    BigtableCell,
    BigtableCluster,
    BigtableCopy,
    BigtableCopyCell,
    BigtableInstance,
    BigtableTable,
)

# A backup is kept at most this long (Google's limit as we know it; see the docs).
MAX_BACKUP = timedelta(days=90)
DEFAULT_SNAPSHOT_TTL = "86400s"
CLUSTER = re.compile(r"(projects/[^/]+/instances/[^/]+/clusters/[^/]+)")
SNAPSHOT = re.compile(r"(.+/clusters/[^/]+)/snapshots/([^/]+)")
BACKUP = re.compile(r"(.+/clusters/[^/]+)/backups/([^/]+)")
COPY_COLUMNS = ["copy_id", "row_key", "family", "qualifier", "ts", "value", "labels"]


def _cluster_parts(name: str) -> tuple[str, str, str]:
    found = re.fullmatch(r"projects/([^/]+)/instances/([^/]+)/clusters/([^/]+)", name)
    if found is None:
        raise n.bad("A cluster name is projects/P/instances/I/clusters/C.")
    return found.group(1), found.group(2), found.group(3)


async def _cluster_of(
    session: AsyncSession, caller: Scope, name: str
) -> tuple[BigtableInstance, BigtableCluster]:
    project, instance_id, cluster_id = _cluster_parts(name)
    n.allowed(caller.bigtable_prefix, instance_id)
    instance = await cells_db.instance_row(session, project, instance_id)
    cluster = await session.scalar(
        select(BigtableCluster).where(
            BigtableCluster.instance_id == instance.id,
            BigtableCluster.cluster_id == cluster_id,
        )
    )
    if cluster is None:
        raise n.missing(f"Cluster {name} is not found.")
    return instance, cluster


async def _copy(
    session: AsyncSession, instance: BigtableInstance, kind: str, name: str
) -> BigtableCopy:
    row = await session.scalar(
        select(BigtableCopy).where(BigtableCopy.kind == kind, BigtableCopy.name == name)
    )
    if row is None or row.instance_id != instance.id:
        raise n.missing(f"{kind.capitalize()} {name} is not found.")
    return row


async def _new_copy(
    session: AsyncSession,
    instance: BigtableInstance,
    kind: str,
    name: str,
    source: str,
    table_json: dict[str, Any],
    now: datetime,
    expire: datetime | None,
) -> BigtableCopy:
    taken = await session.scalar(
        select(BigtableCopy.id).where(BigtableCopy.kind == kind, BigtableCopy.name == name)
    )
    if taken is not None:
        raise Refused("ALREADY_EXISTS", f"A {kind} with this ID already exists.", 409)
    row = BigtableCopy(
        kind=kind,
        name=name,
        instance_id=instance.id,
        source_table=source,
        table_json=table_json,
        create_time=now,
        expire_time=expire,
        state="READY",
    )
    await cells_db.add_new(session, row, f"A {kind} with this ID already exists.")
    return row


def _table_json(table: BigtableTable) -> dict[str, Any]:
    return {"columnFamilies": table.column_families or {}, "granularity": table.granularity}


async def _copy_cells_from_table(session: AsyncSession, table: BigtableTable, copy_id: int) -> None:
    stmt = insert(BigtableCopyCell).from_select(
        COPY_COLUMNS,
        select(
            literal(copy_id),
            BigtableCell.row_key,
            BigtableCell.family,
            BigtableCell.qualifier,
            BigtableCell.ts,
            BigtableCell.value,
            BigtableCell.labels,
        ).where(BigtableCell.table_id == table.id),
    )
    await session.execute(stmt)


async def _copy_cells_between(session: AsyncSession, source_id: int, copy_id: int) -> None:
    stmt = insert(BigtableCopyCell).from_select(
        COPY_COLUMNS,
        select(
            literal(copy_id),
            BigtableCopyCell.row_key,
            BigtableCopyCell.family,
            BigtableCopyCell.qualifier,
            BigtableCopyCell.ts,
            BigtableCopyCell.value,
            BigtableCopyCell.labels,
        ).where(BigtableCopyCell.copy_id == source_id),
    )
    await session.execute(stmt)


async def _copy_into_table(session: AsyncSession, table: BigtableTable, copy_id: int) -> None:
    stmt = insert(BigtableCell).from_select(
        ["table_id", "row_key", "family", "qualifier", "ts", "value", "labels"],
        select(
            literal(table.id),
            BigtableCopyCell.row_key,
            BigtableCopyCell.family,
            BigtableCopyCell.qualifier,
            BigtableCopyCell.ts,
            BigtableCopyCell.value,
            BigtableCopyCell.labels,
        ).where(BigtableCopyCell.copy_id == copy_id),
    )
    await session.execute(stmt)


async def _new_table(
    session: AsyncSession,
    instance: BigtableInstance,
    table_id: str,
    body: dict[str, Any],
    now: datetime,
) -> BigtableTable:
    n.check_table_id(table_id)
    taken = await session.scalar(
        select(BigtableTable.id).where(
            BigtableTable.instance_id == instance.id, BigtableTable.table_id == table_id
        )
    )
    if taken is not None:
        raise Refused("ALREADY_EXISTS", "A table with this ID already exists.", 409)
    table = BigtableTable(
        instance_id=instance.id,
        table_id=table_id,
        granularity=body.get("granularity", "MILLIS"),
        column_families=body.get("columnFamilies") or {},
        deletion_protection=False,
        create_time=now,
    )
    await cells_db.add_new(session, table, "A table with this ID already exists.")
    return table


def _snapshot_json(instance: BigtableInstance, row: BigtableCopy, name: str) -> dict[str, Any]:
    return {
        "name": name,
        "sourceTable": {"name": row.source_table},
        "dataSizeBytes": "0",
        "createTime": v.time_text(row.create_time),
        "deleteTime": v.time_text(row.expire_time) if row.expire_time else None,
        "state": row.state,
    }


def _backup_json(row: BigtableCopy, name: str) -> dict[str, Any]:
    return {
        "name": name,
        "sourceTable": row.source_table,
        "expireTime": v.time_text(row.expire_time) if row.expire_time else None,
        "startTime": v.time_text(row.create_time),
        "endTime": v.time_text(row.create_time),
        "state": row.state,
    }


def _ttl_expire(call: Call, text_value: str) -> datetime:
    micros = cells_db.duration_micros(text_value)
    if micros <= 0:
        raise n.bad("A time to live is a positive duration.")
    return call.now + timedelta(microseconds=micros)


# Snapshots.


async def snapshot_table(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    table_name = request.get("name", "")
    instance, table = await cells_db.table_row(call.session, caller, table_name)
    cluster_name = request.get("cluster", "")
    _, cluster = await _cluster_of(call.session, caller, cluster_name)
    if cluster.instance_id != instance.id:
        raise n.bad("A snapshot is kept in a cluster of the table's own instance.")
    snap_id = request.get("snapshotId", "")
    n.check_table_id(snap_id)
    name = f"{cluster_name}/snapshots/{snap_id}"
    expire = _ttl_expire(call, request.get("ttl") or DEFAULT_SNAPSHOT_TTL)
    row = await _new_copy(
        call.session, instance, "snapshot", name, table_name, _table_json(table), call.now, expire
    )
    await _copy_cells_from_table(call.session, table, row.id)
    await call.session.flush()
    return clusters.operation(
        cluster_name, "snapshot", "Snapshot", _snapshot_json(instance, row, name)
    )


async def _snapshot_row(
    session: AsyncSession, caller: Scope, name: str
) -> tuple[BigtableInstance, BigtableCopy]:
    found = SNAPSHOT.fullmatch(name)
    if found is None:
        raise n.bad("A snapshot name is .../clusters/C/snapshots/S.")
    instance, _ = await _cluster_of(session, caller, found.group(1))
    n.allowed(caller.bigtable_prefix, instance.instance_id)
    row = await _copy(session, instance, "snapshot", name)
    _allowed_source(caller, row)
    return instance, row


def _allowed_source(caller: Scope, row: BigtableCopy) -> None:
    """A copy is kept for the table it copies, so the key's prefix is checked on that table too."""
    n.allowed(caller.bigtable_prefix, n.table_parts(row.source_table)[2])


def _may_see(caller: Scope, row: BigtableCopy) -> bool:
    """The door refuses a key with no Bigtable prefix, so a listed copy is checked by its prefix."""
    return n.table_parts(row.source_table)[2].startswith(caller.bigtable_prefix or "")


async def get_snapshot(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    instance, row = await _snapshot_row(call.session, caller, name)
    return _snapshot_json(instance, row, name)


async def list_snapshots(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    cluster_name = request.get("parent", "")
    instance, _ = await _cluster_of(call.session, caller, cluster_name)
    rows = await n.listed(
        call.session,
        select(BigtableCopy)
        .where(BigtableCopy.kind == "snapshot", BigtableCopy.instance_id == instance.id)
        .order_by(BigtableCopy.name),
        "snapshots",
    )
    shown = [
        _snapshot_json(instance, row, row.name)
        for row in rows
        if row.name.startswith(f"{cluster_name}/snapshots/") and _may_see(caller, row)
    ]
    return {"snapshots": shown, "nextPageToken": ""}


async def delete_snapshot(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    _, row = await _snapshot_row(call.session, caller, request.get("name", ""))
    await call.session.delete(row)
    await call.session.flush()
    return {}


async def create_table_from_snapshot(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    parent = request.get("parent", "")
    project, instance_id = _instance_of(parent)
    n.allowed(caller.bigtable_prefix, instance_id)
    instance = await cells_db.instance_row(call.session, project, instance_id)
    n.allowed(caller.bigtable_prefix, request.get("tableId", ""))
    _, row = await _snapshot_row(call.session, caller, request.get("sourceSnapshot", ""))
    return await _restore(call, instance, parent, row, request.get("tableId", ""))


def _instance_of(parent: str) -> tuple[str, str]:
    return n.instance_parts(parent)


async def _restore(
    call: Call, instance: BigtableInstance, parent: str, copy: BigtableCopy, table_id: str
) -> dict[str, Any]:
    if copy.instance_id != instance.id:
        raise n.bad("A table is restored into the instance its copy came from.")
    table = await _new_table(call.session, instance, table_id, copy.table_json or {}, call.now)
    await _copy_into_table(call.session, table, copy.id)
    await call.session.flush()
    shown = admin.table_json(instance, table)
    return clusters.operation(parent, "restore", "Table", shown)


# Backups.


async def create_backup(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    cluster_name = request.get("parent", "")
    instance, _ = await _cluster_of(call.session, caller, cluster_name)
    backup_id = request.get("backupId", "")
    n.check_table_id(backup_id)
    body = request.get("backup") or {}
    table_name = body.get("sourceTable", "")
    _, table = await cells_db.table_row(call.session, caller, table_name)
    if table.instance_id != instance.id:
        raise n.bad("A backup is kept in a cluster of the table's own instance.")
    expire = v.micros_of(body.get("expireTime", ""))
    if expire <= call.now or expire - call.now > MAX_BACKUP:
        raise n.bad("A backup expires within 90 days from now.")
    name = f"{cluster_name}/backups/{backup_id}"
    row = await _new_copy(
        call.session, instance, "backup", name, table_name, _table_json(table), call.now, expire
    )
    await _copy_cells_from_table(call.session, table, row.id)
    await call.session.flush()
    return clusters.operation(cluster_name, "backup", "Backup", _backup_json(row, name))


async def _backup_row(
    session: AsyncSession, caller: Scope, name: str
) -> tuple[BigtableInstance, BigtableCopy]:
    found = BACKUP.fullmatch(name)
    if found is None:
        raise n.bad("A backup name is .../clusters/C/backups/B.")
    instance, _ = await _cluster_of(session, caller, found.group(1))
    n.allowed(caller.bigtable_prefix, instance.instance_id)
    row = await _copy(session, instance, "backup", name)
    _allowed_source(caller, row)
    return instance, row


async def get_backup(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    _, row = await _backup_row(call.session, caller, request.get("name", ""))
    return _backup_json(row, request.get("name", ""))


async def list_backups(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    cluster_name = request.get("parent", "")
    instance, _ = await _cluster_of(call.session, caller, cluster_name)
    rows = await n.listed(
        call.session,
        select(BigtableCopy)
        .where(BigtableCopy.kind == "backup", BigtableCopy.instance_id == instance.id)
        .order_by(BigtableCopy.name),
        "backups",
    )
    shown = [
        _backup_json(row, row.name)
        for row in rows
        if row.name.startswith(f"{cluster_name}/backups/") and _may_see(caller, row)
    ]
    return {"backups": shown, "nextPageToken": ""}


async def update_backup(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    body = request.get("backup") or {}
    name = body.get("name", request.get("name", ""))
    _, row = await _backup_row(call.session, caller, name)
    paths = n.mask_paths(request.get("updateMask")) or ["expireTime"]
    if paths != ["expireTime"]:
        raise n.bad("Only the expiry time of a backup can change.")
    expire = v.micros_of(body.get("expireTime", ""))
    if expire <= call.now or expire - call.now > MAX_BACKUP:
        raise n.bad("A backup expires within 90 days from now.")
    row.expire_time = expire
    await call.session.flush()
    return _backup_json(row, name)


async def delete_backup(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    _, row = await _backup_row(call.session, caller, request.get("name", ""))
    await call.session.delete(row)
    await call.session.flush()
    return {}


async def copy_backup(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    cluster_name = request.get("parent", "")
    instance, _ = await _cluster_of(call.session, caller, cluster_name)
    backup_id = request.get("backupId", "")
    n.check_table_id(backup_id)
    _, source = await _backup_row(call.session, caller, request.get("sourceBackup", ""))
    expire = v.micros_of(request.get("expireTime", ""))
    if expire <= call.now or expire - call.now > MAX_BACKUP:
        raise n.bad("A backup expires within 90 days from now.")
    name = f"{cluster_name}/backups/{backup_id}"
    row = await _new_copy(
        call.session,
        instance,
        "backup",
        name,
        source.source_table,
        source.table_json or {},
        call.now,
        expire,
    )
    await _copy_cells_between(call.session, source.id, row.id)
    await call.session.flush()
    return clusters.operation(cluster_name, "copybackup", "Backup", _backup_json(row, name))


async def restore_table(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    parent = request.get("parent", "")
    project, instance_id = _instance_of(parent)
    n.allowed(caller.bigtable_prefix, instance_id)
    instance = await cells_db.instance_row(call.session, project, instance_id)
    table_id = request.get("tableId", "")
    n.allowed(caller.bigtable_prefix, table_id)
    _, row = await _backup_row(call.session, caller, request.get("backup", ""))
    return await _restore(call, instance, parent, row, table_id)


async def sweep(session: AsyncSession, now: datetime) -> None:
    """Removes the snapshots and backups past their expiry time, with their cells."""
    await session.execute(delete(BigtableCopy).where(BigtableCopy.expire_time <= now))
