"""Azure Database for PostgreSQL flexible servers: the server calls.

A server is one Postgres container (see azure_engine). Create, read, update, delete, list, start,
stop, restart, the name check and the point-in-time restore are here. Databases, parameters
(configurations) and backups are in azure_postgres_parts.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.sql import azure_arm as arm
from app.cloud.sql import azure_engine as engine
from app.cloud.sql import azure_postgres_parts as parts
from app.cloud.sql import azure_sizes as sizes
from app.cloud.sql.settings_azure import AzureSqlSettings
from app.cloud.sql.tables_azure import AzureSqlBackup, AzureSqlInstance

KIND = "postgres"
SERVER_TYPE = "flexibleServers"
VERBS = frozenset({"start", "stop", "restart"})
COLLECTIONS = frozenset({"databases", "configurations", "backups"})
# Options that need a network, a zone or Microsoft Entra, which one machine does not have.
REFUSED_NETWORK = (
    "virtualNetworkSubnet",
    "delegatedSubnetResourceId",
    "privateDnsZoneArmResourceId",
)


async def route(call: Call, caller: auth.Caller, target: arm.Target) -> Response:
    """Sends a Postgres call to the server, its verbs, its children, or the list and name check."""
    method = call.request.method
    tail = (target.tail or "").lower()
    if not target.pairs:
        if tail == SERVER_TYPE.lower() and method == "GET":
            return await list_servers(call, caller, target)
        if tail == "checknameavailability" and method == "POST":
            return await name_check(call, target)
        raise parts.not_built(target.tail or method)
    if target.pairs[0][0].lower() == "locations" and tail == "checknameavailability":
        return await name_check(call, target)
    if target.pairs[0][0].lower() != SERVER_TYPE.lower():
        raise parts.not_built(target.pairs[0][0])
    if target.resource_group is None:
        raise Refused("NotSupported", "A server call needs a resource group in its address.")
    name = target.pairs[0][1]
    if len(target.pairs) > 1:
        return await parts.route(call, caller, target, name)
    if tail == "":
        return await server(call, caller, target, name)
    if tail in VERBS and method == "POST":
        return await verb(call, caller, target, name, tail)
    if tail in COLLECTIONS and method == "GET":
        return await parts.list_children(call, caller, target, name, tail)
    raise parts.not_built(tail)


def server_target(row: AzureSqlInstance) -> arm.Target:
    """The address of a server row, as its envelope needs it."""
    return arm.Target(
        row.subscription, row.resource_group or None, arm.POSTGRES, ((SERVER_TYPE, row.name),), None
    )


async def find(call: Call, target: arm.Target) -> AzureSqlInstance:
    """The server the address names (its first pair), or a Not Found refusal in Azure's words."""
    row = await engine.find_row(
        call.session, KIND, target.subscription, target.resource_group, target.pairs[0][1]
    )
    if row is None:
        raise arm.not_found(target)
    return row


async def earliest_of(call: Call, row: AzureSqlInstance) -> str | None:
    """The earliest time the server can be restored to: its oldest backup."""
    found = await call.session.execute(
        select(func.min(AzureSqlBackup.taken_at)).where(AzureSqlBackup.instance_id == row.id)
    )
    when = found.scalar_one()
    return when.isoformat() if when is not None else None


async def view(call: Call, row: AzureSqlInstance) -> dict[str, Any]:
    """The server in Azure's shape. `port` is an addition: Azure's model has no port, so a client
    reads it from this field (see docs/cloud/sql-azure.md)."""
    p = row.properties
    properties: dict[str, Any] = {
        "administratorLogin": p["login"],
        "version": p["version"],
        "state": row.state,
        "fullyQualifiedDomainName": AzureSqlSettings().sql_azure_host,
        "port": row.port,
        "storage": {"storageSizeGB": p["storage_gb"], "autoGrow": "Disabled"},
        "backup": {
            "backupRetentionDays": p["retention_days"],
            "geoRedundantBackup": "Disabled",
            "earliestRestoreDate": await earliest_of(call, row),
        },
        "network": {"publicNetworkAccess": p["public_access"]},
        "highAvailability": {"mode": "Disabled", "state": "NotEnabled"},
        "createMode": p.get("create_mode", "Default"),
    }
    sku = {"name": p["sku"], "tier": p["tier"]}
    return arm.resource(
        server_target(row), properties, location=p["location"], tags=p.get("tags"), sku=sku
    )


