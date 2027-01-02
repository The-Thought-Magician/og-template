"""RDS instances: create, describe, change, start, stop, reboot, delete and restore from a snapshot.

An instance is one Postgres container with its own volume, on 127.0.0.1 at its endpoint port.
Options this server cannot make true (standby copies, networks, encryption, backups, read replicas)
are refused with a plain sentence; they are never taken and ignored.
"""

from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.sql import amazon_runs as runs
from app.cloud.sql.amazon_common import (
    Ask,
    check_capacity,
    endpoint,
    instance,
    may_use,
    must_be_new,
    need_key,
    page,
    password,
    port_for,
    require_status,
    seal,
    tag_list,
    used_ports,
    visible_instances,
)
from app.cloud.sql.amazon_engines import (
    check_name,
    check_storage,
    engine_for,
    memory_for,
    version_for,
)
from app.cloud.sql.amazon_query import Params
from app.cloud.sql.amazon_rds_snaps import write_snapshot
from app.cloud.sql.amazon_xml import Many
from app.cloud.sql.tables_sql_amazon import (
    CloudSqlInstance,
    CloudSqlParameterGroup,
    CloudSqlSnapshot,
)

NOT_TAKEN = {
    "MultiAZ": "this server keeps one copy on one machine, so Multi-AZ is not run.",
    "PubliclyAccessible": "every instance listens on 127.0.0.1 only.",
    "DBSubnetGroupName": "this server has no networks or subnets.",
    "VpcSecurityGroupIds": "this server has no security groups.",
    "DBSecurityGroups": "this server has no security groups.",
    "AvailabilityZone": "this server has no availability zones.",
    "BackupRetentionPeriod": "this server has no automatic backups; use CreateDBSnapshot.",
    "PreferredBackupWindow": "this server has no automatic backups; use CreateDBSnapshot.",
    "PreferredMaintenanceWindow": "this server has no maintenance windows.",
    "StorageEncrypted": "volumes are not encrypted by this server.",
    "KmsKeyId": "this server has no KMS keys.",
    "StorageType": "this server has one storage type.",
    "Iops": "this server has no provisioned IOPS.",
    "StorageThroughput": "this server has no provisioned throughput.",
    "LicenseModel": "Postgres has no license model to choose.",
    "OptionGroupName": "this server has no option groups.",
    "CharacterSetName": "this server uses the character set of its image.",
    "NcharCharacterSetName": "Postgres has no national character set.",
    "ForceFailover": "this server has no standby to fail over to.",
    "DetachFromDBCapacityReservation": "this server has no capacity reservations.",
    "DBClusterIdentifier": "this server has no clusters.",
    "Filters": "filters are not run on this server; read the list and filter it in your code.",
    "TdeCredentialArn": "this server has no TDE.",
    "TdeCredentialPassword": "this server has no TDE.",
    "MonitoringInterval": "this server has no enhanced monitoring.",
    "MonitoringRoleArn": "this server has no enhanced monitoring.",
    "Domain": "this server has no Active Directory domains.",
    "EnableIAMDatabaseAuthentication": "this server has no IAM sign-in for Postgres.",
    "DeletionProtection": "this server does not guard instances with deletion protection.",
    "CopyTagsToSnapshot": "tags are always copied to a snapshot here.",
    "AutoMinorVersionUpgrade": "this server does not upgrade versions by itself.",
}
CREATE_ALLOWED = {
    "DBInstanceIdentifier",
    "DBInstanceClass",
    "Engine",
    "AllocatedStorage",
    "MasterUsername",
    "MasterUserPassword",
    "DBName",
    "EngineVersion",
    "Port",
    "Tags",
    "DBParameterGroupName",
}
# Each of these is accepted only as false, the one value this server can do.
FALSE_ONLY = {"MultiAZ", "PubliclyAccessible"}
MODIFY_ALLOWED = {
    "DBInstanceIdentifier",
    "ApplyImmediately",
    "DBInstanceClass",
    "AllocatedStorage",
    "MasterUserPassword",
    "DBParameterGroupName",
    "NewDBInstanceIdentifier",
}
RESTORE_ALLOWED = {
    "DBInstanceIdentifier",
    "DBSnapshotIdentifier",
    "DBInstanceClass",
    "Port",
    "DBParameterGroupName",
    "Tags",
    "AllocatedStorage",
}
DESCRIBE_ALLOWED = {"DBInstanceIdentifier", "MaxRecords", "Marker"}
DEFAULT_STORAGE = 20


def refuse_unsupported(params: Params, allowed: set[str]) -> None:
    """Refuses names not on the list, with the reason when there is one. FALSE_ONLY names are
    accepted as false and refused as true."""
    params.reject(allowed | FALSE_ONLY, NOT_TAKEN)
    for name in sorted(FALSE_ONLY & params.top_names()):
        if params.flag(name):
            raise Refused("UnsupportedOperation", f"{name}: {NOT_TAKEN[name]}", 400)


