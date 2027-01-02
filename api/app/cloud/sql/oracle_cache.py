"""OCI Cache cluster calls of Oracle's SQL part. A cluster is one Valkey container (see
oracle_engine).

A cluster starts with its own admin user, whose password is made at create and kept sealed in its
settings. The default user is switched off at start, so a client gets in only through an OCI cache
user that is attached to the cluster. Everything the server does inside the container goes through
the admin user. The ACL and the parameters live in memory, so each start of the container sets them
again.
"""

import secrets
from contextlib import suppress
from typing import Any

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.sql import oracle_cache_backups as cache_backups
from app.cloud.sql import oracle_engine as engine
from app.cloud.sql import oracle_render as render
from app.cloud.sql import oracle_rows as rows
from app.cloud.sql import oracle_shape as shape
from app.cloud.sql import oracle_work as work
from app.cloud.sql.settings_oracle import sql_settings
from app.cloud.sql.tables_oracle import OracleSqlInstance, SqlCacheUser, SqlConfigSet

KIND = "cluster"
MAX_MEMORY_GB = 64
STATES = ("CREATING", "ACTIVE", "UPDATING", "DELETING", "DELETED", "FAILED")
MODES = ("SHARDED", "NONSHARDED")
BUSY = "The cluster is not in a state that allows this change."
UPDATE_REFUSED = {
    "backupId": "Restoring from a backup is not built on this server.",
    "importFromObjectStorageDetails": "Import from object storage is not built on this server.",
    "primaryClusterId": "Replicas are not built on this server.",
    "clusterMode": "Changing the cluster mode of a running cluster is not built on this server.",
}
CREATE_REFUSED = {
    "importFromObjectStorageDetails": "Import from object storage is not built on this server.",
    "primaryClusterId": "Replicas are not built on this server.",
}


def _busy() -> Refused:
    return Refused("IncorrectState", BUSY, 409)


def _one_node(body: dict[str, Any]) -> None:
    """One node in one shard: the only shape a container runs here."""
    for key in ("nodeCount", "shardCount"):
        value = body.get(key)
        if value is not None and value != 1:
            raise shape.unbuilt(
                "This server runs one node in one shard, so nodeCount and shardCount are 1."
            )


def _memory(body: dict[str, Any], *, required: bool) -> int | None:
    return shape.integer(body, "nodeMemoryInGBs", 1, MAX_MEMORY_GB, required=required)


async def _config_for(
    call: Call, caller: Caller, config_id: str | None, version: str
) -> SqlConfigSet | None:
    if config_id is None:
        return None
    config = await rows.config(call.session, caller, config_id)
    if config.deleted_at is not None:
        raise shape.MISSING
    if config.settings["software_version"] != version:
        raise shape.invalid("The config set is for another engine version.")
    return config


async def _parameters(call: Call, config_id: str | None) -> dict[str, str]:
    """The parameters a cluster runs with: its config set's, or the defaults if it has none. A
    config set is only ever soft-deleted, so its row is there."""
    if config_id is None:
        return dict(shape.PARAMETER_DEFAULTS)
    config = await call.session.scalars(
        select(SqlConfigSet).where(SqlConfigSet.id == shape.row_number("config", config_id))
    )
    return dict(config.one().settings["parameters"])


async def _restore(call: Call, row: OracleSqlInstance) -> None:
    """Sets the ACL and the parameters again after the container starts afresh."""
    s = row.settings
    admin = engine.admin_of(call.settings, row)
    await engine.bootstrap(row, admin, await _parameters(call, s.get("config_set")))
    # A user is detached before it is deleted, so each attached user is live.
    found = await call.session.scalars(
        select(SqlCacheUser).where(SqlCacheUser.id.in_(s.get("attached", [])))
    )
    for cu in found:
        await _attach_one(call, row, cu)


async def _attach_one(call: Call, row: OracleSqlInstance, cu: SqlCacheUser) -> None:
    status = "on" if cu.settings["status"] == "ON" else "off"
    await engine.set_acl_user(
        call.settings, row, cu.name, status, cu.settings["hashes"], cu.settings["acl"]
    )


def _user_ocids(body: dict[str, Any]) -> list[str]:
    value = body.get("ociCacheUsers")
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= 20
        or not all(isinstance(v, str) for v in value)
    ):
        raise shape.invalid("ociCacheUsers must hold one to twenty user OCIDs.")
    return value


