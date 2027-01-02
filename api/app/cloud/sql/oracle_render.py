"""The JSON of Oracle's SQL objects, in the shape the official clients read.

Fields that the real cloud has and we cannot give (a wallet, a subnet we do not route, an Oracle
version) are left out or null, and the docs list them. A field that is ours and not the cloud's is
named in the docs too, so the official client ignores it.
"""

import json
from typing import Any

from starlette.responses import Response

from app.cloud.call import Call
from app.cloud.sql import oracle_shape as shape
from app.cloud.sql.tables_oracle import (
    OracleSqlInstance,
    SqlCacheUser,
    SqlConfigSet,
    SqlWorkRequest,
)

ENTITY = {
    "autonomous": "autonomousDatabase",
    "cluster": "redisCluster",
    "user": "ociCacheUser",
    "config": "ociCacheConfigSet",
}


def reply(
    call: Call,
    body: object,
    status: int = 200,
    *,
    work: str | None = None,
    next_page: str | None = None,
) -> Response:
    headers = {"opc-request-id": call.request.request_id}
    if work is not None:
        headers["opc-work-request-id"] = work
    if next_page is not None:
        headers["opc-next-page"] = next_page
    if body is None:
        return Response(status_code=status, headers=headers)
    return Response(json.dumps(body), status, headers=headers, media_type="application/json")


def database(row: OracleSqlInstance) -> dict[str, Any]:
    s = row.settings
    port = row.host_port
    url = f"postgresql://admin@127.0.0.1:{port}/{s['db_name']}" if port else None
    return {
        "id": shape.ocid("autonomous", row.id),
        "compartmentId": row.scope,
        "displayName": row.name,
        "dbName": s["db_name"],
        "dbWorkload": s["workload"],
        "dbVersion": s.get("engine", "PostgreSQL"),
        "cpuCoreCount": s["cpus"],
        "ocpuCount": s["cpus"],
        "computeCount": s["cpus"],
        "computeModel": s["compute_model"],
        "dataStorageSizeInGBs": s["storage_gb"],
        "dataStorageSizeInTBs": s["storage_gb"] / 1024,
        "isFreeTier": False,
        "isDedicated": False,
        "licenseModel": s.get("license_model"),
        "lifecycleState": row.state,
        "timeCreated": shape.timestamp(row.created_at),
        "freeformTags": s.get("freeform_tags", {}),
        "definedTags": s.get("defined_tags", {}),
        "connectionStrings": {"high": url, "low": url, "medium": url} if url else None,
    }


def cluster(row: OracleSqlInstance) -> dict[str, Any]:
    s = row.settings
    return {
        "id": shape.ocid("cluster", row.id),
        "compartmentId": row.scope,
        "displayName": row.name,
        "lifecycleState": row.state,
        "softwareVersion": s["software_version"],
        "clusterMode": s["cluster_mode"],
        "clusterRole": "STANDALONE",
        "shardCount": 1,
        "nodeCount": 1,
        "nodeMemoryInGBs": s["memory_gb"],
        "ociCacheConfigSetId": s.get("config_set"),
        "primaryEndpointIpAddress": "127.0.0.1",
        "primaryFqdn": "localhost",
        "discoveryEndpointIpAddress": "127.0.0.1",
        "discoveryFqdn": "localhost",
        "endpointPort": row.host_port,
        "subnetId": s.get("subnet_id"),
        "nsgIds": s.get("nsg_ids", []),
        "securityAttributes": s.get("security_attributes", {}),
        "freeformTags": s.get("freeform_tags", {}),
        "definedTags": s.get("defined_tags", {}),
        "systemTags": {},
        "timeCreated": shape.timestamp(row.created_at),
        "timeUpdated": shape.timestamp(row.updated_at),
    }


def nodes(row: OracleSqlInstance) -> dict[str, Any]:
    """One node, the container itself, on 127.0.0.1."""
    node = {
        "displayName": "node-1",
        "privateEndpointIpAddress": "127.0.0.1",
        "privateEndpointFqdn": "localhost",
    }
    return {"items": [node] if row.container else []}


def user(row: SqlCacheUser) -> dict[str, Any]:
    s = row.settings
    return {
        "id": shape.ocid("user", row.id),
        "name": row.name,
        "description": s.get("description"),
        "compartmentId": row.scope,
        "authenticationMode": {"authenticationType": "PASSWORD"},
        "aclString": s["acl"],
        "status": s["status"],
        "lifecycleState": row.state,
        "timeCreated": shape.timestamp(row.created_at),
        "timeUpdated": shape.timestamp(row.updated_at),
        "freeformTags": s.get("freeform_tags", {}),
        "definedTags": s.get("defined_tags", {}),
        "systemTags": {},
    }


def config_set(row: SqlConfigSet) -> dict[str, Any]:
    s = row.settings
    items = [
        {"configKey": key, "configValue": value} for key, value in sorted(s["parameters"].items())
    ]
    return {
        "id": shape.ocid("config", row.id),
        "displayName": row.name,
        "description": s.get("description"),
        "compartmentId": row.scope,
        "softwareVersion": s["software_version"],
        "defaultConfigSetId": shape.ocid(
            "default", shape.ENGINE_VERSIONS.index(s["software_version"]) + 1
        ),
        "configurationDetails": {"items": items},
        "lifecycleState": row.state,
        "timeCreated": shape.timestamp(row.created_at),
        "timeUpdated": shape.timestamp(row.updated_at),
        "freeformTags": s.get("freeform_tags", {}),
        "definedTags": s.get("defined_tags", {}),
        "systemTags": {},
    }


def default_set(index: int) -> dict[str, Any]:
    """The defaults of one engine version. They are fixed here, so they need no row."""
    version = shape.ENGINE_VERSIONS[index]
    items = []
    for key, default in shape.PARAMETER_DEFAULTS.items():
        kind = shape.PARAMETER_KINDS[key]
        allowed = list(kind) if isinstance(kind[0], str) else [f"{kind[0]}-{kind[1]}"]
        items.append(
            {
                "configKey": key,
                "defaultConfigValue": default,
                "allowedValues": allowed,
                "dataType": "STRING" if isinstance(kind[0], str) else "INTEGER",
                "isModifiable": True,
                "description": f"The Valkey parameter {key}.",
            }
        )
    return {
        "id": shape.ocid("default", index + 1),
        "displayName": f"Default for {version}",
        "softwareVersion": version,
        "lifecycleState": "ACTIVE",
        "defaultConfigurationDetails": {"items": items},
    }


def engine_options() -> dict[str, Any]:
    return {"items": [{"engineVersions": list(shape.ENGINE_VERSIONS)}]}


def work(row: SqlWorkRequest) -> dict[str, Any]:
    kind = next((k for k in ENTITY if row.resource.startswith(shape.KINDS[k])), "cluster")
    action = "CREATED" if row.operation.startswith("CREATE") else "UPDATED"
    if row.operation.startswith("DELETE") or row.operation.startswith("TERMINATE"):
        action = "DELETED"
    stamp = shape.timestamp(row.created_at)
    return {
        "id": shape.ocid("work", row.id),
        "operationType": row.operation,
        "status": row.status,
        "compartmentId": row.scope,
        "resources": [
            {"entityType": ENTITY[kind], "identifier": row.resource, "actionType": action}
        ],
        "percentComplete": 100.0,
        "timeAccepted": stamp,
        "timeStarted": stamp,
        "timeFinished": stamp,
    }