async def name_check(call: Call, target: arm.Target) -> Response:
    body = arm.body_of(call)
    name = str(body.get("name", ""))
    if not sizes.SERVER_NAME.fullmatch(name):
        payload = {
            "nameAvailable": False,
            "reason": "Invalid",
            "message": "The name is not allowed.",
        }
        return arm.answer(payload, call.request.request_id)
    query = select(func.count()).where(
        AzureSqlInstance.kind == KIND,
        AzureSqlInstance.subscription == target.subscription,
        AzureSqlInstance.name == name,
    )
    taken = (await call.session.execute(query)).scalar_one() > 0
    payload: dict[str, Any] = {"nameAvailable": not taken}
    if taken:
        payload |= {"reason": "AlreadyExists", "message": f"The name '{name}' is already in use."}
    return arm.answer(payload, call.request.request_id)


async def list_servers(call: Call, caller: auth.Caller, target: arm.Target) -> Response:
    query = select(AzureSqlInstance).where(
        AzureSqlInstance.kind == KIND,
        AzureSqlInstance.subscription == target.subscription,
    )
    if target.resource_group is not None:
        query = query.where(AzureSqlInstance.resource_group == target.resource_group)
    rows = (await call.session.execute(query.order_by(AzureSqlInstance.name))).scalars().all()
    items = [
        await view(call, row)
        for row in rows
        if caller.sql_prefix is not None and row.name.startswith(caller.sql_prefix)
    ]
    return arm.answer(arm.list_of(items), call.request.request_id)


async def server(call: Call, caller: auth.Caller, target: arm.Target, name: str) -> Response:
    method = call.request.method
    arm.may_use(caller, name)
    if method == "PUT":
        return await put(call, caller, target, name)
    if method == "GET":
        row = await find(call, target)
        return arm.answer(await view(call, row), call.request.request_id)
    if method == "PATCH":
        row = await find(call, target)
        body = arm.body_of(call)
        await update(call, row, body, arm.properties_of(body))
        return arm.answer(await view(call, row), call.request.request_id)
    if method == "DELETE":
        await delete(call, await find(call, target))
        return arm.empty(call.request.request_id)
    raise parts.not_built(method)


async def put(call: Call, caller: auth.Caller, target: arm.Target, name: str) -> Response:
    """Create when the name is new, update when it exists (Azure's PUT does both)."""
    arm.check_name(name, sizes.SERVER_NAME, "server")
    body = arm.body_of(call)
    props = arm.properties_of(body)
    row = await engine.find_row(
        call.session, KIND, target.subscription, target.resource_group, name
    )
    if row is not None:
        await update(call, row, body, props)
        return arm.answer(await view(call, row), call.request.request_id, 200)
    row = await create(call, caller, target, name, body, props)
    return arm.answer(await view(call, row), call.request.request_id, 201)


def _location(body: dict[str, Any]) -> str:
    location = body.get("location")
    if not isinstance(location, str) or not location:
        raise Refused("InvalidParameter", "The location is required.")
    return location


def _storage_gb(props: dict[str, Any]) -> int:
    size = (props.get("storage") or {}).get("storageSizeGB", 32)
    if not isinstance(size, int) or isinstance(size, bool) or not 32 <= size <= 16384:
        raise Refused("InvalidParameter", "The storage size must be 32 to 16384 GB.")
    return size


def _retention(props: dict[str, Any], default: int = 7) -> int:
    days = (props.get("backup") or {}).get("backupRetentionDays", default)
    if not isinstance(days, int) or isinstance(days, bool) or not 7 <= days <= 35:
        raise Refused("InvalidParameter", "The backup retention must be 7 to 35 days.")
    return days


def _public_access(props: dict[str, Any], default: str = "Enabled") -> str:
    value = (props.get("network") or {}).get("publicNetworkAccess", default)
    return sizes.check_choice(value, frozenset({"Enabled", "Disabled"}), "network access")


def check_network(props: dict[str, Any]) -> None:
    """Refuses the options that need a network, a zone or Entra, which this machine does not
    have."""
    if any(key in (props.get("network") or {}) for key in REFUSED_NETWORK):
        raise Refused("NotSupported", "A virtual network cannot be used on this server.")
    if (props.get("highAvailability") or {}).get("mode", "Disabled") != "Disabled":
        raise Refused("NotSupported", "High availability is not available on this server.")
    auth_config = props.get("authConfig") or {}
    if auth_config.get("activeDirectoryAuth", "Disabled") != "Disabled":
        raise Refused("NotSupported", "Microsoft Entra sign-in is not available on this server.")
    encryption = props.get("dataEncryption") or {}
    if encryption.get("type", "SystemManaged") != "SystemManaged":
        raise Refused("NotSupported", "Customer keys are not available on this server.")


