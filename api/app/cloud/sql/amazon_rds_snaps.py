"""RDS snapshots: a `pg_dump -Fc` file of an instance's database, kept in its backup volume.

Only manual snapshots exist here, because there are no automatic backups. A snapshot keeps the
master user and the sealed password of its instance, so a restore comes back with the same
credentials, as Amazon's do.
"""

from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.sql import amazon_runs as runs
from app.cloud.sql.amazon_common import Ask, instance, may_use, need_key, page, tag_list
from app.cloud.sql.amazon_engines import check_name
from app.cloud.sql.amazon_query import Params
from app.cloud.sql.amazon_xml import Many
from app.cloud.sql.tables_sql_amazon import CloudSqlInstance, CloudSqlSnapshot

# Sharing and resource ids are not run here, so they are refused, not taken and ignored.
DESCRIBE_ALLOWED = {
    "DBInstanceIdentifier",
    "DBSnapshotIdentifier",
    "SnapshotType",
    "MaxRecords",
    "Marker",
}
CREATE_ALLOWED = {"DBSnapshotIdentifier", "DBInstanceIdentifier", "Tags"}
DELETE_ALLOWED = {"DBSnapshotIdentifier"}


def view(ask: Ask, row: CloudSqlSnapshot) -> dict[str, Any]:
    return {
        "DBSnapshotIdentifier": row.name,
        "DBInstanceIdentifier": row.source,
        "SnapshotCreateTime": row.created_at,
        "Engine": row.engine,
        "AllocatedStorage": row.storage_gb,
        "Status": row.status,
        "Port": None,
        "EngineVersion": row.engine_version,
        "SnapshotType": "manual",
        "MasterUsername": row.master_user,
        "DBSnapshotArn": ask.arn("snapshot", row.name),
        "Encrypted": False,
        "TagList": tag_list(row.tags),
    }


async def _snapshot(ask: Ask, name: str, lock: bool = False) -> CloudSqlSnapshot:
    """The snapshot with this name. A delete locks it, so a restore cannot start from it
    meanwhile."""
    statement = select(CloudSqlSnapshot).where(
        CloudSqlSnapshot.kind == "rds", CloudSqlSnapshot.name == name
    )
    if lock:
        statement = statement.with_for_update()
    row = await ask.session.scalar(statement)
    if row is None or not may_use(ask, name):
        raise Refused("DBSnapshotNotFound", f"DBSnapshot {name} not found.", 404)
    return row


async def write_snapshot(
    ask: Ask, row: CloudSqlInstance, name: str, tags: dict[str, str] | None = None
) -> CloudSqlSnapshot:
    """Dumps the instance and stores the archive under `name`. Used by CreateDBSnapshot and by the
    final snapshot of a delete or a stop."""
    name = check_name(name, "InvalidParameterValue")
    need_key(ask, name)
    taken = await ask.session.scalar(
        select(CloudSqlSnapshot.id).where(
            CloudSqlSnapshot.kind == "rds", CloudSqlSnapshot.name == name
        )
    )
    if taken is not None:
        raise Refused("DBSnapshotAlreadyExists", f"DBSnapshot {name} already exists.", 400)
    snap = CloudSqlSnapshot(
        kind="rds",
        name=name,
        source=row.name,
        engine=row.engine,
        engine_version=row.engine_version,
        instance_class=row.instance_class,
        storage_gb=row.storage_gb,
        master_user=row.master_user,
        db_name=row.db_name,
        secret=row.secret,
        data=None,
        volume=runs.backup_volume_of(row.volume or ""),
        file=None,
        size_bytes=None,
        status="creating",
        created_at=ask.now,
        tags=dict(tags or {}),
    )
    ask.session.add(snap)
    # The id names the file, so the row is flushed first; no client text is ever a file name.
    await ask.session.flush()
    snap.file = f"snap-{snap.id}.dump"
    snap.size_bytes = await runs.dump_postgres(ask, row, snap)
    snap.status = "available"
    return snap


async def create_db_snapshot(ask: Ask) -> dict[str, Any]:
    p: Params = ask.params
    p.reject(CREATE_ALLOWED, {})
    row = await instance(ask, p.text("DBInstanceIdentifier", required=True) or "")
    if row.status != "available":
        raise Refused(
            "InvalidDBInstanceState",
            f"The instance is {row.status}; a snapshot needs it to be available.",
            400,
        )
    snap = await write_snapshot(
        ask, row, p.text("DBSnapshotIdentifier", required=True) or "", p.tags()
    )
    return {"DBSnapshot": view(ask, snap)}


async def describe_db_snapshots(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject(
        DESCRIBE_ALLOWED,
        {
            "DbiResourceId": "this server has no resource ids.",
            "IncludeShared": "sharing is not run here.",
            "IncludePublic": "sharing is not run here.",
        },
    )
    kind_wanted = p.text("SnapshotType") or "manual"
    if kind_wanted not in ("manual", "automated"):
        raise Refused("InvalidParameterValue", "SnapshotType must be manual or automated.", 400)
    if kind_wanted == "automated":
        return {"DBSnapshots": Many("DBSnapshots", "DBSnapshot", []), "Marker": None}
    name = p.text("DBSnapshotIdentifier")
    rows = [await _snapshot(ask, name)] if name else await _visible(ask)
    source = p.text("DBInstanceIdentifier")
    if source is not None:
        rows = [row for row in rows if row.source == source]
    chunk, marker = page(rows, lambda row: row.name, p)
    return {
        "DBSnapshots": Many("DBSnapshots", "DBSnapshot", [view(ask, row) for row in chunk]),
        "Marker": marker,
    }


async def _visible(ask: Ask) -> list[CloudSqlSnapshot]:
    prefix = ask.caller.sql_prefix
    if prefix is None:
        return []
    rows = await ask.session.scalars(
        select(CloudSqlSnapshot)
        .where(CloudSqlSnapshot.kind == "rds", CloudSqlSnapshot.name.startswith(prefix))
        .order_by(CloudSqlSnapshot.name)
    )
    return list(rows)


async def delete_db_snapshot(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject(DELETE_ALLOWED, {})
    row = await _snapshot(ask, p.text("DBSnapshotIdentifier", required=True) or "", lock=True)
    restoring = await ask.session.scalar(
        select(CloudSqlInstance.id).where(
            CloudSqlInstance.kind == "rds", CloudSqlInstance.pending_restore == row.name
        )
    )
    if restoring is not None:
        raise Refused(
            "InvalidDBSnapshotState", "The snapshot is still being restored; wait for it.", 400
        )
    shown = view(ask, row) | {"Status": "deleted"}
    volume = row.volume
    await runs.drop_dump(ask, row)
    await ask.session.delete(row)
    await ask.session.flush()
    if volume is not None:
        await runs.release_volume(ask, volume)
    return {"DBSnapshot": shown}
