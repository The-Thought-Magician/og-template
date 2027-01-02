"""Runs an instance as a container: start, stop, restart, resize, snapshots and restores.

Every container call goes through app/cloud/sql/box.py. The SQL text sent to Postgres is written
here with its identifiers checked and its literals escaped, and it is one psql argument, never
a shell line. Passwords are then visible only inside that container, as Valkey's are; the docs
(docs/cloud/sql-amazon.md) say so. A Postgres snapshot is a `pg_dump -Fc` file in the instance's
backup volume, written by `pg_dump` in the container and read back by `pg_restore`; the driver never
copies it. A Valkey snapshot is its RDB file, copied by a helper container (valkey_snaps.py).

A start that is not ready yet is left as `creating`, `starting`, `rebooting` or `modifying`.
`reconcile` checks it each time the instance is described, and moves it to `available` once the
engine answers, so no background loop is needed.
"""

import re
from contextlib import suppress

from sqlalchemy import func, select

from app.cloud.call import Refused
from app.cloud.sql import box, valkey_snaps
from app.cloud.sql.amazon_common import Ask, seal, unseal
from app.cloud.sql.amazon_engines import (
    CPUS,
    engine_for,
    memory_for,
    postgres_args,
    valkey_args,
)
from app.cloud.sql.tables_sql_amazon import CloudSqlInstance, CloudSqlSnapshot

MASTER = re.compile(r"[a-z_][a-z0-9_]{0,62}")
PENDING = frozenset({"creating", "starting", "rebooting", "modifying"})
# Where a Postgres container sees its own backup volume, and the one a restore reads from.
BACKUP_MOUNT = "/backups"
RESTORE_MOUNT = "/restore"
# A dump or a restore of a big database can take minutes; the driver allows 600 seconds.
DUMP_TIMEOUT_S = 600


def containers_on(ask: Ask) -> None:
    """Refuses with a plain sentence when this part is off. The box refuses when containers are
    off."""
    if not ask.sql.cloud_sql_enabled:
        raise Refused(
            "UnsupportedOperation",
            "This server does not run databases or caches now; an owner must turn on "
            "CLOUD_SQL_ENABLED and CLOUD_RUN_CONTAINERS.",
            400,
        )


def master_name(value: str | None) -> str | None:
    if value is None:
        return None
    if MASTER.fullmatch(value) is None:
        raise Refused(
            "InvalidParameterValue",
            "The master user must start with a letter or _ and use lower-case letters, digits "
            "and _, up to 63 characters.",
            400,
        )
    return value


def quoted(identifier: str) -> str:
    """A SQL identifier. Only names that passed master_name reach this, so the quotes hold."""
    return '"' + identifier.replace('"', '""') + '"'


def literal(text: str) -> str:
    """A SQL string literal. A NUL is refused, and each quote is doubled."""
    if "\x00" in text:
        raise Refused("InvalidParameterValue", "A password cannot hold a NUL character.", 400)
    return "'" + text.replace("'", "''") + "'"


def database_of(row: CloudSqlInstance) -> str:
    return row.db_name or "postgres"


def backup_volume_of(volume: str) -> str:
    """The second volume of a Postgres instance, where its snapshots' dump files are kept."""
    return f"{volume}-bk"


def data_volume_of(backup: str) -> str:
    return backup.removesuffix("-bk")


def snapshot_cap(ask: Ask) -> int:
    """The most bytes all the snapshot files of one backup volume may take, from the settings."""
    return ask.sql.cloud_sql_snapshot_max_mb * 1024 * 1024


def image_of(row_kind: str, engine_name: str, version: str) -> str:
    return engine_for(row_kind, engine_name).versions[version]