async def create(
    call: Call,
    caller: auth.Caller,
    target: arm.Target,
    name: str,
    body: dict[str, Any],
    props: dict[str, Any],
) -> AzureSqlInstance:
    mode = props.get("createMode", "Default")
    if mode == "PointInTimeRestore":
        return await restore(call, caller, target, name, body, props)
    if mode != "Default":
        raise Refused("NotSupported", f"The create mode '{mode}' is not available on this server.")
    settings = engine.enabled_settings()
    driver = engine.driver_of(call)
    version = sizes.check_choice(props.get("version"), sizes.POSTGRES_VERSIONS, "version")
    login = props.get("administratorLogin")
    password = props.get("administratorLoginPassword")
    if not isinstance(login, str) or not isinstance(password, str):
        raise Refused("InvalidParameter", "An administrator login and password are required.")
    sizes.check_login(login)
    sizes.check_password(password)
    check_network(props)
    sku = arm.sku_of(body.get("sku"))
    cpus, memory = sizes.postgres_sku(str(sku.get("name", "")), str(sku.get("tier", "")))
    storage = _storage_gb(props)
    row = await engine.book_row(
        call.session,
        settings,
        kind=KIND,
        target=target,
        name=name,
        memory_mb=memory,
        cpus=cpus,
        location=_location(body),
    )
    row.properties |= {
        "login": login,
        "version": version,
        "storage_gb": storage,
        "retention_days": _retention(props),
        "public_access": _public_access(props),
        "sku": sku.get("name"),
        "tier": sku.get("tier"),
        "tags": body.get("tags") or {},
    }
    env = {"POSTGRES_USER": login, "POSTGRES_PASSWORD": password, "POSTGRES_DB": "postgres"}
    args = await engine.parameter_args(call.session, row)
    spec = engine.postgres_spec(settings, row, version=version, cpus=cpus, env=env, args=args)
    try:
        await engine.launch(driver, row, spec, volume_mb=storage * 1024)
        await engine.wait_until_ready(driver, row, _ready_argv(login), {})
    except Exception:
        # No row keeps a failed server, so its container and volumes are removed here.
        await engine.discard(driver, row)
        raise
    row.state = "Ready"
    return row


def _ready_argv(login: str) -> list[str]:
    return ["pg_isready", "-U", login, "-d", "postgres"]


