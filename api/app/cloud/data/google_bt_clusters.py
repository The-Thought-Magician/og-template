"""Bigtable clusters and app profiles: create, read, update and delete.

A cluster is ready when it is made, because nothing is scheduled on a real machine.
Long-running calls answer a finished Operation with the result in it, as the admin calls do.
"""

import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_bt_cells as cells_db
from app.cloud.data import google_names as n
from app.cloud.data.google_bt_numbers import whole
from app.cloud.data.google_names import Scope
from app.cloud.data.tables_google import BigtableAppProfile, BigtableCluster, BigtableInstance

PREFIX = "type.googleapis.com/google.bigtable.admin.v2."
NODE_FACTORS = ("NODE_SCALING_FACTOR_1X", "NODE_SCALING_FACTOR_2X")
STORAGE = ("SSD", "HDD")


def _wanted(key: str, paths: list[str]) -> bool:
    """Whether a field named in camel case is in the update mask, which uses snake case too."""
    return key in paths or key.replace("_", "") in [p.replace("_", "") for p in paths]


def unbuilt(what: str) -> Refused:
    return Refused("UNIMPLEMENTED", f"{what} is not built on this server.", 501)


def operation(parent: str, kind: str, type_name: str, body: dict[str, Any]) -> dict[str, Any]:
    """A finished long-running call: done at once, with its result in it."""
    return {
        "name": f"{parent}/operations/{kind}-{secrets.token_hex(8)}",
        "done": True,
        "response": {"@type": PREFIX + type_name, **body},
    }


def cluster_json(instance: BigtableInstance, row: BigtableCluster) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": (
            f"projects/{instance.project}/instances/{instance.instance_id}"
            f"/clusters/{row.cluster_id}"
        ),
        "location": row.location,
        "state": "READY",
        "serveNodes": row.serve_nodes,
        "nodeScalingFactor": row.node_scaling_factor,
        "defaultStorageType": row.default_storage_type,
    }
    if row.encryption:
        out["encryptionConfig"] = row.encryption
    return out


def profile_json(instance: BigtableInstance, row: BigtableAppProfile) -> dict[str, Any]:
    return {
        "name": (
            f"projects/{instance.project}/instances/{instance.instance_id}"
            f"/appProfiles/{row.profile_id}"
        ),
        "etag": row.etag,
        "description": row.description,
        **row.settings,
    }


async def instance_of(session: AsyncSession, name: str, caller: Scope) -> BigtableInstance:
    project, instance_id = n.instance_parts(name)
    n.allowed(caller.bigtable_prefix, instance_id)
    return await cells_db.instance_row(session, project, instance_id)


def _cluster_fields(spec: dict[str, Any]) -> dict[str, Any]:
    if spec.get("clusterConfig"):
        raise unbuilt("Autoscaling clusters")
    nodes = whole(spec.get("serveNodes") or 0, "serveNodes")
    if nodes < 1:
        raise n.bad("A cluster needs serveNodes of at least 1.")
    factor = spec.get("nodeScalingFactor") or "NODE_SCALING_FACTOR_1X"
    storage = spec.get("defaultStorageType") or "SSD"
    if factor not in NODE_FACTORS or storage not in STORAGE:
        raise n.bad("A node scaling factor is 1X or 2X, and storage is SSD or HDD.")
    if not spec.get("location"):
        raise n.bad("A cluster needs a location.")
    return {
        "location": spec["location"],
        "serve_nodes": nodes,
        "node_scaling_factor": factor,
        "default_storage_type": storage,
        "encryption": spec.get("encryptionConfig"),
    }


async def add_cluster(
    session: AsyncSession, instance: BigtableInstance, cluster_id: str, spec: dict[str, Any]
) -> BigtableCluster:
    n.check_instance_id(cluster_id)
    row = BigtableCluster(instance_id=instance.id, cluster_id=cluster_id, **_cluster_fields(spec))
    await cells_db.add_new(session, row, "A cluster with that ID already exists.")
    return row


async def _cluster(session: AsyncSession, instance: BigtableInstance, name: str) -> BigtableCluster:
    cluster_id = name.rsplit("/", 1)[-1]
    row = await session.scalar(
        select(BigtableCluster).where(
            BigtableCluster.instance_id == instance.id, BigtableCluster.cluster_id == cluster_id
        )
    )
    if row is None:
        raise n.missing(f"Cluster {name} is not found.")
    return row


