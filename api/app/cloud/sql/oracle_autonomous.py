"""Autonomous Database calls of Oracle's SQL part.

An Autonomous Database here is one PostgreSQL container (see oracle_engine), so the Oracle-only
fields are refused with a sentence. The lifecycle is the cloud's: PROVISIONING, AVAILABLE, STOPPED,
TERMINATED, and the changes in between. Each change locks its row and writes one work request.
"""

from typing import Any

from starlette.responses import Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.sql import oracle_backups as backups
from app.cloud.sql import oracle_engine as engine
from app.cloud.sql import oracle_render as render
from app.cloud.sql import oracle_rows as rows
from app.cloud.sql import oracle_shape as shape
from app.cloud.sql import oracle_work as work
from app.cloud.sql.settings_oracle import sql_settings
from app.cloud.sql.tables_oracle import OracleSqlInstance

KIND = "autonomous"
WORKLOADS = ("OLTP", "DW", "AJD", "APEX", "LH", "VEC")
COMPUTE_MODELS = ("ECPU", "OCPU")
LICENSES = ("LICENSE_INCLUDED", "BRING_YOUR_OWN_LICENSE")
STATES = (
    "PROVISIONING",
    "AVAILABLE",
    "STARTING",
    "STOPPING",
    "STOPPED",
    "RESTARTING",
    "TERMINATING",
    "TERMINATED",
    "UNAVAILABLE",
)
MAX_STORAGE_GB = 512 * 1024
MAX_CPUS = 64
ORACLE_ONLY = "That is an Oracle feature, and this server runs PostgreSQL for Autonomous Database."
NOT_BUILT = "That is not built on this server."
# Fields the create call sends that we refuse: each one is named, so none is silently ignored.
CREATE_REFUSED: dict[str, str] = {
    key: ORACLE_ONLY
    for key in (
        "dbVersion",
        "characterSet",
        "ncharacterSet",
        "inMemoryPercentage",
        "databaseEdition",
        "transportableTablespace",
        "vectorUserConfig",
        "isPreviewVersionWithServiceTermsAccepted",
    )
} | {
    key: NOT_BUILT
    for key in (
        "subscriptionId",
        "availabilityDomain",
        "backupRetentionPeriodInDays",
        "kmsKeyId",
        "vaultId",
        "encryptionKey",
        "byolComputeCountLimit",
        "isAutoScalingEnabled",
        "isAutoScalingForStorageEnabled",
        "isDevTier",
        "isDedicated",
        "autonomousContainerDatabaseId",
        "isAccessControlEnabled",
        "whitelistedIps",
        "arePrimaryWhitelistedIpsUsed",
        "standbyWhitelistedIps",
        "isDataGuardEnabled",
        "isLocalDataGuardEnabled",
        "subnetId",
        "nsgIds",
        "privateEndpointLabel",
        "privateEndpointIp",
        "securityAttributes",
        "customerContacts",
        "isMtlsConnectionRequired",
        "resourcePoolLeaderId",
        "resourcePoolSummary",
        "autonomousMaintenanceScheduleType",
        "autonomousDatabaseMaintenanceWindow",
        "scheduledOperations",
        "dbToolsDetails",
        "isBackupRetentionLocked",
        "secretId",
        "secretVersionNumber",
    )
}
# Fields of an update that are refused. Storage is checked separately, because the same value is
# allowed.
UPDATE_REFUSED: dict[str, str] = {
    key: ORACLE_ONLY for key in ("dbVersion", "inMemoryPercentage", "databaseEdition")
} | {
    key: NOT_BUILT
    for key in (
        "dbName",
        "subscriptionId",
        "availabilityDomain",
        "backupRetentionPeriodInDays",
        "longTermBackupSchedule",
        "isDevTier",
        "isAutoScalingEnabled",
        "isAutoScalingForStorageEnabled",
        "isAccessControlEnabled",
        "whitelistedIps",
        "arePrimaryWhitelistedIpsUsed",
        "standbyWhitelistedIps",
        "isDataGuardEnabled",
        "isLocalDataGuardEnabled",
        "isRefreshableClone",
        "refreshableMode",
        "peerDbId",
        "subnetId",
        "nsgIds",
        "privateEndpointLabel",
        "privateEndpointIp",
        "securityAttributes",
        "customerContacts",
        "isMtlsConnectionRequired",
        "resourcePoolLeaderId",
        "resourcePoolSummary",
        "autonomousMaintenanceScheduleType",
        "autonomousDatabaseMaintenanceWindow",
        "scheduledOperations",
        "dbToolsDetails",
        "vanityUrlDetails",
        "isBackupRetentionLocked",
        "secretId",
        "secretVersionNumber",
        "encryptionKey",
    )
}
BUSY = "The database is not in a state that allows this change."


