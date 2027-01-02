"""The children of a Postgres server: databases, parameters (Azure calls them configurations) and
on-demand backups. Each runs a command inside the server's container, with the command's words
as separate arguments, never in a shell line.
"""

import re
from contextlib import suppress
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.sql import azure_arm as arm
from app.cloud.sql import azure_engine as engine
from app.cloud.sql import azure_sizes as sizes
from app.cloud.sql import box
from app.cloud.sql.tables_azure import (
    AzureSqlBackup,
    AzureSqlDatabase,
    AzureSqlInstance,
    AzureSqlParameter,
)

KIND = "postgres"
SERVER_TYPE = "flexibleServers"
# Names that are Postgres's own databases, which Azure keeps for itself.
RESERVED_DATABASES = frozenset(
    {"azure_maintenance", "azure_sys", "postgres", "template0", "template1"}
)
COLLATIONS = frozenset({"", "en_US.utf8"})
BACKUP_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
BACKUP_DIR = "/backups"


def not_built(word: str) -> Refused:
    return Refused("NotSupported", f"This server does not do '{word}'.")


def _server_target(target: arm.Target) -> arm.Target:
    return arm.Target(
        target.subscription, target.resource_group, target.namespace, target.pairs[:1], None
    )


async def _server(call: Call, target: arm.Target) -> AzureSqlInstance:
    row = await engine.find_row(
        call.session, KIND, target.subscription, target.resource_group, target.pairs[0][1]
    )
    if row is None:
        raise arm.not_found(_server_target(target))
    return row


def _login(server: AzureSqlInstance) -> str:
    return str(server.properties["login"])


def _need_running(server: AzureSqlInstance, why: str) -> None:
    if server.state != "Ready" or server.container_id is None:
        raise Refused("NotSupported", f"Start the server before {why}.")


async def route(call: Call, caller: auth.Caller, target: arm.Target, name: str) -> Response:
    """A call on one child: a database, a configuration or a backup of the server."""
    kind = target.pairs[1][0].lower()
    if len(target.pairs) != 2 or target.tail is not None:
        raise not_built(kind)
    arm.may_use(caller, name)
    server = await _server(call, target)
    child = target.pairs[1][1]
    if kind == "databases":
        return await database(call, target, server, child)
    if kind == "configurations":
        return await configuration(call, target, server, child)
    if kind == "backups":
        return await backup(call, target, server, child)
    raise not_built(kind)


async def list_children(
    call: Call, caller: auth.Caller, target: arm.Target, name: str, word: str
) -> Response:
    arm.may_use(caller, name)
    server = await _server(call, target)
    base = arm.Target(
        target.subscription, target.resource_group, target.namespace, target.pairs[:1], None
    )
    if word == "databases":
        rows = (
            await call.session.execute(
                select(AzureSqlDatabase)
                .where(AzureSqlDatabase.instance_id == server.id)
                .order_by(AzureSqlDatabase.name)
            )
        ).scalars()
        items = [_database_view(base.child("databases", row.name), row) for row in rows]
    elif word == "configurations":
        items = [
            _parameter_view(base.child("configurations", key), key, await _value(call, server, key))
            for key in sizes.POSTGRES_PARAMETERS
        ]
    else:
        rows = (
            await call.session.execute(
                select(AzureSqlBackup)
                .where(AzureSqlBackup.instance_id == server.id)
                .order_by(AzureSqlBackup.taken_at)
            )
        ).scalars()
        items = [_backup_view(base.child("backups", row.name), row) for row in rows]
    return arm.answer(arm.list_of(items), call.request.request_id)


# Databases.


async def database(call: Call, target: arm.Target, server: AzureSqlInstance, name: str) -> Response:
    method = call.request.method
    if method == "GET":
        row = await _database(call, target, server, name)
        return arm.answer(_database_view(target, row), call.request.request_id)
    if method == "PUT":
        return await create_database(call, target, server, name)
    if method == "DELETE":
        await drop_database(call, target, server, name)
        return arm.empty(call.request.request_id)
    raise not_built(method)


