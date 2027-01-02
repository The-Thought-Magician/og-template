"""The containers behind the Azure SQL instances, run through the shared container driver.

One instance is one container: a Postgres server or a Valkey cache, with its own volume (Postgres)
and one host port on the loopback address. The limits, the label and the refusals are the
driver's rules; this file only asks for what an Azure call needs. Every driver call goes
through app/cloud/sql/box.py.
"""

import asyncio
import json
import secrets
from contextlib import suppress
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.sql import box, valkey_snaps
from app.cloud.sql.settings_azure import AzureSqlSettings
from app.cloud.sql.tables_azure import AzureSqlInstance, AzureSqlParameter

POSTGRES_PORT = 5432
VALKEY_PORT = 6379
# Volume and container names are short (the driver allows 40 characters), so they use 20 hex
# digits of the row's id. That is 80 bits, enough to keep two rows apart.
NAME_HEX = 20
# How long a new server gets to start: READY_TRIES asks, READY_WAIT seconds apart.
READY_TRIES = 60
READY_WAIT = 1.0
# The Valkey start script reads its values from the arguments and environment, never from a
# string built here, so a client's value is never part of a shell line.
# The RDB file is kept in the cache's data volume (dump.rdb), so exports and imports can copy it.
# `--save ""` keeps the server from saving on its own; only a SAVE call writes the file.
VALKEY_SCRIPT = (
    'exec valkey-server --port 6379 --requirepass "$SQL_VALKEY_PASSWORD" '
    '--maxmemory "$1" --maxmemory-policy "$2" --save "" --appendonly no '
    f"--dir {valkey_snaps.DATA_MOUNT} --dbfilename {valkey_snaps.DUMP}"
)


def enabled_settings() -> AzureSqlSettings:
    """The part's settings, read from the environment each call. Raises Refused when it is off."""
    settings = AzureSqlSettings()
    if not settings.sql_azure_enabled:
        raise Refused("NotSupported", "Azure SQL calls are off on this server.")
    return settings


def driver_of(call: Call) -> box.Box:
    """The container box. Raises Refused when containers are off on this server."""
    return box.open_box()


async def find_row(
    session: AsyncSession, kind: str, subscription: str, resource_group: str | None, name: str
) -> AzureSqlInstance | None:
    """The instance of this kind, name and resource group, or None. Names are kept as sent. The row
    is locked until the call ends, so two changes of one server run one after the other."""
    query = (
        select(AzureSqlInstance)
        .where(
            AzureSqlInstance.kind == kind,
            AzureSqlInstance.subscription == subscription,
            AzureSqlInstance.resource_group == (resource_group or ""),
            AzureSqlInstance.name == name,
        )
        .with_for_update()
    )
    return (await session.execute(query)).scalar_one_or_none()


async def room_for(session: AsyncSession, settings: AzureSqlSettings, memory_mb: int) -> None:
    """Refuses a new instance when the count or the total memory would pass the limits. The
    advisory lock makes two creates in parallel wait for each other."""
    await session.execute(text("select pg_advisory_xact_lock(hashtext('azure_sql_capacity'))"))
    count, used = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(AzureSqlInstance.memory_mb), 0))
        )
    ).one()
    if count >= settings.sql_azure_max_instances:
        raise Refused("NotSupported", "This server has no room for another instance.")
    if used + memory_mb > settings.sql_azure_total_memory_mb:
        raise Refused("NotSupported", "This server has no memory left for another instance.")


async def book_row(
    session: AsyncSession,
    settings: AzureSqlSettings,
    *,
    kind: str,
    target: Any,
    name: str,
    memory_mb: int,
    cpus: int,
    location: str,
) -> AzureSqlInstance:
    """Checks the room, picks the port and adds the row, in state Starting. The caller sets the
    rest of its properties and launches the container."""
    await room_for(session, settings, memory_mb)
    port = await free_port(session, settings)
    row_id = uuid4()
    row = AzureSqlInstance(
        id=row_id,
        kind=kind,
        subscription=target.subscription,
        resource_group=target.resource_group or "",
        name=name,
        state="Starting",
        port=port,
        volume=f"azsql-{row_id.hex[:NAME_HEX]}",
        memory_mb=memory_mb,
        properties={"cpus": cpus, "location": location},
    )
    session.add(row)
    return row