def _cpus(body: dict[str, Any], *, required: bool) -> int | None:
    for key in ("computeCount", "ocpuCount", "cpuCoreCount"):
        if body.get(key) is not None:
            return shape.integer(body, key, 1, MAX_CPUS)
    if required:
        raise shape.invalid("computeCount is required.")
    return None


def _storage_gb(body: dict[str, Any], *, required: bool) -> int | None:
    """The storage in GB. TB is accepted too, and the two must agree if both are sent."""
    gb = shape.integer(body, "dataStorageSizeInGBs", 1, MAX_STORAGE_GB)
    tb = shape.number(body, "dataStorageSizeInTBs", 0.001, MAX_STORAGE_GB / 1024)
    if tb is not None:
        as_gb = round(tb * 1024)
        if gb is not None and gb != as_gb:
            raise shape.invalid("dataStorageSizeInGBs and dataStorageSizeInTBs disagree.")
        gb = as_gb
    if gb is None and required:
        raise shape.invalid("dataStorageSizeInTBs is required.")
    return gb


def _busy() -> Refused:
    return Refused("IncorrectState", BUSY, 409)


def _settings(body: dict[str, Any], db_name: str) -> dict[str, Any]:
    return {
        "db_name": db_name,
        "engine": "PostgreSQL",
        "workload": shape.pick(shape.text(body, "dbWorkload"), WORKLOADS, "dbWorkload") or "OLTP",
        "compute_model": shape.pick(
            shape.text(body, "computeModel"), COMPUTE_MODELS, "computeModel"
        )
        or "ECPU",
        "license_model": shape.pick(shape.text(body, "licenseModel"), LICENSES, "licenseModel"),
        "freeform_tags": shape.tags(body, "freeformTags"),
        "defined_tags": shape.tags(body, "definedTags"),
    }


