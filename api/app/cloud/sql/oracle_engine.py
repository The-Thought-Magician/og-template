"""The containers behind Oracle's SQL calls, from the shared driver in app/cloud/containers.

An Autonomous Database is one PostgreSQL container, and an OCI Cache cluster one Valkey container.
Each has one volume, named from its row number, and one host port on 127.0.0.1 that its row keeps,
so two instances never share a port. Nothing starts while the containers are off: a call that
needs one is refused before any row is written. The driver checks each limit itself, and a refused
limit comes back here as a refusal with the driver's sentence.
"""

import hashlib
from collections.abc import Awaitable, Mapping, Sequence
from contextlib import suppress
from typing import TypeVar
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.containers.driver import ContainerDriver, ExecResult
from app.cloud.containers.errors import ContainerError, ContainerRefused
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.containers.spec import ContainerSpec
from app.cloud.sql import box, valkey_snaps
from app.cloud.sql.settings_oracle import OracleSqlSettings, sql_settings
from app.cloud.sql.tables_oracle import OracleSqlInstance
from app.config import Settings

T = TypeVar("T")
# What a cache cluster gets. The cloud's own sizes are not copied: one CPU and a small disk.
CACHE_CPUS = 1.0
CACHE_DISK_MB = 1024
PIDS = 256
# Run as the image's own user, so the data volume is writable by the server.
RUN_AS = "999:999"
POSTGRES_PORT = 5432
VALKEY_PORT = 6379
POSTGRES_DATA = "/var/lib/postgresql/data"
# Where a database's backup files are kept, in its own backup volume (the `pg_dump` files).
BACKUP_MOUNT = "/backups"
VALKEY_DATA = "/data"
VALKEY_IMAGES = {
    "VALKEY_7_2": "oracle_sql_valkey_7_2_image",
    "VALKEY_8_1": "oracle_sql_valkey_8_1_image",
    "VALKEY_9_2": "oracle_sql_valkey_9_2_image",
}

_driver: ContainerDriver | None = None


def containers_on() -> bool:
    return ContainerSettings().cloud_run_containers


def require_containers() -> None:
    if not containers_on():
        raise Refused(
            "ServiceUnavailable",
            "Containers are off on this server, so this call cannot run an instance here.",
            503,
        )


def driver() -> ContainerDriver:
    """One driver for the process, so its totals are counted across every call."""
    global _driver
    if _driver is None:
        _driver = ContainerDriver(ContainerSettings())
    return _driver


def base_name(row: OracleSqlInstance) -> str:
    """The container's name. It is built from the row number only, so it is always ours."""
    return f"sql-{'adb' if row.kind == 'autonomous' else 'cache'}-{row.id}"


def volume_of(row: OracleSqlInstance) -> str:
    return f"{base_name(row)}-data"


def backup_volume_of(row: OracleSqlInstance) -> str:
    """The backup volume of a database. Only Autonomous Databases have one."""
    return f"{base_name(row)}-bk"


def valkey_image(settings: OracleSqlSettings, version: str) -> str:
    return str(getattr(settings, VALKEY_IMAGES[version]))


async def room_for_one(session: AsyncSession, settings: OracleSqlSettings) -> None:
    """Refuses a create when the instances this part keeps already reach the settings' maximum."""
    await box.capacity_lock(session, "oracle")
    live = (
        select(func.count())
        .select_from(OracleSqlInstance)
        .where(OracleSqlInstance.deleted_at.is_(None))
    )
    if (await session.execute(live)).scalar_one() >= settings.oracle_sql_max_instances:
        raise Refused(
            "LimitExceeded",
            "This server already keeps the most SQL instances its settings allow.",
            409,
        )


async def reserve_port(session: AsyncSession) -> int:
    """The lowest port of the container range that no instance holds."""
    await box.capacity_lock(session, "oracle")
    limits = sql_settings()
    held = set((await session.scalars(select(OracleSqlInstance.host_port))).all())
    for port in range(limits.oracle_sql_port_from, limits.oracle_sql_port_to + 1):
        if port not in held:
            return port
    raise Refused("LimitExceeded", "No port is left in the range for a new instance.", 409)