async def _database(
    call: Call, target: arm.Target, server: AzureSqlInstance, name: str
) -> AzureSqlDatabase:
    row = (
        await call.session.execute(
            select(AzureSqlDatabase).where(
                AzureSqlDatabase.instance_id == server.id, AzureSqlDatabase.name == name
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise arm.not_found(target)
    return row


def _database_view(target: arm.Target, row: AzureSqlDatabase) -> dict[str, Any]:
    return arm.resource(target, {"charset": row.properties.get("charset", "UTF8")})


async def create_database(
    call: Call, target: arm.Target, server: AzureSqlInstance, name: str
) -> Response:
    arm.check_name(name, sizes.DATABASE_NAME, "database")
    props = arm.properties_of(arm.body_of(call))
    charset = props.get("charset", "UTF8")
    if charset != "UTF8":
        raise Refused("NotSupported", "Only the UTF8 character set is available on this server.")
    if props.get("collation", "") not in COLLATIONS:
        raise Refused("NotSupported", "Only the default collation is available on this server.")
    existing = (
        await call.session.execute(
            select(AzureSqlDatabase).where(
                AzureSqlDatabase.instance_id == server.id, AzureSqlDatabase.name == name
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return arm.answer(_database_view(target, existing), call.request.request_id, 200)
    if name in RESERVED_DATABASES:
        raise Refused("InvalidParameter", f"The database name '{name}' is kept by the server.")
    _need_running(server, "making a database")
    driver = engine.driver_of(call)
    await engine.run_in(driver, server, ["createdb", "-U", _login(server), "-E", "UTF8", name], {})
    row = AzureSqlDatabase(
        id=uuid4(), instance_id=server.id, name=name, properties={"charset": "UTF8"}
    )
    call.session.add(row)
    return arm.answer(_database_view(target, row), call.request.request_id, 201)


async def drop_database(
    call: Call, target: arm.Target, server: AzureSqlInstance, name: str
) -> None:
    row = await _database(call, target, server, name)
    _need_running(server, "removing a database")
    driver = engine.driver_of(call)
    await engine.run_in(driver, server, ["dropdb", "-U", _login(server), name], {})
    await call.session.delete(row)


# Configurations (Postgres parameters).


async def _value(call: Call, server: AzureSqlInstance, key: str) -> str | None:
    """The value set for this server, or None when the default is used."""
    row = (
        await call.session.execute(
            select(AzureSqlParameter).where(
                AzureSqlParameter.instance_id == server.id, AzureSqlParameter.name == key
            )
        )
    ).scalar_one_or_none()
    return row.value if row is not None else None


def _parameter_view(target: arm.Target, key: str, value: str | None) -> dict[str, Any]:
    spec = sizes.POSTGRES_PARAMETERS[key]
    return arm.resource(
        target,
        {
            "value": value if value is not None else str(spec.default),
            "defaultValue": str(spec.default),
            "dataType": "Integer",
            "allowedValues": f"{spec.low}-{spec.high}",
            "source": "user-override" if value is not None else "system-default",
            "isDynamicConfig": False,
            "isReadOnly": False,
            "isConfigPendingRestart": False,
        },
    )


async def configuration(
    call: Call, target: arm.Target, server: AzureSqlInstance, key: str
) -> Response:
    if key not in sizes.POSTGRES_PARAMETERS:
        raise arm.not_found(target)
    method = call.request.method
    if method == "GET":
        value = await _value(call, server, key)
        return arm.answer(_parameter_view(target, key, value), call.request.request_id)
    if method not in {"PUT", "PATCH"}:
        raise not_built(method)
    props = arm.properties_of(arm.body_of(call))
    value = sizes.check_parameter(key, props.get("value"))
    await _set_parameter(call, server, key, value)
    return arm.answer(_parameter_view(target, key, value), call.request.request_id)


async def _set_parameter(call: Call, server: AzureSqlInstance, key: str, value: str) -> None:
    """Stores the value and restarts the container with it, so the change applies now. The data
    is kept; the restart is the only interruption, and it is said in the docs."""
    row = (
        await call.session.execute(
            select(AzureSqlParameter).where(
                AzureSqlParameter.instance_id == server.id, AzureSqlParameter.name == key
            )
        )
    ).scalar_one_or_none()
    if row is None:
        call.session.add(
            AzureSqlParameter(id=uuid4(), instance_id=server.id, name=key, value=value)
        )
    else:
        row.value = value
    await call.session.flush()
    if server.container_id is not None:
        driver = engine.driver_of(call)
        await engine.recreate_postgres(
            call.session, driver, server, keep_running=server.state == "Ready"
        )


# Backups (taken by hand; the server takes no automatic ones).


async def backup(call: Call, target: arm.Target, server: AzureSqlInstance, name: str) -> Response:
    method = call.request.method
    if method == "GET":
        row = await _backup(call, target, server, name)
        return arm.answer(_backup_view(target, row), call.request.request_id)
    if method == "PUT":
        return await take_backup(call, target, server, name)
    if method == "DELETE":
        row = await _backup(call, target, server, name)
        _need_running(server, "removing a backup")
        driver = engine.driver_of(call)
        await engine.run_in(driver, server, ["rm", "-f", f"{BACKUP_DIR}/{row.file}"], {})
        await call.session.delete(row)
        return arm.empty(call.request.request_id)
    raise not_built(method)


async def _backup(
    call: Call, target: arm.Target, server: AzureSqlInstance, name: str
) -> AzureSqlBackup:
    row = (
        await call.session.execute(
            select(AzureSqlBackup).where(
                AzureSqlBackup.instance_id == server.id, AzureSqlBackup.name == name
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise arm.not_found(target)
    return row


def _backup_view(target: arm.Target, row: AzureSqlBackup) -> dict[str, Any]:
    return arm.resource(
        target,
        {
            "source": "UserInitiated",
            "backupType": "Full",
            "completedTime": row.taken_at.isoformat(),
        },
    )


async def take_backup(
    call: Call, target: arm.Target, server: AzureSqlInstance, name: str
) -> Response:
    """A `pg_dump` in custom format, written into the backup volume of the server."""
    arm.check_name(name, BACKUP_NAME, "backup")
    _need_running(server, "taking a backup")
    # A second backup with the same name is refused before a dump runs, so no old file is
    # overwritten.
    taken = await call.session.scalar(
        select(AzureSqlBackup.id).where(
            AzureSqlBackup.instance_id == server.id, AzureSqlBackup.name == name
        )
    )
    if taken is not None:
        raise Refused("Conflict", f"A backup named {name} already exists.", 409)
    driver = engine.driver_of(call)
    row_id = uuid4()
    # The file is named from the row's id, never from the name a client chose.
    file = f"{row_id.hex}.dump"
    path = f"{BACKUP_DIR}/{file}"
    try:
        await engine.run_in(
            driver,
            server,
            ["pg_dump", "-U", _login(server), "-d", "postgres", "-Fc", "-f", path],
            {},
        )
    except Refused:
        # A half-written dump is removed, so no file is left that no backup row points to.
        with suppress(Refused):
            await engine.run_in(driver, server, ["rm", "-f", path], {})
        raise
    # The time is set here, not left to the database: a server default is not read back in async
    # code.
    row = AzureSqlBackup(id=row_id, instance_id=server.id, name=name, file=file, taken_at=call.now)
    call.session.add(row)
    return arm.answer(_backup_view(target, row), call.request.request_id, 201)


async def set_password(call: Call, driver: Any, server: AzureSqlInstance, password: str) -> None:
    """Changes the admin password inside the server. The password is in the environment and reaches
    psql
    as a psql variable (`:'pw'`), so it is quoted by psql, and it is in no argv word. See docs, "Not
    confirmed"."""
    _need_running(server, "changing the password")
    login = _login(server)
    env = {"PW": password, "ROLE": login, "DB": "postgres"}
    await engine.run_in(driver, server, ["sh", "-c", box.SET_PASSWORD_SCRIPT], env)
