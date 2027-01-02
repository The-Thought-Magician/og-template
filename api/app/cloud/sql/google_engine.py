"""Runs the instances of Cloud SQL (a Postgres container) and Memorystore (a Valkey container)
through the shared container driver.

Every driver call goes through app/cloud/sql/box.py, which gives each container a memory, CPU,
process and disk limit, ports only on 127.0.0.1, and the driver's label.

A start is checked once, when the caller next asks about the instance: `settle` asks the server
whether it answers, so no loop waits in the background.
"""

import contextlib
import uuid
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg import sql
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.sql import box
from app.cloud.sql import google_tiers as tiers
from app.cloud.sql.settings_google import load
from app.cloud.sql.tables_google import SqlBackup, SqlDatabase, SqlInstance, SqlOperation, SqlUser
from app.config import Settings

CLOUD_SQL = "cloud-sql"
MEMORYSTORE = "memorystore"
HOST = "127.0.0.1"
PG_PORT = 5432
VALKEY_PORT = 6379
CONNECT_SECONDS = 5
PIDS = 256
# Memorystore has no disk size; its data volume is this much.
VALKEY_DISK_MB = 10 * 1024
# The backups folder of a Postgres instance, in MB.
BACKUP_MB = 1024
# Volume and container names are short (the driver allows 40 characters): 20 hex digits of the id.
NAME_HEX = 20
STARTING = frozenset({"creating", "starting", "restoring"})
RUNNING = frozenset({"creating", "starting", "restoring", "running"})


_driver: box.Box | None = None


def use(driver: box.Box | None) -> None:
    """Sets the box. Tests set a fake one; the server never does, so the real box is used."""
    global _driver
    _driver = driver


def containers() -> box.Box:
    """The box over the shared driver, or a plain refusal when containers are off here."""
    return _driver if _driver is not None else box.open_box()


def root_of(settings: Settings, row: SqlInstance) -> str:
    """The root password, opened with the server's secret. Only the server reads it back."""
    if row.secret is None:
        raise Refused("INTERNAL", "The instance has no root password.", 500)
    return auth.box(auth.server_secret(settings)).decrypt(row.secret).decode()


def seal_root(settings: Settings, password: str) -> bytes:
    return auth.box(auth.server_secret(settings)).encrypt(password.encode())


def size_of(row: SqlInstance) -> tiers.Size:
    if row.service == CLOUD_SQL:
        return tiers.TIERS[row.settings["tier"]]
    return tiers.NODE_TYPES[row.settings["nodeType"]]


def short_of(row: SqlInstance) -> str:
    return str(row.id).replace("-", "")[:NAME_HEX]


def data_volume(row: SqlInstance) -> str:
    return f"sqlg-{short_of(row)}-data"


def volumes_of(row: SqlInstance) -> list[tuple[str, str, int]]:
    """Each volume as (short name, folder in the container, size in MB). The data volume comes
    first. Postgres has a backups folder too."""
    if row.service == MEMORYSTORE:
        return [(data_volume(row), tiers.VALKEY_DATA, VALKEY_DISK_MB)]
    folder = tiers.POSTGRES_DATA.get(row.version, tiers.POSTGRES_DATA_DEFAULT)
    disk = int(row.settings["dataDiskSizeGb"]) * 1024
    return [
        (data_volume(row), folder, disk),
        (f"sqlg-{short_of(row)}-bk", tiers.BACKUP_FOLDER, BACKUP_MB),
    ]


def flag_args(settings: dict[str, Any]) -> list[str]:
    """Postgres flags as `-c name=value` pairs. Every pair was checked on the way in."""
    args: list[str] = []
    for flag in settings.get("databaseFlags", []):
        args += ["-c", f"{flag['name']}={flag['value']}"]
    return args


def config_args(settings: dict[str, Any]) -> list[str]:
    args: list[str] = []
    for key, value in sorted(settings.get("engineConfigs", {}).items()):
        args += [f"--{key}", str(value)]
    return args