def postgres_spec(
    settings: OracleSqlSettings, row: OracleSqlInstance, password: str, db_name: str
) -> ContainerSpec:
    cpus = int(row.settings["cpus"])
    return ContainerSpec(
        name=base_name(row),
        image=settings.oracle_sql_postgres_image,
        memory_mb=cpus * settings.oracle_sql_memory_per_cpu_mb,
        cpus=float(cpus),
        pids=PIDS,
        disk_mb=int(row.settings["storage_gb"]) * 1024,
        env={"POSTGRES_USER": "admin", "POSTGRES_PASSWORD": password, "POSTGRES_DB": db_name},
        ports={POSTGRES_PORT: row.host_port or 0},
        mounts={volume_of(row): POSTGRES_DATA, backup_volume_of(row): BACKUP_MOUNT},
        user=RUN_AS,
    )


def valkey_spec(settings: OracleSqlSettings, row: OracleSqlInstance, version: str) -> ContainerSpec:
    return ContainerSpec(
        name=base_name(row),
        image=valkey_image(settings, version),
        memory_mb=int(row.settings["memory_gb"]) * 1024,
        cpus=CACHE_CPUS,
        pids=PIDS,
        disk_mb=CACHE_DISK_MB,
        # The default user is switched off at bootstrap, so only ACL users get in. The RDB file is
        # dump.rdb in the data volume, where the snapshot copies read it.
        command=valkey_snaps.server_command(("--protected-mode", "no"), password=False),
        ports={VALKEY_PORT: row.host_port or 0},
        mounts={volume_of(row): VALKEY_DATA},
        user=RUN_AS,
    )


async def _do[T](action: Awaitable[T]) -> T:
    """Runs one driver call. Its refusals and failures become answers with the driver's sentence."""
    try:
        return await action
    except ContainerRefused as error:
        raise Refused("LimitExceeded", error.message, 409) from None
    except ContainerError as error:
        raise Refused("InternalServerError", error.message, 500) from None


async def provision(
    row: OracleSqlInstance,
    spec: ContainerSpec,
    volume_mb: int,
    copy_from: tuple[str, str] | None = None,
) -> None:
    """Makes the volumes and starts the container. On a failure, the volumes it made are removed.
    Every instance gets its backup volume too, before the container that mounts it starts. A cluster
    restored from a backup gets that backup's file (`copy_from`: its volume and file) copied in
    first."""
    d = driver()
    made = [volume_of(row)]
    try:
        await _do(d.volume_create(volume_of(row), volume_mb))
        await _do(d.volume_create(backup_volume_of(row), sql_settings().oracle_sql_backup_max_mb))
        made.append(backup_volume_of(row))
        if copy_from is not None:
            source_volume, source_file = copy_from
            await valkey_snaps.copy_in(
                box.Box(d),
                valkey_image(sql_settings(), row.settings["software_version"]),
                volume_of(row),
                source_volume,
                source_file,
            )
        started = await _do(d.run(spec))
    except Refused:
        for name in made:
            with suppress(ContainerError):
                await d.volume_remove(name)
        raise
    row.container = started.id


async def stop(row: OracleSqlInstance) -> None:
    if row.container:
        await _do(driver().stop(row.container))


async def start(row: OracleSqlInstance) -> None:
    if row.container:
        await _do(driver().start(row.container))


async def remove(row: OracleSqlInstance) -> None:
    """Removes the container and its volume. Data of a removed instance is gone."""
    if row.container:
        await _do(driver().remove(row.container))
        row.container = None
    await _do(driver().volume_remove(backup_volume_of(row)))
    await _do(driver().volume_remove(volume_of(row)))


async def recreate(row: OracleSqlInstance, spec: ContainerSpec, failed_state: str) -> None:
    """Starts the same volume again with new limits. When the new container does not start, the row
    is kept in the cloud's failed state (`failed_state`) with its volume, so it can be tried again
    or
    deleted. The call still answers: a refusal would undo the row, and its failed state with it."""
    await stop(row)
    if row.container:
        await _do(driver().remove(row.container))
        row.container = None
    try:
        started = await _do(driver().run(spec))
    except Refused:
        row.state = failed_state
        return
    row.container = started.id


async def run_in(
    row: OracleSqlInstance,
    command: Sequence[str],
    timeout_s: int = 60,
    env: Mapping[str, str] | None = None,
) -> ExecResult:
    """Runs a command inside the running instance and returns its exit code and output. `env` holds
    any password, so it is never a word of the command."""
    if not row.container:
        # Without a container there is nothing to run in; this is a refusal, not a driver error.
        raise Refused("IncorrectState", "The instance has no running container.", 409)
    return await _do(driver().execute(row.container, list(command), timeout_s, env=env))