async def create_cluster(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    instance = await instance_of(call.session, request.get("parent", ""), caller)
    row = await add_cluster(
        call.session, instance, request.get("clusterId", ""), request.get("cluster") or {}
    )
    return operation(
        request["parent"], f"cluster-{row.cluster_id}", "Cluster", cluster_json(instance, row)
    )


async def get_cluster(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    instance = await instance_of(call.session, name.rsplit("/clusters/", 1)[0], caller)
    return cluster_json(instance, await _cluster(call.session, instance, name))


async def list_clusters(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    instance = await instance_of(call.session, request.get("parent", ""), caller)
    rows = await n.listed(
        call.session,
        select(BigtableCluster)
        .where(BigtableCluster.instance_id == instance.id)
        .order_by(BigtableCluster.cluster_id),
        "clusters",
    )
    return {"clusters": [cluster_json(instance, r) for r in rows], "failedLocations": []}


async def update_cluster(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    instance = await instance_of(call.session, name.rsplit("/clusters/", 1)[0], caller)
    row = await _cluster(call.session, instance, name)
    spec = {
        "location": row.location,
        "serveNodes": row.serve_nodes,
        "nodeScalingFactor": row.node_scaling_factor,
        "defaultStorageType": row.default_storage_type,
        **(request.get("cluster") or {}),
    }
    fields = _cluster_fields(spec)
    if (
        fields["location"] != row.location
        or fields["node_scaling_factor"] != row.node_scaling_factor
        or fields["default_storage_type"] != row.default_storage_type
    ):
        raise n.bad("A cluster's location, node scaling factor and storage type cannot change.")
    row.serve_nodes = fields["serve_nodes"]
    await call.session.flush()
    return operation(
        f"projects/{instance.project}",
        f"cluster-{row.cluster_id}",
        "Cluster",
        cluster_json(instance, row),
    )


async def partial_update_cluster(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    body = request.get("cluster") or {}
    name = body.get("name", "")
    instance = await instance_of(call.session, name.rsplit("/clusters/", 1)[0], caller)
    row = await _cluster(call.session, instance, name)
    paths = n.mask_paths(request.get("updateMask"))
    if paths and paths != ["serve_nodes"] and paths != ["serveNodes"]:
        raise unbuilt("Changing that cluster field")
    nodes = whole(body.get("serveNodes") or 0, "serveNodes")
    if nodes < 1:
        raise n.bad("serveNodes is at least 1.")
    row.serve_nodes = nodes
    await call.session.flush()
    return operation(
        f"projects/{instance.project}",
        f"cluster-{row.cluster_id}",
        "Cluster",
        cluster_json(instance, row),
    )


async def delete_cluster(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    instance = await instance_of(call.session, name.rsplit("/clusters/", 1)[0], caller)
    row = await _cluster(call.session, instance, name)
    await call.session.delete(row)
    await call.session.flush()
    return {}


async def create_app_profile(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    instance = await instance_of(call.session, request.get("parent", ""), caller)
    profile_id = n.check_table_id(request.get("appProfileId", ""))
    body = dict(request.get("appProfile") or {})
    row = BigtableAppProfile(
        instance_id=instance.id,
        profile_id=profile_id,
        etag=secrets.token_urlsafe(12),
        description=body.pop("description", "") or "",
        settings={k: v for k, v in body.items() if k not in ("name", "etag")},
    )
    await cells_db.add_new(call.session, row, "An app profile with that ID already exists.")
    return profile_json(instance, row)


async def _profile(
    session: AsyncSession, instance: BigtableInstance, name: str
) -> BigtableAppProfile:
    profile_id = name.rsplit("/appProfiles/", 1)[-1]
    row = await session.scalar(
        select(BigtableAppProfile).where(
            BigtableAppProfile.instance_id == instance.id,
            BigtableAppProfile.profile_id == profile_id,
        )
    )
    if row is None:
        raise n.missing(f"App profile {name} is not found.")
    return row


async def get_app_profile(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    instance = await instance_of(call.session, name.rsplit("/appProfiles/", 1)[0], caller)
    return profile_json(instance, await _profile(call.session, instance, name))


async def list_app_profiles(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    instance = await instance_of(call.session, request.get("parent", ""), caller)
    rows = await n.listed(
        call.session,
        select(BigtableAppProfile)
        .where(BigtableAppProfile.instance_id == instance.id)
        .order_by(BigtableAppProfile.profile_id),
        "app profiles",
    )
    return {"appProfiles": [profile_json(instance, r) for r in rows], "failedLocations": []}


async def update_app_profile(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    body = dict(request.get("appProfile") or {})
    name = body.get("name", "")
    instance = await instance_of(call.session, name.rsplit("/appProfiles/", 1)[0], caller)
    row = await _profile(call.session, instance, name)
    paths = n.mask_paths(request.get("updateMask"))
    if "description" in body and (not paths or "description" in paths):
        row.description = body.pop("description") or ""
    rest = {k: v for k, v in body.items() if k not in ("name", "etag")}
    if paths:
        rest = {k: v for k, v in rest.items() if _wanted(k, paths)}
    row.settings = {**row.settings, **rest}
    row.etag = secrets.token_urlsafe(12)
    await call.session.flush()
    return operation(
        f"projects/{instance.project}",
        f"profile-{row.profile_id}",
        "AppProfile",
        profile_json(instance, row),
    )


async def delete_app_profile(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    name = request.get("name", "")
    instance = await instance_of(call.session, name.rsplit("/appProfiles/", 1)[0], caller)
    await call.session.delete(await _profile(call.session, instance, name))
    await call.session.flush()
    return {}
