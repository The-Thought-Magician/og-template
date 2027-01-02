"""ElastiCache snapshots: the RDB file of a cache, saved with SAVE and kept in its backup volume.

Only user snapshots exist here. A cache created with SnapshotName starts from the file, which is
copied into its new data volume (amazon_runs.launch). The file is named from the snapshot's row
number, and a delete removes it in a helper container (valkey_snaps.py).
"""

from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.sql import amazon_runs as runs
from app.cloud.sql import valkey_snaps
from app.cloud.sql.amazon_common import Ask, instance, may_use, need_key, page, require_status
from app.cloud.sql.amazon_engines import check_name
from app.cloud.sql.amazon_xml import Many
from app.cloud.sql.tables_sql_amazon import CloudSqlInstance, CloudSqlSnapshot

KIND = "elasticache"
NOT_TAKEN = {
    "ReplicationGroupId": "replication groups are not run here.",
    "ShowNodeGroupConfig": "cluster mode is not run here.",
}


def view(ask: Ask, row: CloudSqlSnapshot) -> dict[str, Any]:
    return {
        "SnapshotName": row.name,
        "CacheClusterId": row.source,
        "SnapshotStatus": row.status,
        "SnapshotSource": "user",
        "CacheNodeType": row.instance_class,
        "Engine": row.engine,
        "EngineVersion": row.engine_version,
        "NumCacheNodes": 1,
        "ARN": ask.arn("snapshot", row.name),
    }


async def write_snapshot(
    ask: Ask, row: CloudSqlInstance, name: str, tags: dict[str, str] | None = None
) -> CloudSqlSnapshot:
    """Saves the cache and stores its RDB file under `name`. Used by CreateSnapshot and by the
    final snapshot of a delete. The file is in the cache's backup volume; a failed copy keeps
    nothing."""
    name = check_name(name, "InvalidParameterValue")
    need_key(ask, name)
    taken = await ask.session.scalar(
        select(CloudSqlSnapshot.id).where(
            CloudSqlSnapshot.kind == KIND, CloudSqlSnapshot.name == name
        )
    )
    if taken is not None:
        raise Refused("SnapshotAlreadyExistsFault", f"Snapshot {name} already exists.", 400)
    if row.volume is None:
        raise Refused("InvalidCacheClusterState", "The cache has no data volume yet.", 400)
    snap = CloudSqlSnapshot(
        kind=KIND,
        name=name,
        source=row.name,
        engine=row.engine,
        engine_version=row.engine_version,
        instance_class=row.instance_class,
        storage_gb=None,
        data=None,
        volume=runs.backup_volume_of(row.volume),
        file=None,
        size_bytes=None,
        status="available",
        created_at=ask.now,
        tags=dict(tags or {}),
    )
    ask.session.add(snap)
    # The id names the file, so the row is flushed first; no client text is ever a file name.
    await ask.session.flush()
    snap.file = valkey_snaps.snap_file(snap.id)
    snap.size_bytes = await runs.dump_valkey(ask, row, snap)
    return snap


async def create_snapshot(ask: Ask) -> dict[str, Any]:
    p = ask.params
    # KmsKeyId is not in the allowed set, so it is refused, not taken and ignored.
    p.reject(
        {"SnapshotName", "CacheClusterId", "Tags"},
        NOT_TAKEN | {"KmsKeyId": "this server has no KMS keys."},
    )
    row = await instance(ask, p.text("CacheClusterId", required=True) or "")
    require_status(row, "available")
    snap = await write_snapshot(ask, row, p.text("SnapshotName", required=True) or "", p.tags())
    return {"Snapshot": view(ask, snap)}


async def describe_snapshots(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject(
        {"SnapshotName", "CacheClusterId", "SnapshotSource", "Marker", "MaxRecords"}, NOT_TAKEN
    )
    source = p.text("SnapshotSource") or "user"
    if source not in ("user", "system"):
        raise Refused("InvalidParameterValue", "SnapshotSource must be user or system.", 400)
    if source == "system":
        return {"Snapshots": Many("Snapshots", "Snapshot", []), "Marker": None}
    name = p.text("SnapshotName")
    rows = [await _snapshot(ask, name)] if name else await _visible(ask)
    cluster = p.text("CacheClusterId")
    if cluster is not None:
        rows = [row for row in rows if row.source == cluster]
    chunk, marker = page(rows, lambda row: row.name, p)
    return {
        "Snapshots": Many("Snapshots", "Snapshot", [view(ask, row) for row in chunk]),
        "Marker": marker,
    }


async def _snapshot(ask: Ask, name: str, lock: bool = False) -> CloudSqlSnapshot:
    """The snapshot with this name. A delete locks it, so a restore cannot start from it
    meanwhile."""
    statement = select(CloudSqlSnapshot).where(
        CloudSqlSnapshot.kind == KIND, CloudSqlSnapshot.name == name
    )
    if lock:
        statement = statement.with_for_update()
    row = await ask.session.scalar(statement)
    if row is None or not may_use(ask, name):
        raise Refused("SnapshotNotFoundFault", f"Snapshot {name} not found.", 404)
    return row


async def _visible(ask: Ask) -> list[CloudSqlSnapshot]:
    prefix = ask.caller.sql_prefix
    if prefix is None:
        return []
    rows = await ask.session.scalars(
        select(CloudSqlSnapshot)
        .where(CloudSqlSnapshot.kind == KIND, CloudSqlSnapshot.name.startswith(prefix))
        .order_by(CloudSqlSnapshot.name)
    )
    return list(rows)


async def delete_snapshot(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject({"SnapshotName"}, {})
    row = await _snapshot(ask, p.text("SnapshotName", required=True) or "", lock=True)
    restoring = await ask.session.scalar(
        select(CloudSqlInstance.id).where(
            CloudSqlInstance.kind == KIND, CloudSqlInstance.pending_restore == row.name
        )
    )
    if restoring is not None:
        raise Refused(
            "InvalidSnapshotState", "The snapshot is still being restored; wait for it.", 400
        )
    shown = view(ask, row) | {"SnapshotStatus": "deleted"}
    volume = row.volume
    await runs.drop_dump(ask, row)
    await ask.session.delete(row)
    await ask.session.flush()
    if volume is not None:
        await runs.release_volume(ask, volume)
    return {"Snapshot": shown}