def spec_for(row: SqlInstance, root: str | None) -> box.ContainerSpec:
    """The container spec of an instance, from its row. Limits come from the tier or node type."""
    size = size_of(row)
    volumes = volumes_of(row)
    if row.service == CLOUD_SQL:
        image = tiers.POSTGRES_IMAGES[row.version]
        command = ["postgres", *flag_args(row.settings)]
        env = {"POSTGRES_PASSWORD": root or ""}
        port = PG_PORT
    else:
        image = tiers.VALKEY_IMAGES[row.version]
        command = ["valkey-server", "--bind", "0.0.0.0", "--protected-mode", "no"]
        command += ["--dir", tiers.VALKEY_DATA, *config_args(row.settings)]
        env = {}
        port = VALKEY_PORT
    return box.spec(
        name=f"sqlg-{short_of(row)}",
        image=image,
        memory_mb=size.memory_mb,
        cpus=float(size.cpus),
        command=command,
        env=env,
        ports={port: row.host_port or 0},
        mounts={name: folder for name, folder, _ in volumes},
        disk_mb=volumes[0][2],
    )


async def free_port(session: AsyncSession) -> int:
    """The first port of the range that no instance holds."""
    await box.capacity_lock(session, "google")
    settings = load()
    used = set(await session.scalars(select(SqlInstance.host_port)))
    for port in range(settings.google_sql_ports_from, settings.google_sql_ports_to + 1):
        if port not in used:
            return port
    raise Refused("RESOURCE_EXHAUSTED", "No port is free for another instance here.", 429)


async def launch(session: AsyncSession, settings: Settings, row: SqlInstance, phase: str) -> None:
    """Creates the volumes and starts the container. A failed start is cleaned up, then raised."""
    drv = containers()
    row.host_port = await free_port(session)
    row.phase = phase
    await session.flush()
    root = root_of(settings, row) if row.service == CLOUD_SQL else None
    try:
        for volume, _, size in volumes_of(row):
            await drv.volume_create(volume, size)
        row.container_id = (await drv.run(spec_for(row, root))).id
    except Exception:
        await _discard(drv, row)
        raise


async def _discard(drv: box.Box, row: SqlInstance) -> None:
    """Best effort: a failed launch leaves no volume of ours behind. Each removal is tried on its
    own, so one that fails does not keep the others. No container exists yet: the launch sets the
    container id only after the container has started, as its last step."""
    for volume, _, _ in volumes_of(row):
        with contextlib.suppress(Exception):
            await drv.volume_remove(volume)


async def ready(drv: box.Box, row: SqlInstance) -> bool:
    if row.container_id is None:
        return False
    if row.service == CLOUD_SQL:
        result = await drv.execute(row.container_id, ["pg_isready", "-h", HOST, "-U", "postgres"])
        return result.exit_code == 0
    result = await drv.execute(row.container_id, ["valkey-cli", "PING"])
    return result.exit_code == 0 and "PONG" in result.output


async def settle(session: AsyncSession, settings: Settings, row: SqlInstance) -> None:
    """Looks at a starting instance once. If its server answers, it becomes running, and a
    restore is finished first. Nothing happens to an instance that is already settled."""
    if row.phase not in STARTING:
        return
    drv = containers()
    if not await ready(drv, row):
        return
    if row.pending is not None:
        await _finish_restore(session, settings, row, drv)
        if row.phase == "failed":
            return
    row.phase = "running"
    row.error = None
    row.updated_at = datetime.now(UTC)


async def _finish_restore(
    session: AsyncSession, settings: Settings, row: SqlInstance, drv: box.Box
) -> None:
    """Loads the dump into the empty server, then rebuilds the users and databases rows from it."""
    file, row.pending = row.pending, None
    assert row.container_id is not None
    argv = ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres"]
    result = await drv.execute(row.container_id, [*argv, "-f", file or ""])
    if result.exit_code != 0:
        row.phase = "failed"
        row.error = "The restore did not finish."
        return
    await resync(session, settings, row)


async def resync(session: AsyncSession, settings: Settings, row: SqlInstance) -> None:
    """Sets the users and databases rows to what the server holds after a restore."""
    roles = await query(settings, row, sql.SQL("SELECT rolname FROM pg_roles WHERE rolcanlogin"))
    dbs = await query(
        settings, row, sql.SQL("SELECT datname FROM pg_database WHERE NOT datistemplate")
    )
    await session.execute(delete(SqlUser).where(SqlUser.instance_id == row.id))
    await session.execute(delete(SqlDatabase).where(SqlDatabase.instance_id == row.id))
    session.add_all(SqlUser(instance_id=row.id, name=name) for (name,) in roles)
    session.add_all(SqlDatabase(instance_id=row.id, name=name) for (name,) in dbs)