def view(ask: Ask, row: CloudSqlInstance) -> dict[str, Any]:
    groups = None
    if row.parameter_group:
        groups = Many(
            "DBParameterGroups",
            "DBParameterGroup",
            [{"DBParameterGroupName": row.parameter_group, "ParameterApplyStatus": "in-sync"}],
        )
    return {
        "DBInstanceIdentifier": row.name,
        "DBInstanceClass": row.instance_class,
        "Engine": row.engine,
        "DBInstanceStatus": row.status,
        "MasterUsername": row.master_user,
        "DBName": row.db_name or "postgres",
        "Endpoint": endpoint(row.port),
        "AllocatedStorage": row.storage_gb,
        "InstanceCreateTime": row.created_at,
        "EngineVersion": row.engine_version,
        "DBInstanceArn": ask.arn("db", row.name),
        "DBParameterGroups": groups,
        "MultiAZ": False,
        "PubliclyAccessible": False,
        "AutoMinorVersionUpgrade": False,
        "BackupRetentionPeriod": 0,
        "TagList": tag_list(row.tags),
    }


async def _group(ask: Ask, name: str, engine_version: str) -> CloudSqlParameterGroup:
    group = await ask.session.scalar(
        select(CloudSqlParameterGroup).where(
            CloudSqlParameterGroup.kind == "rds", CloudSqlParameterGroup.name == name
        )
    )
    if group is None or not may_use(ask, name):
        raise Refused("DBParameterGroupNotFound", f"DBParameterGroup {name} not found.", 404)
    if group.family != f"postgres{engine_version}":
        raise Refused(
            "InvalidParameterCombination",
            f"The parameter group family {group.family} does not fit Postgres {engine_version}.",
            400,
        )
    return group


async def create_db_instance(ask: Ask) -> dict[str, Any]:
    p = ask.params
    refuse_unsupported(p, CREATE_ALLOWED)
    name = check_name(p.text("DBInstanceIdentifier", required=True) or "", "InvalidParameterValue")
    need_key(ask, name)
    await must_be_new(ask, "rds", name)
    engine = engine_for("rds", p.text("Engine", required=True) or "")
    version = version_for(engine, p.text("EngineVersion"))
    instance_class = p.text("DBInstanceClass", required=True) or ""
    memory_for(instance_class)
    storage = check_storage(p.integer("AllocatedStorage", 1, 65536, required=True))
    master = runs.master_name(p.text("MasterUsername", required=True))
    plain = password(p.text("MasterUserPassword", required=True))
    db_name = runs.master_name(p.text("DBName"))
    group_name = p.text("DBParameterGroupName")
    group = await _group(ask, group_name, version) if group_name is not None else None
    await check_capacity(ask)
    port = port_for(ask, p.integer("Port", 1, 65535), await used_ports(ask.session), "rds")
    row = CloudSqlInstance(
        kind="rds",
        name=name,
        engine=engine.name,
        engine_version=version,
        instance_class=instance_class,
        storage_gb=storage or DEFAULT_STORAGE,
        master_user=master,
        db_name=db_name,
        secret=seal(ask, plain or ""),
        parameter_group=group.name if group else None,
        parameters=dict(group.parameters) if group else {},
        status="creating",
        container_id=None,
        volume=None,
        created_at=ask.now,
        port=port,
        tags=p.tags(),
    )
    ask.session.add(row)
    await runs.launch(ask, row)
    return {"DBInstance": view(ask, row)}


