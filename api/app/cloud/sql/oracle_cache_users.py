"""OCI Cache users, config sets, defaults and engine options of Oracle's SQL part.

A cache user holds the ACL rules of one client and the SHA-256 hashes of its passwords. The server
never gets a plain password, so a client hashes it first, as the cloud's own client does. A config
set holds the parameters a cluster runs with. Each change to a user or a config set that a running
cluster uses is sent to that cluster at once.
"""

import re
from typing import Any

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.sql import oracle_engine as engine
from app.cloud.sql import oracle_render as render
from app.cloud.sql import oracle_rows as rows
from app.cloud.sql import oracle_shape as shape
from app.cloud.sql import oracle_work as work
from app.cloud.sql.tables_oracle import OracleSqlInstance, SqlCacheUser, SqlConfigSet

USER_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
USER_STATES = ("ACTIVE", "DELETED")
CONFIG_STATES = ("ACTIVE", "DELETED")
STATUSES = ("ON", "OFF")


def _name_ok(caller: Caller, name: str) -> None:
    if not rows.may_use(caller, name):
        raise Refused("NotAuthorized", "This key may not use that name.", 403)


def _hashes(body: dict[str, Any]) -> list[str]:
    mode = body.get("authenticationMode")
    if not isinstance(mode, dict):
        raise shape.invalid("authenticationMode is required.")
    kind = shape.pick(
        shape.text(mode, "authenticationType", required=True),
        ("PASSWORD", "IAM"),
        "authenticationType",
    )
    if kind == "IAM":
        raise shape.unbuilt("IAM sign-in is not built on this server, so use PASSWORD.")
    return shape.hashes(mode, "hashedPasswords")


async def _clusters_using(call: Call, user_id: int) -> list[OracleSqlInstance]:
    """The live clusters that have this user attached."""
    live = select(OracleSqlInstance).where(
        OracleSqlInstance.kind == "cluster", OracleSqlInstance.deleted_at.is_(None)
    )
    found = (await call.session.scalars(live)).all()
    return [cluster for cluster in found if user_id in cluster.settings.get("attached", [])]


async def _resend(call: Call, row: SqlCacheUser) -> None:
    """Sends a changed user to each running cluster that has it attached."""
    for cluster in await _clusters_using(call, row.id):
        if cluster.state == "ACTIVE":
            status = "on" if row.settings["status"] == "ON" else "off"
            await engine.set_acl_user(
                call.settings,
                cluster,
                row.name,
                status,
                row.settings["hashes"],
                row.settings["acl"],
            )