def plan_for(
    ask: Ask, row: CloudSqlInstance, plain: str | None, restore_from: str | None = None
) -> box.ContainerSpec:
    """The container of an instance. A Postgres server has its volume and its backup volume; a
    restore adds the source's backup volume, read-only in practice. A Valkey cache has no volume,
    so a restart empties it, as a cache does."""
    engine = engine_for(row.kind, row.engine)
    memory = memory_for(row.instance_class)
    name = f"cloud-sql-{row.kind}-{row.id}"
    if row.kind == "rds":
        env = {
            "POSTGRES_USER": row.master_user or "postgres",
            "POSTGRES_PASSWORD": plain or "",
            "POSTGRES_DB": database_of(row),
        }
        command = postgres_args(row.parameters)
        mounts = {
            row.volume or "": engine.data_path,
            backup_volume_of(row.volume or ""): BACKUP_MOUNT,
        }
        if restore_from is not None:
            mounts[restore_from] = RESTORE_MOUNT
    else:
        # The password goes in the environment, never in the command (see valkey_snaps.py).
        env = valkey_snaps.password_env(plain)
        args = valkey_args(row.parameters, memory)
        command = valkey_snaps.server_command(args, bool(plain))
        mounts = {row.volume or "": valkey_snaps.DATA_MOUNT}
    return box.spec(
        name=name,
        image=engine.versions[row.engine_version],
        memory_mb=memory,
        cpus=CPUS,
        command=command,
        env=env,
        ports={engine.port: row.port},
        mounts=mounts,
        user=box.DB_USER,
    )


def _driver(ask: Ask) -> box.Box:
    """The box over the shared driver, but only when this server may run containers at all."""
    containers_on(ask)
    return box.open_box()


def plain_secret(ask: Ask, row: CloudSqlInstance) -> str | None:
    return unseal(ask, row.secret) if row.secret else None


def _volume_prefix(row: CloudSqlInstance) -> str:
    return "cloud-sql-rds" if row.kind == "rds" else "cloud-sql-cache"


async def launch(ask: Ask, row: CloudSqlInstance, driver: box.Box | None = None) -> None:
    """Creates the volumes on the first start, then starts the container. The row gets the id.

    Every instance gets a data volume and a backup volume; the backup volume keeps its snapshots.
    A new cache with a snapshot gets the snapshot's file copied into its data volume before it
    starts.
    A new database mounts its snapshot's backup volume, and pg_restore reads it later. Volumes made
    by a start that fails are removed again, so no start leaves volumes behind.
    """
    driver = driver or _driver(ask)
    await ask.session.flush()
    made: list[str] = []
    existing = row.volume
    try:
        if row.volume is None:
            await _make_volumes(ask, row, driver, made)
        restore_from = await _restore_volume(ask, row)
        snap = await _restore_snapshot(ask, row)
        if snap is not None and row.kind != "rds" and made:
            image = image_of(row.kind, row.engine, row.engine_version)
            await valkey_snaps.copy_in(
                driver, image, row.volume or "", snap.volume or "", snap.file or ""
            )
        started = await driver.run(plan_for(ask, row, plain_secret(ask, row), restore_from))
    except Exception:
        # Any failure, not only a refusal, removes the volumes this start made. A volume from before
        # (a recreate keeps the data) stays, and the row keeps its name.
        for name in made:
            with suppress(Exception):
                await driver.volume_remove(name)
        row.volume = existing
        raise
    row.container_id = started.id


async def _make_volumes(ask: Ask, row: CloudSqlInstance, driver: box.Box, made: list[str]) -> None:
    """Makes the data volume and the backup volume of a new instance; `made` gets each name as it is
    made."""
    if row.kind == "rds":
        data_mb = (row.storage_gb or 1) * 1024
    else:
        data_mb = valkey_snaps.data_mb(memory_for(row.instance_class))
    data = f"{_volume_prefix(row)}-{row.id}-data"
    row.volume = data
    await driver.volume_create(data, data_mb)
    made.append(data)
    backup = backup_volume_of(data)
    await driver.volume_create(backup, ask.sql.cloud_sql_snapshot_max_mb)
    made.append(backup)


async def _restore_snapshot(ask: Ask, row: CloudSqlInstance) -> CloudSqlSnapshot | None:
    """The snapshot an instance is restored from, while its restore is pending."""
    if not row.pending_restore or row.status not in PENDING:
        return None
    return await ask.session.scalar(
        select(CloudSqlSnapshot).where(
            CloudSqlSnapshot.kind == row.kind, CloudSqlSnapshot.name == row.pending_restore
        )
    )


async def _restore_volume(ask: Ask, row: CloudSqlInstance) -> str | None:
    """The backup volume a restoring database reads from. A cache copies its file in instead."""
    snap = await _restore_snapshot(ask, row)
    if snap is None or row.kind != "rds":
        return None
    return snap.volume


def _need_container(row: CloudSqlInstance) -> str:
    if row.container_id is None:
        raise Refused("InvalidDBInstanceState", "The instance has no container yet.", 400)
    return row.container_id


