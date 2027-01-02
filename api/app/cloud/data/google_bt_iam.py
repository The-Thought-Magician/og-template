"""Bigtable's access policies (IAM) of an instance or a table, and its hot tablets.

A policy is stored as the client sent it, with a new etag on each change, so that a change made
from an old copy is refused with ABORTED. Permissions are answered as asked: this server keeps no
role rules, so a key that may use a name holds what it asks on that name. The hot tablets are a
load report of Google's nodes; this server keeps no load history, so it lists none.
"""

import secrets
from typing import Any

from sqlalchemy import select

from app.cloud.call import Call, Refused
from app.cloud.data import google_bt_cells as cells_db
from app.cloud.data import google_names as n
from app.cloud.data.google_names import Scope
from app.cloud.data.tables_google import BigtableCluster, BigtablePolicy

MAX_BINDINGS = 200


async def _resource(call: Call, caller: Scope, name: str) -> str:
    """The name of an instance or a table, checked against the key's prefix and found."""
    if "/tables/" in name:
        await cells_db.table_row(call.session, caller, name)
        return name
    project, instance_id = n.instance_parts(name)
    n.allowed(caller.bigtable_prefix, instance_id)
    await cells_db.instance_row(call.session, project, instance_id)
    return name


def _bindings_ok(policy: dict[str, Any]) -> None:
    bindings = policy.get("bindings", [])
    if not isinstance(bindings, list) or len(bindings) > MAX_BINDINGS:
        raise n.bad(f"A policy has up to {MAX_BINDINGS} bindings.")
    for binding in bindings:
        if not isinstance(binding, dict) or not str(binding.get("role", "")):
            raise n.bad("A binding names a role.")
        members = binding.get("members", [])
        if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
            raise n.bad("A binding's members are a list of names.")


async def get_iam_policy(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    resource = await _resource(call, caller, request.get("resource", ""))
    row = await call.session.scalar(
        select(BigtablePolicy).where(BigtablePolicy.resource == resource)
    )
    if row is None:
        return {"etag": "", "bindings": []}
    return {**row.policy, "etag": row.etag}


async def set_iam_policy(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    resource = await _resource(call, caller, request.get("resource", ""))
    policy = request.get("policy") or {}
    if not isinstance(policy, dict):
        raise n.bad("A policy is an object.")
    _bindings_ok(policy)
    # Writers of one resource take turns, so a read and a write of its policy cannot lose a change.
    await cells_db.lock_key(call.session, f"iam:{resource}")
    row = await call.session.scalar(
        select(BigtablePolicy).where(BigtablePolicy.resource == resource)
    )
    if row is not None and policy.get("etag") and policy["etag"] != row.etag:
        raise Refused("ABORTED", "The policy changed since it was read. Read it again.", 409)
    etag = secrets.token_urlsafe(9)
    kept = {k: v for k, v in policy.items() if k not in ("etag", "version")}
    if row is None:
        call.session.add(BigtablePolicy(resource=resource, policy=kept, etag=etag))
    else:
        row.policy = kept
        row.etag = etag
    await call.session.flush()
    return {**kept, "etag": etag}


async def test_iam_permissions(
    call: Call, caller: Scope, request: dict[str, Any]
) -> dict[str, Any]:
    await _resource(call, caller, request.get("resource", ""))
    asked = request.get("permissions") or []
    if not all(isinstance(p, str) and p.startswith("bigtable.") for p in asked):
        raise n.bad("A permission is a bigtable permission name.")
    return {"permissions": list(asked)}


async def list_hot_tablets(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    cluster_name = request.get("parent", "")
    # The route builds the name as projects/P/instances/I/clusters/C, with no "/" in any part.
    _, project, _, instance_id, _, cluster_id = cluster_name.split("/")
    n.allowed(caller.bigtable_prefix, instance_id)
    instance = await cells_db.instance_row(call.session, project, instance_id)
    found = await call.session.scalar(
        select(BigtableCluster.id).where(
            BigtableCluster.instance_id == instance.id, BigtableCluster.cluster_id == cluster_id
        )
    )
    if found is None:
        raise n.missing(f"Cluster {cluster_name} is not found.")
    return {"hotTablets": [], "nextPageToken": ""}