async def create_user(call: Call, caller: Caller) -> Response:
    body = shape.body_of(call.request.body)
    scope = shape.text(body, "compartmentId", required=True) or ""
    name = shape.text(body, "name", required=True) or ""
    if not USER_NAME.fullmatch(name) or name == "default":
        raise shape.invalid(
            "name starts with a letter and holds letters, digits, '.', '-' or '_', "
            "and is not default."
        )
    _name_ok(caller, name)
    hashes = _hashes(body)
    acl = shape.acl_ok(shape.text(body, "aclString", required=True, limit=shape.MAX_TEXT) or "")
    status = shape.pick(shape.text(body, "status") or "ON", STATUSES, "status") or "ON"
    await rows.free_name(call.session, SqlCacheUser, scope, name)
    row = SqlCacheUser(
        scope=scope,
        name=name,
        state="ACTIVE",
        settings={
            "description": shape.text(body, "description", limit=shape.MAX_TEXT),
            "hashes": hashes,
            "acl": acl,
            "status": status,
            "freeform_tags": shape.tags(body, "freeformTags"),
            "defined_tags": shape.tags(body, "definedTags"),
        },
        created_at=call.now,
        updated_at=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    work_id = await work.record(call, scope, "CREATE_OCI_CACHE_USER", shape.ocid("user", row.id))
    return render.reply(call, render.user(row), work=work_id)


async def get_user(call: Call, caller: Caller, value: str) -> Response:
    return render.reply(call, render.user(await rows.user(call.session, caller, value)))


async def list_users(call: Call, caller: Caller) -> Response:
    query = shape.query_of(call.request.query)
    clauses: list[Any] = [rows.visible(SqlCacheUser, caller)]
    if (scope := shape.text(query, "compartmentId")) is not None:
        clauses.append(SqlCacheUser.scope == scope)
    if (name := shape.text(query, "name")) is not None:
        clauses.append(SqlCacheUser.name == name)
    if (
        state := shape.pick(query.get("lifecycleState"), USER_STATES, "lifecycleState")
    ) is not None:
        clauses.append(SqlCacheUser.state == state)
    found, token = await rows.page(call, SqlCacheUser, clauses, query)
    return render.reply(call, {"items": [render.user(row) for row in found]}, next_page=token)


async def update_user(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    row = await rows.user(call.session, caller, value, lock=True)
    if row.state == "DELETED":
        raise Refused("IncorrectState", "The user is deleted, so it cannot change.", 409)
    s = dict(row.settings)
    if "description" in body:
        s["description"] = shape.text(body, "description", limit=shape.MAX_TEXT)
    if "aclString" in body:
        s["acl"] = shape.acl_ok(
            shape.text(body, "aclString", required=True, limit=shape.MAX_TEXT) or ""
        )
    if "status" in body:
        s["status"] = shape.pick(shape.text(body, "status", required=True), STATUSES, "status")
    if isinstance(body.get("authenticationMode"), dict):
        s["hashes"] = _hashes(body)
    if "freeformTags" in body:
        s["freeform_tags"] = shape.tags(body, "freeformTags")
    if "definedTags" in body:
        s["defined_tags"] = shape.tags(body, "definedTags")
    row.settings = s
    rows.touch(call, row)
    await _resend(call, row)
    work_id = await work.record(
        call, row.scope, "UPDATE_OCI_CACHE_USER", shape.ocid("user", row.id)
    )
    return render.reply(call, render.user(row), work=work_id)


async def delete_user(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.user(call.session, caller, value, lock=True)
    if row.state == "DELETED":
        raise Refused("IncorrectState", "The user is already deleted.", 409)
    if await _clusters_using(call, row.id):
        raise Refused("IncorrectState", "Detach the user from its clusters first.", 409)
    row.state = "DELETED"
    row.deleted_at = call.now
    row.settings = row.settings | {"hashes": [], "acl": ""}
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "DELETE_OCI_CACHE_USER", shape.ocid("user", row.id)
    )
    return render.reply(call, None, 202, work=work_id)


async def change_user_compartment(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    scope = shape.text(body, "compartmentId", required=True) or ""
    row = await rows.user(call.session, caller, value, lock=True)
    row.scope = scope
    rows.touch(call, row)
    work_id = await work.record(call, scope, "MOVE_OCI_CACHE_USER", shape.ocid("user", row.id))
    return render.reply(call, None, 202, work=work_id)


async def list_user_clusters(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.user(call.session, caller, value)
    found = [c for c in await _clusters_using(call, row.id) if rows.may_use(caller, c.name)]
    return render.reply(
        call, {"items": [{"ociCacheClusterId": shape.ocid("cluster", c.id)} for c in found]}
    )


def _config_parameters(body: dict[str, Any]) -> dict[str, str]:
    return dict(shape.PARAMETER_DEFAULTS) | shape.config_items(body)


async def create_config_set(call: Call, caller: Caller) -> Response:
    body = shape.body_of(call.request.body)
    scope = shape.text(body, "compartmentId", required=True) or ""
    name = shape.text(body, "displayName", required=True) or ""
    _name_ok(caller, name)
    version = shape.engine_version(body, required=True) or ""
    parameters = _config_parameters(body)
    await rows.free_name(call.session, SqlConfigSet, scope, name)
    row = SqlConfigSet(
        scope=scope,
        name=name,
        state="ACTIVE",
        settings={
            "software_version": version,
            "description": shape.text(body, "description", limit=shape.MAX_TEXT),
            "parameters": parameters,
            "freeform_tags": shape.tags(body, "freeformTags"),
            "defined_tags": shape.tags(body, "definedTags"),
        },
        created_at=call.now,
        updated_at=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    work_id = await work.record(
        call, scope, "CREATE_OCI_CACHE_CONFIG_SET", shape.ocid("config", row.id)
    )
    return render.reply(call, render.config_set(row), work=work_id)


async def get_config_set(call: Call, caller: Caller, value: str) -> Response:
    return render.reply(call, render.config_set(await rows.config(call.session, caller, value)))


async def list_config_sets(call: Call, caller: Caller) -> Response:
    query = shape.query_of(call.request.query)
    clauses: list[Any] = [rows.visible(SqlConfigSet, caller)]
    if (scope := shape.text(query, "compartmentId")) is not None:
        clauses.append(SqlConfigSet.scope == scope)
    if (name := shape.text(query, "displayName")) is not None:
        clauses.append(SqlConfigSet.name == name)
    if (
        state := shape.pick(query.get("lifecycleState"), CONFIG_STATES, "lifecycleState")
    ) is not None:
        clauses.append(SqlConfigSet.state == state)
    found, token = await rows.page(call, SqlConfigSet, clauses, query)
    return render.reply(call, {"items": [render.config_set(row) for row in found]}, next_page=token)


async def update_config_set(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    row = await rows.config(call.session, caller, value, lock=True)
    if row.state == "DELETED":
        raise Refused("IncorrectState", "The config set is deleted, so it cannot change.", 409)
    if (name := shape.text(body, "displayName")) is not None and name != row.name:
        _name_ok(caller, name)
        await rows.free_name(call.session, SqlConfigSet, row.scope, name)
        row.name = name
    s = dict(row.settings)
    if "description" in body:
        s["description"] = shape.text(body, "description", limit=shape.MAX_TEXT)
    if "freeformTags" in body:
        s["freeform_tags"] = shape.tags(body, "freeformTags")
    if "definedTags" in body:
        s["defined_tags"] = shape.tags(body, "definedTags")
    row.settings = s
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "UPDATE_OCI_CACHE_CONFIG_SET", shape.ocid("config", row.id)
    )
    return render.reply(call, render.config_set(row), work=work_id)


async def _clusters_with(call: Call, config_ocid: str) -> list[OracleSqlInstance]:
    live = select(OracleSqlInstance).where(
        OracleSqlInstance.kind == "cluster", OracleSqlInstance.deleted_at.is_(None)
    )
    found = (await call.session.scalars(live)).all()
    return [cluster for cluster in found if cluster.settings.get("config_set") == config_ocid]


async def delete_config_set(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.config(call.session, caller, value, lock=True)
    if row.state == "DELETED":
        raise Refused("IncorrectState", "The config set is already deleted.", 409)
    if await _clusters_with(call, shape.ocid("config", row.id)):
        raise Refused("IncorrectState", "Move its clusters to another config set first.", 409)
    row.state = "DELETED"
    row.deleted_at = call.now
    rows.touch(call, row)
    work_id = await work.record(
        call, row.scope, "DELETE_OCI_CACHE_CONFIG_SET", shape.ocid("config", row.id)
    )
    return render.reply(call, None, 202, work=work_id)


async def change_config_set_compartment(call: Call, caller: Caller, value: str) -> Response:
    body = shape.body_of(call.request.body)
    scope = shape.text(body, "compartmentId", required=True) or ""
    row = await rows.config(call.session, caller, value, lock=True)
    row.scope = scope
    rows.touch(call, row)
    work_id = await work.record(
        call, scope, "MOVE_OCI_CACHE_CONFIG_SET", shape.ocid("config", row.id)
    )
    return render.reply(call, None, 202, work=work_id)


async def list_config_set_clusters(call: Call, caller: Caller, value: str) -> Response:
    row = await rows.config(call.session, caller, value)
    found = [
        c
        for c in await _clusters_with(call, shape.ocid("config", row.id))
        if rows.may_use(caller, c.name)
    ]
    return render.reply(call, {"items": [{"id": shape.ocid("cluster", c.id)} for c in found]})


def _default_index(value: str) -> int:
    index = shape.row_number("default", value) - 1
    if not 0 <= index < len(shape.ENGINE_VERSIONS):
        raise shape.MISSING
    return index


async def get_default_config_set(call: Call, caller: Caller, value: str) -> Response:
    return render.reply(call, render.default_set(_default_index(value)))


async def list_default_config_sets(call: Call, caller: Caller) -> Response:
    items = [render.default_set(index) for index in range(len(shape.ENGINE_VERSIONS))]
    return render.reply(call, {"items": items})


async def list_engine_options(call: Call, caller: Caller) -> Response:
    return render.reply(call, render.engine_options())