async def stop(ask: Ask, row: CloudSqlInstance, driver: box.Box | None = None) -> None:
    driver = driver or _driver(ask)
    await driver.stop(_need_container(row))
    row.status = "stopped"


async def start(ask: Ask, row: CloudSqlInstance, driver: box.Box | None = None) -> None:
    driver = driver or _driver(ask)
    await driver.start(_need_container(row))
    row.status = "starting"


async def reboot(ask: Ask, row: CloudSqlInstance, driver: box.Box | None = None) -> None:
    driver = driver or _driver(ask)
    container = _need_container(row)
    await driver.stop(container)
    await driver.start(container)
    row.status = "rebooting"


async def recreate(ask: Ask, row: CloudSqlInstance, driver: box.Box | None = None) -> None:
    """Replaces the container, keeping the volume: used for a new size or a new parameter group.
    When the
    new container does not start, the instance is `failed` with its volume kept, and the call still
    answers, because a refusal would undo the failed state too. It can be tried again or deleted."""
    driver = driver or _driver(ask)
    if row.container_id is not None:
        await driver.remove(row.container_id)
    row.container_id = None
    try:
        await launch(ask, row, driver)
    except Refused:
        row.status = "failed"
        return
    row.status = "modifying"


async def remove(ask: Ask, row: CloudSqlInstance, driver: box.Box | None = None) -> None:
    """Removes the container and its volumes. The backup volume stays while a snapshot is in it."""
    driver = driver or _driver(ask)
    if row.container_id is not None:
        await driver.remove(row.container_id)
    if row.volume is not None:
        await driver.volume_remove(row.volume)
        # The source row is still here, so only the snapshots decide whether the backups stay.
        backup = backup_volume_of(row.volume)
        kept = await ask.session.scalar(
            select(CloudSqlSnapshot.id).where(CloudSqlSnapshot.volume == backup)
        )
        if kept is None:
            await driver.volume_remove(backup)


async def set_master_password(ask: Ask, row: CloudSqlInstance, plain: str) -> None:
    driver = _driver(ask)
    user = row.master_user or "postgres"
    # The password is in the environment, never in the SQL text or in argv (see
    # box.SET_PASSWORD_SCRIPT).
    result = await driver.execute(
        _need_container(row),
        ["sh", "-c", box.SET_PASSWORD_SCRIPT],
        env={"PW": plain, "ROLE": user, "DB": "postgres"},
    )
    if result.exit_code != 0:
        raise Refused("InvalidDBInstanceState", "The master password could not be set.", 400)
    row.secret = seal(ask, plain)


async def dump_postgres(ask: Ask, row: CloudSqlInstance, snap: CloudSqlSnapshot) -> int:
    """Writes a `pg_dump -Fc` file of the instance's database into its backup volume, as the snap's
    file, and returns its size. Too big, or a room already full, removes the file and refuses."""
    driver = _driver(ask)
    container = _need_container(row)
    path = f"{BACKUP_MOUNT}/{snap.file}"
    dumped = await driver.execute(
        container,
        ["pg_dump", "-U", row.master_user or "postgres", "-d", database_of(row), "-Fc", "-f", path],
        timeout_s=DUMP_TIMEOUT_S,
    )
    if dumped.exit_code != 0:
        await driver.execute(container, ["rm", "-f", path])
        raise Refused("InvalidDBInstanceState", "The database could not be dumped.", 400)
    measured = await driver.execute(container, ["stat", "-c", "%s", path])
    size = int(measured.output.strip()) if measured.output.strip().isdigit() else -1
    used = await _used_bytes(ask, snap.volume or "")
    if size < 0 or not room_for(ask, used, size):
        await driver.execute(container, ["rm", "-f", path])
        raise Refused(
            "SnapshotQuotaExceeded",
            f"The snapshots of this instance would pass the {ask.sql.cloud_sql_snapshot_max_mb} MB "
            "this server keeps.",
            400,
        )
    return size


async def dump_valkey(ask: Ask, row: CloudSqlInstance, snap: CloudSqlSnapshot) -> int:
    """Saves the cache and copies its RDB file to the snapshot's file in the backup volume. Returns
    its size."""
    driver = _driver(ask)
    container = _need_container(row)
    await valkey_snaps.save(driver, container)
    return await valkey_snaps.copy_out(
        driver,
        image_of(row.kind, row.engine, row.engine_version),
        row.volume or "",
        snap.volume or "",
        snap.file or "",
        snapshot_cap(ask),
        await _used_bytes(ask, snap.volume or ""),
    )


