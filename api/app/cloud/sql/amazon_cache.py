"""ElastiCache cache clusters, each one Valkey container with one node, on 127.0.0.1.

Replication groups, cache subnets and security groups, multiple nodes, encryption in transit,
log delivery and changing the token of a running cache are refused with a plain sentence.
"""

from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.sql import amazon_runs as runs
from app.cloud.sql.amazon_cache_snaps import write_snapshot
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
    used_ports,
    visible_instances,
)
from app.cloud.sql.amazon_engines import (
    check_name,
    engine_for,
    family_ok,
    memory_for,
    version_for,
)
from app.cloud.sql.amazon_query import Params
from app.cloud.sql.amazon_xml import Many
from app.cloud.sql.tables_sql_amazon import (
    CloudSqlInstance,
    CloudSqlParameterGroup,
    CloudSqlSnapshot,
)

KIND = "elasticache"
NOT_TAKEN = {
    "ReplicationGroupId": "replication groups are not run; a cache is one node.",
    "AZMode": "this server has no availability zones.",
    "PreferredAvailabilityZone": "this server has no availability zones.",
    "PreferredAvailabilityZones": "this server has no availability zones.",
    "NewAvailabilityZones": "this server has no availability zones.",
    "CacheSubnetGroupName": "this server has no cache subnets.",
    "CacheSecurityGroupNames": "this server has no security groups.",
    "SecurityGroupIds": "this server has no security groups.",
    "SnapshotArns": "snapshots are taken from this server only; use SnapshotName.",
    "NotificationTopicArn": "this server sends no topic notices.",
    "NotificationTopicStatus": "this server sends no topic notices.",
    "SnapshotRetentionLimit": "this server keeps snapshots until they are deleted.",
    "SnapshotWindow": "this server keeps no automatic snapshots.",
    "PreferredMaintenanceWindow": "this server has no maintenance windows.",
    "LogDeliveryConfigurations": "this server delivers no logs.",
    "TransitEncryptionEnabled": "connections are not encrypted by this server.",
    "TransitEncryptionMode": "connections are not encrypted by this server.",
    "AtRestEncryptionEnabled": "data is not encrypted by this server.",
    "NetworkType": "this server has one network type.",
    "IpDiscovery": "this server has one network type.",
    "OutpostMode": "this server has no Outposts.",
    "PreferredOutpostArn": "this server has no Outposts.",
    "PreferredOutpostArns": "this server has no Outposts.",
    "AutoMinorVersionUpgrade": "this server does not upgrade versions by itself.",
    "ScaleConfig": "this server has no online scaling.",
    "AuthTokenUpdateStrategy": "changing a token on a running cache is not run here.",
    "Filters": "filters are not run on this server; read the list and filter it in your code.",
    "ShowCacheNodeInfo": "node details are always shown.",
    "ShowCacheClustersNotInReplicationGroups": "every cache is shown.",
}
CREATE_ALLOWED = {
    "CacheClusterId",
    "Engine",
    "EngineVersion",
    "CacheNodeType",
    "NumCacheNodes",
    "CacheParameterGroupName",
    "Port",
    "Tags",
    "SnapshotName",
    "AuthToken",
}
MODIFY_ALLOWED = {
    "CacheClusterId",
    "ApplyImmediately",
    "CacheNodeType",
    "CacheParameterGroupName",
    "NumCacheNodes",
}
DESCRIBE_ALLOWED = {
    "CacheClusterId",
    "MaxRecords",
    "Marker",
    "ShowCacheNodeInfo",
    "ShowCacheClustersNotInReplicationGroups",
}


def view(ask: Ask, row: CloudSqlInstance) -> dict[str, Any]:
    group = None
    if row.parameter_group:
        group = {"CacheParameterGroupName": row.parameter_group, "ParameterApplyStatus": "in-sync"}
    return {
        "CacheClusterId": row.name,
        "CacheNodeType": row.instance_class,
        "Engine": row.engine,
        "EngineVersion": row.engine_version,
        "CacheClusterStatus": row.status,
        "NumCacheNodes": 1,
        "CacheClusterCreateTime": row.created_at,
        "CacheParameterGroup": group,
        "CacheNodes": Many(
            "CacheNodes",
            "CacheNode",
            [
                {
                    "CacheNodeId": "0001",
                    "CacheNodeStatus": row.status,
                    "Endpoint": endpoint(row.port),
                }
            ],
        ),
        "ARN": ask.arn("cluster", row.name),
        "AuthTokenEnabled": row.secret is not None,
        "TransitEncryptionEnabled": False,
        "AtRestEncryptionEnabled": False,
        "AutoMinorVersionUpgrade": False,
    }


async def _group(ask: Ask, name: str) -> CloudSqlParameterGroup:
    # Every Valkey version this server runs is in the one family, valkey8, so no version check.
    group = await ask.session.scalar(
        select(CloudSqlParameterGroup).where(
            CloudSqlParameterGroup.kind == KIND, CloudSqlParameterGroup.name == name
        )
    )
    if group is None or not may_use(ask, name):
        raise Refused("CacheParameterGroupNotFound", f"CacheParameterGroup {name} not found.", 404)
    family_ok(KIND, group.family)
    return group