async def describe_db_instances(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject(DESCRIBE_ALLOWED, NOT_TAKEN)
    name = p.text("DBInstanceIdentifier")
    rows = [await instance(ask, name)] if name else await visible_instances(ask)
    chunk, marker = page(rows, lambda row: row.name, p)
    for row in chunk:
        await runs.tick(ask, row)
    return {
        "DBInstances": Many("DBInstances", "DBInstance", [view(ask, row) for row in chunk]),
        "Marker": marker,
    }


async def delete_db_instance(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject(
        {
            "DBInstanceIdentifier",
            "SkipFinalSnapshot",
            "FinalDBSnapshotIdentifier",
            "DeleteAutomatedBackups",
        },
        NOT_TAKEN,
    )
    row = await instance(ask, p.text("DBInstanceIdentifier", required=True) or "")
    skip = p.flag("SkipFinalSnapshot")
    final = p.text("FinalDBSnapshotIdentifier")
    if not skip:
        if final is None:
            raise Refused(
                "InvalidParameterCombination",
                "FinalDBSnapshotIdentifier is required unless SkipFinalSnapshot is true.",
                400,
            )
        await _save_snapshot(ask, row, final)
    # DeleteAutomatedBackups is accepted and has no effect: this server keeps no automated backups.
    await runs.remove(ask, row)
    shown = view(ask, row) | {"DBInstanceStatus": "deleting"}
    await ask.session.delete(row)
    return {"DBInstance": shown}


async def _save_snapshot(ask: Ask, row: CloudSqlInstance, name: str) -> None:
    """A snapshot taken before a stop or a delete. The instance must be available."""
    require_status(row, "available")
    await write_snapshot(ask, row, name)


async def modify_db_instance(ask: Ask) -> dict[str, Any]:
    p = ask.params
    refuse_unsupported(p, MODIFY_ALLOWED)
    row = await instance(ask, p.text("DBInstanceIdentifier", required=True) or "")
    changed_size = False
    new_class = p.text("DBInstanceClass")
    if new_class is not None and new_class != row.instance_class:
        memory_for(new_class)
        row.instance_class = new_class
        changed_size = True
    storage = check_storage(p.integer("AllocatedStorage", 1, 65536))
    if storage is not None:
        if row.storage_gb is not None and storage < row.storage_gb:
            raise Refused("InvalidParameterValue", "AllocatedStorage cannot be made smaller.", 400)
        row.storage_gb = storage
    group_name = p.text("DBParameterGroupName")
    if group_name is not None:
        group = await _group(ask, group_name, row.engine_version)
        row.parameter_group = group.name
        row.parameters = dict(group.parameters)
        changed_size = True
    plain = password(p.text("MasterUserPassword"))
    if plain is not None:
        require_status(row, "available")
        await runs.set_master_password(ask, row, plain)
    # A failed instance is tried again by this call: its container is made again, with the volume
    # kept.
    if changed_size or row.status == "failed":
        require_status(row, "available", "failed")
        await runs.recreate(ask, row)
    new_name = p.text("NewDBInstanceIdentifier")
    if new_name is not None and new_name != row.name:
        new_name = check_name(new_name, "InvalidParameterValue")
        need_key(ask, new_name)
        await must_be_new(ask, "rds", new_name)
        row.name = new_name
    return {"DBInstance": view(ask, row)}


async def start_db_instance(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject({"DBInstanceIdentifier", "DBCapacityReservationIdentifier"}, NOT_TAKEN)
    row = await instance(ask, p.text("DBInstanceIdentifier", required=True) or "")
    require_status(row, "stopped")
    await runs.start(ask, row)
    return {"DBInstance": view(ask, row)}


async def stop_db_instance(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject(
        {"DBInstanceIdentifier", "DBSnapshotIdentifier", "DetachFromDBCapacityReservation"},
        NOT_TAKEN,
    )
    row = await instance(ask, p.text("DBInstanceIdentifier", required=True) or "")
    require_status(row, "available")
    if p.text("DBSnapshotIdentifier") is not None:
        await _save_snapshot(ask, row, p.text("DBSnapshotIdentifier") or "")
    await runs.stop(ask, row)
    return {"DBInstance": view(ask, row)}


async def reboot_db_instance(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject({"DBInstanceIdentifier", "ForceFailover"}, NOT_TAKEN)
    row = await instance(ask, p.text("DBInstanceIdentifier", required=True) or "")
    require_status(row, "available")
    await runs.reboot(ask, row)
    return {"DBInstance": view(ask, row)}


async def restore_db_instance(ask: Ask) -> dict[str, Any]:
    p = ask.params
    refuse_unsupported(p, RESTORE_ALLOWED)
    name = check_name(p.text("DBInstanceIdentifier", required=True) or "", "InvalidParameterValue")
    need_key(ask, name)
    snap_name = p.text("DBSnapshotIdentifier", required=True) or ""
    # A shared lock: a delete of this snapshot waits until this restore has its row, and the
    # restore sees the snapshot gone if the delete came first.
    snap = await ask.session.scalar(
        select(CloudSqlSnapshot)
        .where(CloudSqlSnapshot.kind == "rds", CloudSqlSnapshot.name == snap_name)
        .with_for_update(read=True)
    )
    if snap is None or not may_use(ask, snap_name):
        raise Refused("DBSnapshotNotFound", f"DBSnapshot {snap_name} not found.", 404)
    await must_be_new(ask, "rds", name)
    group_name = p.text("DBParameterGroupName")
    group = await _group(ask, group_name, snap.engine_version) if group_name is not None else None
    await check_capacity(ask)
    memory_for(p.text("DBInstanceClass") or snap.instance_class)
    port = port_for(ask, p.integer("Port", 1, 65535), await used_ports(ask.session), "rds")
    row = CloudSqlInstance(
        kind="rds",
        name=name,
        engine=snap.engine,
        engine_version=snap.engine_version,
        instance_class=p.text("DBInstanceClass") or snap.instance_class,
        storage_gb=p.integer("AllocatedStorage", 20, 1024) or snap.storage_gb or DEFAULT_STORAGE,
        master_user=snap.master_user,
        db_name=snap.db_name,
        secret=snap.secret,
        parameter_group=group.name if group else None,
        parameters=dict(group.parameters) if group else {},
        status="creating",
        container_id=None,
        volume=None,
        created_at=ask.now,
        port=port,
        pending_restore=snap.name,
        tags=p.tags(),
    )
    ask.session.add(row)
    await runs.launch(ask, row)
    return {"DBInstance": view(ask, row)}
