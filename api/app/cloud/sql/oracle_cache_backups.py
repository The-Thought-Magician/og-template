"""Backups of an OCI Cache cluster, and a cluster restored from one.

A backup is the cluster's RDB file in its backup volume. The cluster saves itself with SAVE, then a
helper container copies dump.rdb to the file named from the backup's row number (valkey_snaps.py).
A new cluster with backupId is started from that file: the file is copied into its new data volume
before the container starts (oracle_engine.provision). Backups of a cache are rows of the same table
as the Autonomous Database backups, with kind CACHE, so the two lists never show each other's rows.
A delete of the cluster removes its backup volume, so its backups are marked DELETED.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.sql import box, valkey_snaps
from app.cloud.sql import oracle_engine as engine
from app.cloud.sql import oracle_render as render
from app.cloud.sql import oracle_rows as rows
from app.cloud.sql import oracle_shape as shape
from app.cloud.sql import oracle_work as work
from app.cloud.sql.settings_oracle import sql_settings
from app.cloud.sql.tables_oracle import OracleSqlBackup, OracleSqlInstance

KIND = "cluster"
BACKUP = "backup"
CACHE_KIND = rows.CACHE_BACKUP_KIND
NOT_ACTIVE = "The backup is not active."
NOT_ACTIVE_CLUSTER = "The cluster must be ACTIVE for this."
CREATE_REFUSED: dict[str, str] = {
    "backupSource": "Only a backup made by the cluster itself is built here.",
    "backupDestinationDetails": (
        "Backups stay on this server's own disk; object storage is not built here."
    ),
}
EXPORT_REFUSED = "Export to object storage is not built on this server."
CHANGE_REFUSED = "Changing a cache backup is not built on this server."


def view(row: OracleSqlBackup) -> dict[str, Any]:
    """The backup as the cloud shows an OCI Cache backup. The size is in GB, as the cloud names
    it."""
    return {
        "id": shape.ocid(BACKUP, row.id),
        "displayName": row.name,
        "compartmentId": row.scope,
        "sourceClusterId": shape.ocid(KIND, row.database_id),
        "lifecycleState": row.state,
        "backupType": "MANUAL",
        "backupSource": "MANUAL",
        "backupSizeInGBs": (row.size_bytes or 0) / 1024**3,
        "retentionPeriodInDays": None,
        "timeCreated": shape.timestamp(row.time_started),
        "timeUpdated": shape.timestamp(row.updated_at),
        "freeformTags": {},
        "definedTags": {},
    }


async def _used_bytes(session: AsyncSession, cluster_id: int) -> int:
    """The bytes of the finished backup files of one cluster. A file being written is not
    counted."""
    total = await session.scalar(
        select(func.coalesce(func.sum(OracleSqlBackup.size_bytes), 0)).where(
            OracleSqlBackup.database_id == cluster_id,
            OracleSqlBackup.kind == CACHE_KIND,
            OracleSqlBackup.state == "ACTIVE",
        )
    )
    return int(total or 0)


async def create_backup(call: Call, caller: Caller) -> Response:
    body = shape.body_of(call.request.body)
    shape.refuse_listed(body, CREATE_REFUSED)
    value = shape.text(body, "sourceClusterId", required=True) or ""
    cluster = await rows.instance(call.session, caller, KIND, value, lock=True)
    if cluster.state != "ACTIVE":
        raise Refused("IncorrectState", NOT_ACTIVE_CLUSTER, 409)
    stamp = call.now.strftime("%Y%m%d%H%M%S")
    name = shape.text(body, "displayName") or f"{cluster.name}-{stamp}"
    if not rows.may_use(caller, name):
        raise Refused("NotAuthorized", "This key may not use that name.", 403)
    row = OracleSqlBackup(
        scope=cluster.scope,
        name=name,
        database_id=cluster.id,
        db_name="",
        kind=CACHE_KIND,
        state="CREATING",
        retention_days=None,
        file=None,
        volume=engine.backup_volume_of(cluster),
        size_bytes=None,
        time_started=call.now,
        time_ended=None,
        created_at=call.now,
        updated_at=call.now,
    )
    call.session.add(row)
    # The id names the file, so the row is flushed first; no client text is ever a file name.
    await call.session.flush()
    row.file = valkey_snaps.snap_file(row.id)
    row.size_bytes = await _save_copy(call, cluster, row)
    row.time_ended = call.now
    row.state = "ACTIVE"
    rows.touch(call, row)
    work_id = await work.record(
        call, cluster.scope, "CREATE_OCI_CACHE_BACKUP", shape.ocid(BACKUP, row.id)
    )
    return render.reply(call, view(row), 202, work=work_id)


async def _save_copy(call: Call, cluster: OracleSqlInstance, row: OracleSqlBackup) -> int:
    """SAVE in the running cluster, then copy its file into the backup volume. Returns the size."""
    if cluster.container is None:
        raise Refused("IncorrectState", "The cluster has no running container.", 409)
    door = box.Box(engine.driver())
    # The default user is switched off at bootstrap, so SAVE logs in as the cluster's admin user.
    admin = engine.admin_of(call.settings, cluster)
    await valkey_snaps.save(
        door,
        cluster.container,
        ["valkey-cli", "--no-auth-warning", "--user", "admin"],
        env={"REDISCLI_AUTH": admin},
    )
    cap = sql_settings().oracle_sql_backup_max_mb * 1024 * 1024
    return await valkey_snaps.copy_out(
        door,
        engine.valkey_image(sql_settings(), cluster.settings["software_version"]),
        engine.volume_of(cluster),
        row.volume or "",
        row.file or "",
        cap,
        await _used_bytes(call.session, cluster.id),
    )


async def get_backup(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.backup(call.session, caller, value, cache=True)
    return render.reply(call, view(row))


async def list_backups(call: Call, caller: Caller) -> Response:
    query = shape.query_of(call.request.query)
    clauses: list[Any] = [rows.visible(OracleSqlBackup, caller), OracleSqlBackup.kind == CACHE_KIND]
    if (cluster := shape.text(query, "sourceClusterId")) is not None:
        clauses.append(OracleSqlBackup.database_id == shape.row_number(KIND, cluster))
    if (scope := shape.text(query, "compartmentId")) is not None:
        clauses.append(OracleSqlBackup.scope == scope)
    if (name := shape.text(query, "displayName")) is not None:
        clauses.append(OracleSqlBackup.name == name)
    if (state := shape.text(query, "lifecycleState")) is not None:
        clauses.append(OracleSqlBackup.state == state)
    found, token = await rows.page(call, OracleSqlBackup, clauses, query)
    return render.reply(call, [view(row) for row in found], next_page=token)


async def delete_backup(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.backup(call.session, caller, value, lock=True, cache=True)
    if row.state != "ACTIVE":
        raise Refused("IncorrectState", NOT_ACTIVE, 409)
    cluster = await call.session.get(OracleSqlInstance, row.database_id)
    if cluster is None or cluster.volume is None:
        raise Refused("IncorrectState", "The cluster of this backup is gone.", 409)
    row.state = "DELETING"
    await valkey_snaps.remove_file(
        box.Box(engine.driver()),
        engine.valkey_image(sql_settings(), cluster.settings["software_version"]),
        row.volume or "",
        row.file or "",
    )
    row.state = "DELETED"
    row.deleted_at = call.now
    row.file = None
    row.size_bytes = None
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "DELETE_OCI_CACHE_BACKUP", shape.ocid(BACKUP, row.id)
    )
    return render.reply(call, None, 202, work=work_id)


async def source_for_restore(
    call: Call, caller: Caller, value: str, version: str
) -> OracleSqlBackup:
    """The cache backup a new cluster starts from. It must be active, and for the same engine
    version."""
    row = await rows.backup(call.session, caller, value, cache=True)
    if row.state != "ACTIVE" or not row.file or not row.volume:
        raise Refused("IncorrectState", NOT_ACTIVE, 409)
    source = await call.session.get(OracleSqlInstance, row.database_id)
    if source is None or source.settings["software_version"] != version:
        raise shape.invalid("The backup is for another engine version.")
    return row


async def drop_for(session: AsyncSession, cluster_id: int, now: datetime) -> None:
    """Marks the cache backups of a deleted cluster DELETED. Their files went with its backup
    volume."""
    await session.execute(
        update(OracleSqlBackup)
        .where(
            OracleSqlBackup.database_id == cluster_id,
            OracleSqlBackup.kind == CACHE_KIND,
            OracleSqlBackup.state.in_(("CREATING", "ACTIVE")),
        )
        .values(state="DELETED", deleted_at=now, file=None, size_bytes=None, updated_at=now)
    )