async def _restore_source(ask: Ask, name: str | None, version: str) -> CloudSqlSnapshot | None:
    if name is None:
        return None
    # A shared lock, as in the RDS restore: a delete of this snapshot waits for the new cache's row.
    snap = await ask.session.scalar(
        select(CloudSqlSnapshot)
        .where(CloudSqlSnapshot.kind == KIND, CloudSqlSnapshot.name == name)
        .with_for_update(read=True)
    )
    if snap is None or not may_use(ask, name):
        raise Refused("SnapshotNotFoundFault", f"Snapshot {name} not found.", 404)
    if snap.engine_version != version:
        raise Refused(
            "InvalidParameterCombination",
            f"The snapshot is for Valkey {snap.engine_version}, not {version}.",
            400,
        )
    return snap


async def create_cache_cluster(ask: Ask) -> dict[str, Any]:
    p: Params = ask.params
    p.reject(CREATE_ALLOWED, NOT_TAKEN)
    name = check_name(p.text("CacheClusterId", required=True) or "", "InvalidParameterValue")
    need_key(ask, name)
    await must_be_new(ask, KIND, name)
    engine = engine_for(KIND, p.text("Engine", required=True) or "")
    version = version_for(engine, p.text("EngineVersion"))
    node_type = p.text("CacheNodeType", required=True) or ""
    memory_for(node_type)
    p.integer("NumCacheNodes", 1, 1)  # a cache here has one node; other counts are refused
    group_name = p.text("CacheParameterGroupName")
    group = await _group(ask, group_name) if group_name is not None else None
    source = await _restore_source(ask, p.text("SnapshotName"), version)
    token = password(p.text("AuthToken"))
    await check_capacity(ask)
    port = port_for(ask, p.integer("Port", 1, 65535), await used_ports(ask.session), KIND)
    row = CloudSqlInstance(
        kind=KIND,
        name=name,
        engine=engine.name,
        engine_version=version,
        instance_class=node_type,
        secret=seal(ask, token) if token else None,
        parameter_group=group.name if group else None,
        parameters=dict(group.parameters) if group else {},
        status="creating",
        container_id=None,
        volume=None,
        created_at=ask.now,
        port=port,
        pending_restore=source.name if source else None,
        tags=p.tags(),
    )
    ask.session.add(row)
    await runs.launch(ask, row)
    return {"CacheCluster": view(ask, row)}


async def describe_cache_clusters(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject(DESCRIBE_ALLOWED, NOT_TAKEN)
    # Nodes and every cache are always shown; the answer to "false" cannot be given, so it is
    # refused.
    for name in ("ShowCacheNodeInfo", "ShowCacheClustersNotInReplicationGroups"):
        if not p.flag(name, True):
            raise Refused("UnsupportedOperation", f"{name}: {NOT_TAKEN[name]}", 400)
    name = p.text("CacheClusterId")
    rows = [await instance(ask, name)] if name else await visible_instances(ask)
    chunk, marker = page(rows, lambda row: row.name, p)
    for row in chunk:
        await runs.tick(ask, row)
    return {
        "CacheClusters": Many("CacheClusters", "CacheCluster", [view(ask, r) for r in chunk]),
        "Marker": marker,
    }


async def delete_cache_cluster(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject({"CacheClusterId", "FinalSnapshotIdentifier"}, NOT_TAKEN)
    row = await instance(ask, p.text("CacheClusterId", required=True) or "")
    final = p.text("FinalSnapshotIdentifier")
    if final is not None:
        require_status(row, "available")
        await write_snapshot(ask, row, final)
    await runs.remove(ask, row)
    shown = view(ask, row) | {"CacheClusterStatus": "deleting"}
    await ask.session.delete(row)
    return {"CacheCluster": shown}


async def modify_cache_cluster(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject(MODIFY_ALLOWED, NOT_TAKEN | {"EngineVersion": "changing the version is not run here."})
    row = await instance(ask, p.text("CacheClusterId", required=True) or "")
    changed = False
    node_type = p.text("CacheNodeType")
    if node_type is not None and node_type != row.instance_class:
        memory_for(node_type)
        row.instance_class = node_type
        changed = True
    group_name = p.text("CacheParameterGroupName")
    if group_name is not None:
        group = await _group(ask, group_name)
        row.parameter_group = group.name
        row.parameters = dict(group.parameters)
        changed = True
    p.integer("NumCacheNodes", 1, 1)  # a cache here has one node; other counts are refused
    # A failed cache is tried again by this call: its container is made again, with the volume kept.
    if changed or row.status == "failed":
        require_status(row, "available", "failed")
        await runs.recreate(ask, row)
    return {"CacheCluster": view(ask, row)}


async def reboot_cache_cluster(ask: Ask) -> dict[str, Any]:
    p = ask.params
    p.reject({"CacheClusterId", "CacheNodeIdsToReboot"}, NOT_TAKEN)
    row = await instance(ask, p.text("CacheClusterId", required=True) or "")
    nodes = p.texts("CacheNodeIdsToReboot")
    if nodes != ["0001"]:
        raise Refused("InvalidParameterValue", "The cache has only node 0001.", 400)
    require_status(row, "available")
    await runs.reboot(ask, row)
    return {"CacheCluster": view(ask, row)}