def room_for(ask: Ask, used: int, size: int) -> bool:
    """Whether a file of `size` bytes fits with the `used` bytes already in its backup volume."""
    return used + size <= ask.sql.cloud_sql_snapshot_max_mb * 1024 * 1024


async def _used_bytes(ask: Ask, volume: str) -> int:
    """The bytes of the snapshot files in one backup volume, those finished so far. The lock is kept
    to the end of the transaction, so two dumps into one volume take turns and cannot both pass the
    cap."""
    await box.capacity_lock(ask.session, f"backup-{volume}")
    total = await ask.session.scalar(
        select(func.coalesce(func.sum(CloudSqlSnapshot.size_bytes), 0)).where(
            CloudSqlSnapshot.volume == volume
        )
    )
    return int(total or 0)


async def drop_dump(ask: Ask, snap: CloudSqlSnapshot) -> None:
    """Removes a snapshot's file. The source may be gone, so a short helper container mounts the
    backup volume and runs `rm`; it ends before it is removed, so the command has finished."""
    if snap.volume is None or snap.file is None:
        return
    await valkey_snaps.remove_file(
        _driver(ask), image_of(snap.kind, snap.engine, snap.engine_version), snap.volume, snap.file
    )


async def release_volume(ask: Ask, volume: str) -> None:
    """Removes a backup volume once no snapshot is in it and the instance it came from is gone."""
    if await ask.session.scalar(
        select(CloudSqlSnapshot.id).where(CloudSqlSnapshot.volume == volume)
    ):
        return
    source = await ask.session.scalar(
        select(CloudSqlInstance.id).where(CloudSqlInstance.volume == data_volume_of(volume))
    )
    if source is None:
        await _driver(ask).volume_remove(volume)


async def restore_postgres(ask: Ask, row: CloudSqlInstance, snap: CloudSqlSnapshot) -> bool:
    """Fills the instance's database from the snap's dump with `pg_restore`, which reads it from the
    source's backup volume. True when it ends with no error; a refusal from the driver is a failed
    restore."""
    try:
        restored = await _driver(ask).execute(
            _need_container(row),
            [
                "pg_restore",
                "-U",
                row.master_user or "postgres",
                "-d",
                database_of(row),
                "--clean",
                "--if-exists",
                "--no-owner",
                "--no-privileges",
                f"{RESTORE_MOUNT}/{snap.file}",
            ],
            timeout_s=DUMP_TIMEOUT_S,
        )
    except Refused:
        return False
    return restored.exit_code == 0


async def reconcile(ask: Ask, row: CloudSqlInstance) -> None:
    """Moves a starting instance to `available` once its engine answers. Called on describe.

    A restoring Postgres instance is filled once, when its engine first answers. The caller holds
    a lock on the row, so two describes do not restore it twice.
    """
    if row.status not in PENDING or row.container_id is None:
        return
    driver = _driver(ask)
    if not await driver.running(row.container_id):
        # A start whose container is not running has failed; it will not finish by itself.
        row.status = "failed"
        return
    if row.kind == "rds":
        ready = await driver.execute(
            row.container_id,
            ["pg_isready", "-U", row.master_user or "postgres", "-d", database_of(row)],
        )
        if ready.exit_code != 0:
            return
        snap = await _restore_snapshot(ask, row)
        if row.pending_restore is not None and snap is None:
            # The snapshot was deleted before its restore ran; an empty database must not look
            # restored.
            row.status = "failed"
            return
        if snap is not None and not await restore_postgres(ask, row, snap):
            row.status = "failed"
            return
    else:
        # The password comes from the container's environment, so it is not in this command.
        answer = await driver.execute(row.container_id, ["valkey-cli", "-p", "6379", "PING"])
        if answer.exit_code != 0:
            return
    row.status = "available"


async def tick(ask: Ask, row: CloudSqlInstance) -> None:
    """Called on describe: finishes a starting, restoring or resized instance if its engine is up.
    A pending row is locked and read again first, so two describes never restore it twice."""
    if row.status in PENDING:
        await box.capacity_lock(ask.session, f"instance-{row.id}")
        await ask.session.refresh(row)
    await reconcile(ask, row)
    if row.status == "available":
        row.pending_restore = None