async def tidy(row: OracleSqlInstance, command: Sequence[str]) -> None:
    """Runs a command in a short container that mounts the database's backup volume, for a database
    that is stopped. The container is stopped, so the command has ended, and then removed."""
    settings = sql_settings()
    name = f"{base_name(row)}-tidy-{uuid4().hex[:8]}"
    spec = ContainerSpec(
        name=name,
        image=settings.oracle_sql_postgres_image,
        memory_mb=settings.oracle_sql_memory_per_cpu_mb,
        cpus=CACHE_CPUS,
        pids=PIDS,
        disk_mb=CACHE_DISK_MB,
        command=tuple(command),
        mounts={backup_volume_of(row): BACKUP_MOUNT},
        user=RUN_AS,
    )
    started = await _do(driver().run(spec))
    await _do(driver().stop(started.id))
    await _do(driver().remove(started.id))


async def execute(
    row: OracleSqlInstance, command: Sequence[str], env: Mapping[str, str] | None = None
) -> str:
    """Runs a command inside the instance. Its output is never shown to the caller."""
    result = await run_in(row, command, env=env)
    if result.exit_code != 0:
        raise Refused(
            "InternalServerError", "The instance did not take the change. Try again.", 500
        )
    return result.output


def seal_password(settings: Settings, password: str) -> bytes:
    return auth.box(auth.server_secret(settings)).encrypt(password.encode())


def open_password(settings: Settings, row: OracleSqlInstance) -> str:
    return auth.box(auth.server_secret(settings)).decrypt(bytes(row.admin_sealed or b"")).decode()


def seal_text(settings: Settings, password: str) -> str:
    """A cluster keeps its admin password in its settings, sealed, as text."""
    return auth.box(auth.server_secret(settings)).encrypt(password.encode()).decode()


def admin_of(settings: Settings, row: OracleSqlInstance) -> str:
    sealed = str(row.settings["admin_sealed"])
    return auth.box(auth.server_secret(settings)).decrypt(sealed.encode()).decode()


def admin_hash(password: str) -> str:
    """The SHA-256 hex form that the server's ACL takes in place of a plain password."""
    return hashlib.sha256(password.encode()).hexdigest()


def _config_args(parameters: Mapping[str, str]) -> list[str]:
    argv = ["CONFIG", "SET"]
    for key, value in parameters.items():
        argv += [key, value]
    return argv


async def bootstrap(row: OracleSqlInstance, admin: str, parameters: Mapping[str, str]) -> None:
    """Runs right after the container starts, while its default user still needs no password.
    It makes the admin user, sets the parameters, and then switches the default user off. The ACL
    is kept in memory, so this runs again after every start of the container."""
    await execute(
        row,
        [
            "valkey-cli",
            "ACL",
            "SETUSER",
            "admin",
            "on",
            f"#{admin_hash(admin)}",
            "~*",
            "&*",
            "+@all",
        ],
    )
    await execute(row, ["valkey-cli", *_config_args(parameters)])
    await execute(row, ["valkey-cli", "ACL", "SETUSER", "default", "off"])


async def _admin(settings: Settings, row: OracleSqlInstance, args: Sequence[str]) -> None:
    """Runs a valkey-cli command as the admin user. valkey-cli reads the password from
    REDISCLI_AUTH,
    so it is in the request's environment, not in argv."""
    password = admin_of(settings, row)
    await execute(
        row,
        ["valkey-cli", "--no-auth-warning", "--user", "admin", *args],
        env={"REDISCLI_AUTH": password},
    )


async def apply_parameters(
    settings: Settings, row: OracleSqlInstance, parameters: Mapping[str, str]
) -> None:
    await _admin(settings, row, _config_args(parameters))


async def set_acl_user(
    settings: Settings,
    row: OracleSqlInstance,
    name: str,
    status: str,
    hashes: Sequence[str],
    acl: str,
) -> None:
    """Replaces one ACL user. Its passwords are hashes, so no plain password is sent here."""
    args = [
        "ACL",
        "SETUSER",
        name,
        "reset",
        status,
        *[f"#{digest}" for digest in hashes],
        *acl.split(),
    ]
    await _admin(settings, row, args)


async def drop_acl_user(settings: Settings, row: OracleSqlInstance, name: str) -> None:
    await _admin(settings, row, ["ACL", "DELUSER", name])


async def set_admin_password(row: OracleSqlInstance, db_name: str, password: str) -> None:
    """The password is in the environment, and the fixed script hands it to psql as a psql variable,
    so it
    is in neither the SQL text nor argv."""
    env = {"PW": password, "ROLE": "admin", "DB": db_name}
    await execute(row, ["sh", "-c", box.SET_PASSWORD_SCRIPT], env=env)