async def create_cluster(call: Call, caller: Caller) -> Response:
    settings = sql_settings()
    engine.require_containers()
    body = shape.body_of(call.request.body)
    shape.refuse_listed(body, CREATE_REFUSED)
    scope = shape.text(body, "compartmentId", required=True) or ""
    name = shape.text(body, "displayName", required=True) or ""
    if not rows.may_use(caller, name):
        raise Refused("NotAuthorized", "This key may not use that name.", 403)
    version = shape.engine_version(body, required=True) or ""
    mode = shape.pick(shape.text(body, "clusterMode"), MODES, "clusterMode") or "NONSHARDED"
    _one_node(body)
    memory_gb = _memory(body, required=True) or 1
    config = await _config_for(call, caller, shape.text(body, "ociCacheConfigSetId"), version)
    parameters = dict(config.settings["parameters"]) if config else dict(shape.PARAMETER_DEFAULTS)
    admin = secrets.token_urlsafe(30)
    await engine.room_for_one(call.session, settings)
    row = OracleSqlInstance(
        kind=KIND,
        scope=scope,
        name=name,
        state="CREATING",
        settings={
            "software_version": version,
            "cluster_mode": mode,
            "memory_gb": memory_gb,
            "config_set": shape.ocid("config", config.id) if config else None,
            "attached": [],
            "admin_sealed": engine.seal_text(call.settings, admin),
            "subnet_id": shape.text(body, "subnetId"),
            "nsg_ids": body.get("nsgIds") or [],
            "security_attributes": shape.tags(body, "securityAttributes"),
            "freeform_tags": shape.tags(body, "freeformTags"),
            "defined_tags": shape.tags(body, "definedTags"),
        },
        created_at=call.now,
        updated_at=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    row.host_port = await engine.reserve_port(call.session)
    row.volume = engine.volume_of(row)
    source = None
    if (backup_id := shape.text(body, "backupId")) is not None:
        source = await cache_backups.source_for_restore(call, caller, backup_id, version)
    copy_from = (source.volume or "", source.file or "") if source is not None else None
    await engine.provision(
        row, engine.valkey_spec(settings, row, version), engine.CACHE_DISK_MB, copy_from
    )
    try:
        await engine.bootstrap(row, admin, parameters)
    except Refused:
        with suppress(Refused):
            await engine.remove(row)
        raise
    row.state = "ACTIVE"
    row.updated_at = call.now
    work_id = await work.record(call, scope, "CREATE_REDIS_CLUSTER", shape.ocid(KIND, row.id))
    return render.reply(call, render.cluster(row), 202, work=work_id)


async def list_clusters(call: Call, caller: Caller) -> Response:
    query = shape.query_of(call.request.query)
    clauses: list[Any] = [OracleSqlInstance.kind == KIND, rows.visible(OracleSqlInstance, caller)]
    if (scope := shape.text(query, "compartmentId")) is not None:
        clauses.append(OracleSqlInstance.scope == scope)
    if (name := shape.text(query, "displayName")) is not None:
        clauses.append(OracleSqlInstance.name == name)
    if (state := shape.pick(query.get("lifecycleState"), STATES, "lifecycleState")) is not None:
        clauses.append(OracleSqlInstance.state == state)
    found, token = await rows.page(call, OracleSqlInstance, clauses, query)
    return render.reply(call, {"items": [render.cluster(row) for row in found]}, next_page=token)


async def get_cluster(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.instance(call.session, caller, KIND, value)
    return render.reply(call, render.cluster(row))


async def update_cluster(call: Call, caller: Caller, value: str) -> Response:
    settings = sql_settings()
    body = shape.body_of(call.request.body)
    shape.refuse_listed(body, UPDATE_REFUSED)
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    s = dict(row.settings)
    version = shape.engine_version(body, required=False)
    if version is not None and version != s["software_version"]:
        raise shape.unbuilt("Changing the engine version of a cluster is not built on this server.")
    _one_node(body)
    if (name := shape.text(body, "displayName")) is not None:
        if not rows.may_use(caller, name):
            raise Refused("NotAuthorized", "This key may not use that name.", 403)
        row.name = name
    memory = _memory(body, required=False)
    # A FAILED cache is tried again by the same change: it is made again even at the same size.
    if memory is not None and (memory != s["memory_gb"] or row.state == "FAILED"):
        if row.state not in ("ACTIVE", "FAILED"):
            raise _busy()
        s["memory_gb"] = memory
        row.settings = s
        row.state = "ACTIVE"
        await engine.recreate(
            row, engine.valkey_spec(settings, row, s["software_version"]), "FAILED"
        )
        # A cache that did not start has no container to restore into; it stays FAILED with its
        # volume.
        if row.state == "ACTIVE":
            await _restore(call, row)
    if (config_id := shape.text(body, "ociCacheConfigSetId")) is not None:
        if row.state != "ACTIVE":
            raise _busy()
        config = await _config_for(call, caller, config_id, s["software_version"])
        s["config_set"] = shape.ocid("config", config.id) if config else None
        row.settings = s
        await engine.apply_parameters(call.settings, row, await _parameters(call, s["config_set"]))
    if "freeformTags" in body:
        s["freeform_tags"] = shape.tags(body, "freeformTags")
    if "definedTags" in body:
        s["defined_tags"] = shape.tags(body, "definedTags")
    if "securityAttributes" in body:
        s["security_attributes"] = shape.tags(body, "securityAttributes")
    if "nsgIds" in body:
        s["nsg_ids"] = body["nsgIds"] or []
    row.settings = s
    rows.touch(call, row)
    work_id = await work.record(call, row.scope, "UPDATE_REDIS_CLUSTER", shape.ocid(KIND, row.id))
    return render.reply(call, render.cluster(row), work=work_id)


async def delete_cluster(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    if row.state in ("DELETING", "DELETED"):
        raise _busy()
    await engine.remove(row)
    await cache_backups.drop_for(call.session, row.id, call.now)
    row.state = "DELETED"
    row.deleted_at = call.now
    row.container = None
    row.volume = None
    row.host_port = None
    row.settings = row.settings | {"attached": []}
    rows.touch(call, row)
    work_id = await work.record(call, row.scope, "DELETE_REDIS_CLUSTER", shape.ocid(KIND, row.id))
    return render.reply(call, None, 202, work=work_id)


async def change_cluster_compartment(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    scope = shape.text(body, "compartmentId", required=True) or ""
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    row.scope = scope
    rows.touch(call, row)
    work_id = await work.record(call, scope, "MOVE_REDIS_CLUSTER", shape.ocid(KIND, row.id))
    return render.reply(call, None, 202, work=work_id)


async def list_nodes(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.instance(call.session, caller, KIND, value)
    return render.reply(call, render.nodes(row))


async def attach_users(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    ids = _user_ocids(body)
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    if row.state != "ACTIVE":
        raise _busy()
    s = dict(row.settings)
    attached = list(s["attached"])
    for user_ocid in ids:
        cu = await rows.user(call.session, caller, user_ocid)
        if cu.deleted_at is not None:
            raise shape.MISSING
        if cu.id in attached:
            continue
        await _attach_one(call, row, cu)
        attached.append(cu.id)
    s["attached"] = attached
    row.settings = s
    rows.touch(call, row)
    work_id = await work.record(call, row.scope, "ATTACH_OCI_CACHE_USERS", shape.ocid(KIND, row.id))
    return render.reply(call, None, 202, work=work_id)


async def detach_users(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    ids = _user_ocids(body)
    row = await rows.instance(call.session, caller, KIND, value, lock=True)
    if row.state != "ACTIVE":
        raise _busy()
    s = dict(row.settings)
    attached = list(s["attached"])
    for user_ocid in ids:
        cu = await rows.user(call.session, caller, user_ocid)
        if cu.id in attached:
            await engine.drop_acl_user(call.settings, row, cu.name)
            attached.remove(cu.id)
    s["attached"] = attached
    row.settings = s
    rows.touch(call, row)
    work_id = await work.record(call, row.scope, "DETACH_OCI_CACHE_USERS", shape.ocid(KIND, row.id))
    return render.reply(call, None, 202, work=work_id)


async def list_attached_users(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.instance(call.session, caller, KIND, value)
    ids = list(row.settings["attached"])
    if not ids:
        return render.reply(call, {"items": []})
    found = (await call.session.scalars(select(SqlCacheUser).where(SqlCacheUser.id.in_(ids)))).all()
    items = [
        {"ociCacheUserId": shape.ocid("user", cu.id)}
        for cu in found
        if rows.may_use(caller, cu.name)
    ]
    return render.reply(call, {"items": items})