async def create_database(call: Call, caller: Caller) -> Response:
    settings = sql_settings()
    engine.require_containers()
    body = shape.body_of(call.request.body)
    shape.refuse_listed(body, CREATE_REFUSED)
    if body.get("source", "NONE") != "NONE":
        raise shape.unbuilt(
            "A database made from a source, such as a copy, is not built on this server."
        )
    if shape.flag(body, "isFreeTier"):
        raise shape.unbuilt("Free tier databases are not built on this server.")
    scope = shape.text(body, "compartmentId", required=True)
    db_name = shape.text(body, "dbName", required=True, limit=14) or ""
    if not shape.DB_NAME.fullmatch(db_name):
        raise shape.invalid("dbName starts with a letter and holds up to 14 letters and digits.")
    name = shape.text(body, "displayName") or db_name
    if not rows.may_use(caller, name):
        raise Refused("NotAuthorized", "This key may not use that name.", 403)
    raw_password = shape.text(body, "adminPassword", required=True, limit=shape.PASSWORD_MAX) or ""
    password = shape.password_ok(raw_password, db_name)
    cpus = _cpus(body, required=True) or 1
    storage_gb = _storage_gb(body, required=True) or 1
    await engine.room_for_one(call.session, settings)
    row = OracleSqlInstance(
        kind=KIND,
        scope=scope or "",
        name=name,
        state="PROVISIONING",
        settings=_settings(body, db_name) | {"cpus": cpus, "storage_gb": storage_gb},
        admin_sealed=engine.seal_password(call.settings, password),
        created_at=call.now,
        updated_at=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    row.host_port = await engine.reserve_port(call.session)
    row.volume = engine.volume_of(row)
    await engine.provision(
        row, engine.postgres_spec(settings, row, password, db_name), storage_gb * 1024
    )
    row.state = "AVAILABLE"
    row.updated_at = call.now
    work_id = await work.record(
        call, row.scope, "CREATE_AUTONOMOUS_DATABASE", shape.ocid(KIND, row.id)
    )
    return render.reply(call, render.database(row), 202, work=work_id)


async def get_database(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.instance(call.session, caller, KIND, value)
    return render.reply(call, render.database(row))


async def list_databases(call: Call, caller: Caller) -> Response:
    query = shape.query_of(call.request.query)
    scope = shape.text(query, "compartmentId", required=True)
    clauses: list[Any] = [
        OracleSqlInstance.kind == KIND,
        OracleSqlInstance.scope == scope,
        rows.visible(OracleSqlInstance, caller),
    ]
    workload = shape.pick(query.get("dbWorkload"), WORKLOADS, "dbWorkload")
    if workload:
        clauses.append(OracleSqlInstance.settings["workload"].as_string() == workload)
    name = shape.text(query, "displayName")
    if name:
        clauses.append(OracleSqlInstance.name == name)
    state = shape.pick(query.get("lifecycleState"), STATES, "lifecycleState")
    if state:
        clauses.append(OracleSqlInstance.state == state)
    found, token = await rows.page(call, OracleSqlInstance, clauses, query)
    return render.reply(call, [render.database(row) for row in found], next_page=token)


async def update_database(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    shape.refuse_listed(body, UPDATE_REFUSED)
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    s = dict(row.settings)
    settings = sql_settings()
    if (name := shape.text(body, "displayName")) is not None:
        if not rows.may_use(caller, name):
            raise Refused("NotAuthorized", "This key may not use that name.", 403)
        row.name = name
    storage = _storage_gb(body, required=False)
    if storage is not None and storage != s["storage_gb"]:
        raise shape.unbuilt("Changing the storage of a database is not built on this server.")
    password = shape.text(body, "adminPassword")
    if password is not None:
        if row.state != "AVAILABLE":
            raise _busy()
        password = shape.password_ok(password, s["db_name"])
        await engine.set_admin_password(row, s["db_name"], password)
        row.admin_sealed = engine.seal_password(call.settings, password)
    cpus = _cpus(body, required=False)
    # An UNAVAILABLE database (its new size did not start) is tried again by the same change.
    if cpus is not None and (cpus != s["cpus"] or row.state == "UNAVAILABLE"):
        if row.state not in ("AVAILABLE", "UNAVAILABLE"):
            raise _busy()
        s["cpus"] = cpus
        # The new spec reads its CPUs from the row, so the row takes the new size first.
        row.settings = dict(s)
        current = password or engine.open_password(call.settings, row)
        row.state = "AVAILABLE"
        await engine.recreate(
            row, engine.postgres_spec(settings, row, current, s["db_name"]), "UNAVAILABLE"
        )
    if (
        workload := shape.pick(shape.text(body, "dbWorkload"), WORKLOADS, "dbWorkload")
    ) is not None:
        s["workload"] = workload
    if (
        model := shape.pick(shape.text(body, "computeModel"), COMPUTE_MODELS, "computeModel")
    ) is not None:
        s["compute_model"] = model
    if (
        license_model := shape.pick(shape.text(body, "licenseModel"), LICENSES, "licenseModel")
    ) is not None:
        s["license_model"] = license_model
    if "freeformTags" in body:
        s["freeform_tags"] = shape.tags(body, "freeformTags")
    if "definedTags" in body:
        s["defined_tags"] = shape.tags(body, "definedTags")
    row.settings = s
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "UPDATE_AUTONOMOUS_DATABASE", shape.ocid(KIND, row.id)
    )
    return render.reply(call, render.database(row), work=work_id)


async def delete_database(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    if row.state in ("TERMINATING", "TERMINATED"):
        raise _busy()
    await engine.remove(row)
    await backups.drop_for(call.session, row.id, call.now)
    row.state = "TERMINATED"
    row.deleted_at = call.now
    row.container = None
    row.volume = None
    row.host_port = None
    row.admin_sealed = None
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "DELETE_AUTONOMOUS_DATABASE", shape.ocid(KIND, row.id)
    )
    return render.reply(call, None, 202, work=work_id)


async def start_database(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    if row.state != "STOPPED":
        raise _busy()
    row.state = "STARTING"
    await engine.start(row)
    row.state = "AVAILABLE"
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "START_AUTONOMOUS_DATABASE", shape.ocid(KIND, row.id)
    )
    return render.reply(call, render.database(row), work=work_id)


async def stop_database(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    if row.state != "AVAILABLE":
        raise _busy()
    row.state = "STOPPING"
    await engine.stop(row)
    row.state = "STOPPED"
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "STOP_AUTONOMOUS_DATABASE", shape.ocid(KIND, row.id)
    )
    return render.reply(call, render.database(row), work=work_id)


async def restart_database(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    if row.state != "AVAILABLE":
        raise _busy()
    row.state = "RESTARTING"
    await engine.stop(row)
    await engine.start(row)
    row.state = "AVAILABLE"
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "RESTART_AUTONOMOUS_DATABASE", shape.ocid(KIND, row.id)
    )
    return render.reply(call, render.database(row), work=work_id)


async def change_compartment(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    scope = shape.text(body, "compartmentId", required=True) or ""
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    row.scope = scope
    rows.touch(call, row)
    work_id = await work.record(call, scope, "MOVE_AUTONOMOUS_DATABASE", shape.ocid(KIND, row.id))
    return render.reply(call, None, 202, work=work_id)