async def free_port(session: AsyncSession, settings: AzureSqlSettings) -> int:
    """The lowest port of the range that no instance uses."""
    taken = set(
        (
            await session.execute(
                select(AzureSqlInstance.port).where(
                    AzureSqlInstance.port.between(
                        settings.sql_azure_port_from, settings.sql_azure_port_to
                    )
                )
            )
        ).scalars()
    )
    for port in range(settings.sql_azure_port_from, settings.sql_azure_port_to + 1):
        if port not in taken:
            return port
    raise Refused("NotSupported", "No port is free for another instance on this server.")


def postgres_spec(
    settings: AzureSqlSettings,
    row: AzureSqlInstance,
    *,
    version: str,
    cpus: int,
    env: dict[str, str],
    args: list[str],
    restore_from: str | None = None,
) -> Any:
    """The Postgres container: its own volumes, its port on loopback only, and its limits.
    `restore_from` is the backup volume of the server a restore reads from. The driver mounts a
    volume read-write and has no read-only flag, so the restore only reads it by its own code."""
    mounts = {row.volume: "/var/lib/postgresql/data", backup_volume(row.volume): "/backups"}
    if restore_from is not None:
        mounts[restore_from] = "/restore"
    return box.spec(
        name=container_name(row),
        image=f"{settings.sql_azure_postgres_image}:{version}",
        memory_mb=row.memory_mb,
        cpus=cpus,
        command=["postgres", *args],
        env=env,
        ports={POSTGRES_PORT: row.port},
        mounts=mounts,
        disk_mb=box.MIN_DISK_MB,
    )


def container_name(row: AzureSqlInstance) -> str:
    return f"azsql-{row.id.hex[:NAME_HEX]}"


def valkey_spec(
    settings: AzureSqlSettings,
    row: AzureSqlInstance,
    *,
    cpus: int,
    password: str,
    policy: str,
) -> Any:
    """The Valkey container, with its data volume. The password is in its environment only: the
    server
    reads it there, and valkey-cli reads REDISCLI_AUTH, so it is never a word of a command."""
    return box.spec(
        name=container_name(row),
        image=settings.sql_azure_valkey_image,
        memory_mb=row.memory_mb,
        cpus=cpus,
        command=["sh", "-c", VALKEY_SCRIPT, "sh", str(row.memory_mb * 1024 * 1024), policy],
        env={"SQL_VALKEY_PASSWORD": password, "REDISCLI_AUTH": password},
        ports={VALKEY_PORT: row.port},
        mounts={row.volume: valkey_snaps.DATA_MOUNT},
    )


def backup_volume(volume: str) -> str:
    """The second volume of a Postgres server, where its on-demand backups are kept."""
    return f"{volume}-bk"


async def parameter_args(session: AsyncSession, row: AzureSqlInstance) -> list[str]:
    """The `-c name=value` arguments of the parameters set on this server, in name order."""
    rows = (
        await session.execute(
            select(AzureSqlParameter)
            .where(AzureSqlParameter.instance_id == row.id)
            .order_by(AzureSqlParameter.name)
        )
    ).scalars()
    args: list[str] = []
    for item in rows:
        args += ["-c", f"{item.name}={item.value}"]
    return args


async def launch(
    driver: box.Box, row: AzureSqlInstance, spec: Any, volume_mb: int | None = None
) -> None:
    """Makes the two volumes of a Postgres server (only when a size is given) and starts the
    container. The row keeps its id; the state is set by the caller once the server answers."""
    if volume_mb is not None:
        await driver.volume_create(row.volume, volume_mb)
        await driver.volume_create(backup_volume(row.volume), volume_mb)
    started = await driver.run(spec)
    row.container_id = started.id


async def halt(driver: Any, row: AzureSqlInstance) -> None:
    if row.container_id is not None:
        await driver.stop(row.container_id)
    row.state = "Stopped"


async def discard(driver: Any, row: AzureSqlInstance) -> None:
    """Removes what a failed start left behind: its container, then its two volumes. Each step is
    tried on its own, so one failure does not keep the others. No row keeps them, so they would
    otherwise hold memory and the loopback port that the next server is given."""
    with suppress(Exception):
        await retire(driver, row, keep_volume=True)
    for volume in (row.volume, backup_volume(row.volume)):
        with suppress(Exception):
            await driver.volume_remove(volume)