async def query(
    settings: Settings,
    row: SqlInstance,
    statement: sql.SQL | sql.Composed,
    database: str = "postgres",
) -> list[tuple[Any, ...]]:
    """Runs one statement on the instance as its postgres user, in autocommit. Values reach the
    server only through psycopg's composition (sql.Identifier and sql.Literal), never as text."""
    if row.host_port is None:
        raise Refused("FAILED_PRECONDITION", "The instance has no port yet.")
    try:
        connection = await psycopg.AsyncConnection.connect(
            host=HOST,
            port=row.host_port,
            user="postgres",
            password=root_of(settings, row),
            dbname=database,
            autocommit=True,
            connect_timeout=CONNECT_SECONDS,
        )
    except psycopg.OperationalError:
        raise Refused("UNAVAILABLE", "The instance is not answering. Try again.", 503) from None
    async with connection:
        try:
            cursor = await connection.execute(statement)
            return await cursor.fetchall() if cursor.description else []
        except (psycopg.errors.DuplicateDatabase, psycopg.errors.DuplicateObject):
            raise Refused("ALREADY_EXISTS", "That name is already in use.", 409) from None
        except (psycopg.errors.InvalidCatalogName, psycopg.errors.UndefinedObject):
            raise Refused("NOT_FOUND", "That name does not exist.", 404) from None
        except psycopg.errors.DependentObjectsStillExist:
            raise Refused("FAILED_PRECONDITION", "The name still owns objects.", 400) from None
        except psycopg.Error:
            raise Refused("FAILED_PRECONDITION", "PostgreSQL refused the change.", 400) from None


async def stop(drv: box.Box, row: SqlInstance) -> None:
    if row.container_id is not None and row.phase in RUNNING:
        await drv.stop(row.container_id)
    row.phase = "stopped"


async def start(drv: box.Box, settings: Settings, row: SqlInstance) -> None:
    """Starts the stopped container, or makes one if a resize removed it."""
    if row.container_id is None:
        root = root_of(settings, row) if row.service == CLOUD_SQL else None
        row.container_id = (await drv.run(spec_for(row, root))).id
    else:
        await drv.start(row.container_id)
    row.phase = "starting"


async def recreate(drv: box.Box, settings: Settings, row: SqlInstance) -> None:
    """Removes the container and makes a new one from the row, for a new size or new flags. The
    volumes stay. A container that was running is started again, the others wait for a start."""
    was_running = row.phase in RUNNING
    if row.container_id is not None:
        await stop(drv, row)
        await drv.remove(row.container_id)
        row.container_id = None
    if was_running:
        await start(drv, settings, row)
    else:
        row.phase = "stopped"


async def restore(drv: box.Box, settings: Settings, row: SqlInstance, backup: SqlBackup) -> bool:
    """Empties the data volume and starts the server again with the backup's file pending. The
    backup's root password becomes the instance's, as the dump holds that password. Returns False
    when the server did not start: the data is already emptied, so the instance is kept as `failed`
    (committed, not rolled back), and a new restore is the way back."""
    if row.container_id is not None:
        await stop(drv, row)
        await drv.remove(row.container_id)
        row.container_id = None
    data, _, size = volumes_of(row)[0]
    await drv.volume_remove(data)
    await drv.volume_create(data, size)
    row.secret = backup.secret
    row.pending = f"{tiers.BACKUP_FOLDER}/{backup.id}.sql"
    row.phase = "restoring"
    try:
        row.container_id = (await drv.run(spec_for(row, root_of(settings, row)))).id
    except Refused:
        row.container_id = None
        row.phase = "failed"
        return False
    return True


async def remove_all(drv: box.Box, row: SqlInstance) -> None:
    """Stops and removes the container, and removes its volumes. Used on delete."""
    if row.container_id is not None:
        await stop(drv, row)
        await drv.remove(row.container_id)
    for volume, _, _ in volumes_of(row):
        await drv.volume_remove(volume)


def record(
    session: AsyncSession,
    service: str,
    project: str,
    region: str,
    op_type: str,
    target: str,
    status: str,
) -> SqlOperation:
    """Adds an operation the caller can read back by its name."""
    now = datetime.now(UTC)
    operation = SqlOperation(
        id=uuid.uuid4().hex,
        created_at=now,
        service=service,
        project=project,
        region=region,
        op_type=op_type,
        target=target,
        status=status,
        error=None,
        ended_at=now if status == "DONE" else None,
    )
    session.add(operation)
    return operation


async def count_instances(session: AsyncSession, project: str) -> int:
    await box.capacity_lock(session, "google")
    return int(
        await session.scalar(
            select(func.count()).select_from(SqlInstance).where(SqlInstance.project == project)
        )
        or 0
    )