async def restore(
    call: Call,
    caller: auth.Caller,
    target: arm.Target,
    name: str,
    body: dict[str, Any],
    props: dict[str, Any],
) -> AzureSqlInstance:
    """A new server from the newest backup at or before the time asked for. The restore takes the
    password sent with it, since the old one is not kept (see docs, "Not confirmed")."""
    source_target = arm.parse(str(props.get("sourceServerResourceId", "")))
    if (
        source_target is None
        or not source_target.pairs
        or source_target.resource_group is None
        or source_target.namespace != arm.POSTGRES
    ):
        raise Refused("InvalidParameter", "The source server id is not an id of this server.")
    # The source is another server's data, so the key must own its name, as for any other call.
    arm.may_use(caller, source_target.pairs[0][1])
    source = await find(call, source_target)
    when = _restore_time(props)
    backup = (
        await call.session.execute(
            select(AzureSqlBackup)
            .where(AzureSqlBackup.instance_id == source.id, AzureSqlBackup.taken_at <= when)
            .order_by(AzureSqlBackup.taken_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if backup is None:
        raise Refused(
            "NotSupported",
            "No backup was taken at or before that time. Only backups taken by hand are kept here.",
        )
    password = props.get("administratorLoginPassword")
    if not isinstance(password, str):
        raise Refused("InvalidParameter", "The restored server needs an administrator password.")
    sizes.check_password(password)
    settings = engine.enabled_settings()
    driver = engine.driver_of(call)
    src = source.properties
    cpus, memory = sizes.postgres_sku(src["sku"], src["tier"])
    row = await engine.book_row(
        call.session,
        settings,
        kind=KIND,
        target=target,
        name=name,
        memory_mb=memory,
        cpus=cpus,
        location=_location(body),
    )
    row.properties |= {
        "login": src["login"],
        "version": src["version"],
        "storage_gb": src["storage_gb"],
        "retention_days": src["retention_days"],
        "public_access": src["public_access"],
        "sku": src["sku"],
        "tier": src["tier"],
        "tags": body.get("tags") or {},
        "create_mode": "PointInTimeRestore",
    }
    env = {"POSTGRES_USER": src["login"], "POSTGRES_PASSWORD": password, "POSTGRES_DB": "postgres"}
    args = await engine.parameter_args(call.session, row)
    spec = engine.postgres_spec(
        settings,
        row,
        version=src["version"],
        cpus=cpus,
        env=env,
        args=args,
        restore_from=engine.backup_volume(source.volume),
    )
    restore_argv = [
        "pg_restore",
        "-U",
        src["login"],
        "-d",
        "postgres",
        "--clean",
        "--if-exists",
        f"/restore/{backup.file}",
    ]
    try:
        await engine.launch(driver, row, spec, volume_mb=src["storage_gb"] * 1024)
        await engine.wait_until_ready(driver, row, _ready_argv(src["login"]), {})
        await engine.run_in(driver, row, restore_argv, {})
    except Exception:
        # No row keeps a failed restore, so its container and volumes are removed here.
        await engine.discard(driver, row)
        raise
    row.state = "Ready"
    return row


def _restore_time(props: dict[str, Any]) -> datetime:
    text = str(props.get("pointInTimeUTC", ""))
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise Refused("InvalidParameter", "The restore time must be an ISO 8601 time.") from None
    if when.tzinfo is None:
        raise Refused("InvalidParameter", "The restore time must say its time zone.")
    return when.astimezone(UTC)


async def update(
    call: Call, row: AzureSqlInstance, body: dict[str, Any], props: dict[str, Any]
) -> None:
    """Changes what Azure lets change on a running server: the size, the password, the retention,
    the network access and the tags. Version, login and storage size cannot change here."""
    check_network(props)
    p = dict(row.properties)
    if "version" in props and str(props["version"]) != p["version"]:
        raise Refused("NotSupported", "A major version upgrade is not available on this server.")
    if "administratorLogin" in props and props["administratorLogin"] != p["login"]:
        raise Refused("NotSupported", "The administrator login cannot be changed.")
    storage = props.get("storage") or {}
    if "storageSizeGB" in storage and storage["storageSizeGB"] != p["storage_gb"]:
        raise Refused("NotSupported", "The storage size cannot change on this server.")
    if "backup" in props:
        p["retention_days"] = _retention(props, p["retention_days"])
    if "network" in props:
        p["public_access"] = _public_access(props, p["public_access"])
    if "tags" in body:
        p["tags"] = body["tags"] or {}
    driver = engine.driver_of(call)
    resize = False
    if body.get("sku") is not None:
        sku = arm.sku_of(body["sku"])
        cpus, memory = sizes.postgres_sku(str(sku.get("name", "")), str(sku.get("tier", "")))
        resize = memory != row.memory_mb or cpus != p["cpus"]
        p |= {"sku": sku.get("name"), "tier": sku.get("tier"), "cpus": cpus}
        row.memory_mb = memory
    if "administratorLoginPassword" in props:
        password = props["administratorLoginPassword"]
        if not isinstance(password, str):
            raise Refused("InvalidParameter", "The password must be text.")
        sizes.check_password(password)
        await parts.set_password(call, driver, row, password)
    row.properties = p
    if resize:
        await engine.recreate_postgres(call.session, driver, row, keep_running=row.state == "Ready")


async def delete(call: Call, row: AzureSqlInstance) -> None:
    await engine.retire(engine.driver_of(call), row)
    await call.session.delete(row)


async def verb(
    call: Call, caller: auth.Caller, target: arm.Target, name: str, word: str
) -> Response:
    arm.may_use(caller, name)
    row = await find(call, target)
    driver = engine.driver_of(call)
    if word == "stop":
        await engine.halt(driver, row)
    elif word == "start" and row.state == "Ready" and row.container_id is not None:
        return arm.empty(call.request.request_id)
    else:
        # Start and restart both make the container again, so the current parameters apply.
        await engine.recreate_postgres(call.session, driver, row)
    return arm.empty(call.request.request_id)