async def retire(driver: Any, row: AzureSqlInstance, *, keep_volume: bool = False) -> None:
    """Removes the container and, unless kept, its volumes. Rows are removed by the caller."""
    if row.container_id is not None:
        await driver.remove(row.container_id)
        row.container_id = None
    if keep_volume or not row.volume:
        return
    await driver.volume_remove(row.volume)
    await driver.volume_remove(backup_volume(row.volume))


async def make_valkey_volumes(
    driver: box.Box, row: AzureSqlInstance, data_mb: int, backup_mb: int
) -> None:
    """The data volume of a cache and its backup volume, where its exports are kept. Made once, at
    create."""
    await driver.volume_create(row.volume, data_mb)
    await driver.volume_create(backup_volume(row.volume), backup_mb)


async def wait_until_ready(
    driver: Any, row: AzureSqlInstance, argv: list[str], env: dict[str, str]
) -> None:
    """Asks the server until it answers (pg_isready, or valkey-cli ping). A new container needs a
    few seconds before it takes calls. Gives up after READY_TRIES, with a refusal."""
    for _ in range(READY_TRIES):
        try:
            await run_in(driver, row, argv, env)
            return
        except Refused:
            await asyncio.sleep(READY_WAIT)
    raise Refused("NotSupported", "The server did not start in time. Try again later.")


async def recreate_postgres(
    session: AsyncSession, driver: Any, row: AzureSqlInstance, *, keep_running: bool = True
) -> None:
    """Makes the Postgres container again with the current size and parameters. The data is kept.
    A server that was stopped stays stopped when keep_running is false. When the new container does
    not
    start, the server is kept in state `Failed` with its data volume, and the call still answers."""
    settings = enabled_settings()
    await retire(driver, row, keep_volume=True)
    spec = postgres_spec(
        settings,
        row,
        version=row.properties["version"],
        cpus=row.properties["cpus"],
        env={},
        args=await parameter_args(session, row),
    )
    try:
        await launch(driver, row, spec)
        if not keep_running:
            await halt(driver, row)
            return
        login = row.properties["login"]
        await wait_until_ready(driver, row, ["pg_isready", "-U", login, "-d", "postgres"], {})
    except Refused:
        with suppress(Refused):
            await retire(driver, row, keep_volume=True)
        row.state = "Failed"
        return
    row.state = "Ready"


async def remake_valkey(
    driver: Any, row: AzureSqlInstance, *, cpus: int, password: str, policy: str, new: bool = False
) -> None:
    """Makes the Valkey container with the current size, policy and primary key, and waits until it
    answers. A cache keeps nothing across this, as a cache does. When an existing cache does not
    start,
    it is kept in state `Failed` with its data volume, and the call still answers, so the state is
    kept.
    A new cache (`new`) is refused instead, and its create removes what it made."""
    settings = enabled_settings()
    await retire(driver, row, keep_volume=True)
    spec = valkey_spec(settings, row, cpus=cpus, password=password, policy=policy)
    try:
        await launch(driver, row, spec)
        # The password is in the container's environment, so the probe needs no variable of its own.
        await wait_until_ready(driver, row, ["valkey-cli", "ping"], {})
    except Refused:
        if new:
            raise
        with suppress(Refused):
            await retire(driver, row, keep_volume=True)
        row.state = "Failed"
        return
    row.state = "Ready"


async def run_in(driver: Any, row: AzureSqlInstance, argv: list[str], env: dict[str, str]) -> str:
    """Runs a command in the container and returns its output. Raises Refused when it fails. The
    callers check first that the server runs (see azure_postgres_parts._need_running)."""
    result = await driver.execute(row.container_id, argv, env=env)
    if result.exit_code != 0:
        # The output may quote a value, so only the exit code goes to the client.
        raise Refused("InternalServerError", "The command in the server failed.", 500)
    return str(result.output)


def new_keys() -> dict[str, str]:
    """Two Valkey access keys, as Azure has two. They are made here and never printed in logs."""
    return {"primaryKey": secrets.token_urlsafe(32), "secondaryKey": secrets.token_urlsafe(32)}


def seal(app_settings: Any, keys: dict[str, str]) -> bytes:
    """The keys encrypted with the server's own secret, as the cloud keys are."""
    return auth.box(auth.server_secret(app_settings)).encrypt(json.dumps(keys).encode())


def open_keys(app_settings: Any, sealed: bytes) -> dict[str, str]:
    return json.loads(auth.box(auth.server_secret(app_settings)).decrypt(sealed))
