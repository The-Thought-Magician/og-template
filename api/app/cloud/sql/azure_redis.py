"""Azure Cache for Redis (`Microsoft.Cache/Redis`): the cache calls, served by a Valkey container.

A cache is one Valkey container with one pair of access keys. Create, read, update, delete, list,
the key calls (listKeys, regenerateKey), forceReboot, export and import (to and from this server's
own backup volume, see azure_redis_export.py) and the name check are here. The features that need
Azure's network, clusters, geo-replication, persistence to storage or managed patching are refused
with a plain sentence.
"""

from typing import Any

from sqlalchemy import func, select
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.sql import azure_arm as arm
from app.cloud.sql import azure_engine as engine
from app.cloud.sql import azure_redis_export as exports
from app.cloud.sql import azure_sizes as sizes
from app.cloud.sql import valkey_snaps
from app.cloud.sql.settings_azure import AzureSqlSettings
from app.cloud.sql.tables_azure import AzureSqlInstance

KIND = "redis"
CACHE_TYPE = "Redis"
# Calls of a cache that this server does not do. Each one is refused, never accepted.
REFUSED_CHILDREN = frozenset(
    {
        "firewallRules",
        "patchSchedules",
        "linkedServers",
        "accessPolicies",
        "accessPolicyAssignments",
        "privateEndpointConnections",
    }
)
REFUSED_ACTIONS = frozenset({"flush", "listUpgradeNotifications"})
REFUSED_PROPERTIES = (
    "zones",
    "subnetId",
    "staticIP",
    "zonalAllocationPolicy",
    "replicasPerMaster",
    "replicasPerPrimary",
)
REDIS_CONFIG = frozenset({"maxmemory-policy"})
KEY_TYPES = frozenset({"Primary", "Secondary"})


def not_built(word: str) -> Refused:
    return Refused("NotSupported", f"This server does not do '{word}'.")


async def route(call: Call, caller: auth.Caller, target: arm.Target) -> Response:
    """A call on caches: the list, the name check, one cache, or one of its key or reboot calls."""
    method = call.request.method
    tail = target.tail or ""
    if not target.pairs:
        if tail.lower() == "redis" and method == "GET":
            return await list_caches(call, caller, target)
        if tail.lower() == "checknameavailability" and method == "POST":
            return await name_check(call, target)
        raise not_built(tail or method)
    name = target.pairs[0][1]
    if len(target.pairs) > 1:
        raise not_built(tail or target.pairs[1][0])
    if tail in REFUSED_CHILDREN or tail in REFUSED_ACTIONS:
        raise not_built(tail)
    if target.resource_group is None:
        raise Refused("NotSupported", "A cache call needs a resource group in its address.")
    arm.may_use(caller, name)
    if tail == "":
        return await cache(call, target)
    if method != "POST":
        raise not_built(tail)
    if tail == "listKeys":
        return arm.answer(keys_view(call, await find(call, target)), call.request.request_id)
    if tail == "regenerateKey":
        return await regenerate(call, target)
    if tail == "forceReboot":
        return await reboot(call, target)
    if tail == "export":
        return await export_call(call, target)
    if tail == "import":
        return await import_call(call, target)
    raise not_built(tail)


async def cache(call: Call, target: arm.Target) -> Response:
    method = call.request.method
    name = target.pairs[0][1]
    if method == "GET":
        row = await find(call, target)
        return arm.answer(await view(call, row), call.request.request_id)
    if method == "PUT":
        return await put(call, target, name)
    if method == "PATCH":
        row = await find(call, target)
        body = arm.body_of(call)
        await update(call, row, body, arm.properties_of(body))
        return arm.answer(await view(call, row), call.request.request_id)
    if method == "DELETE":
        row = await find(call, target)
        await engine.retire(engine.driver_of(call), row)
        await call.session.delete(row)
        return arm.empty(call.request.request_id)
    raise not_built(method)


async def find(call: Call, target: arm.Target) -> AzureSqlInstance:
    row = await engine.find_row(
        call.session, KIND, target.subscription, target.resource_group, target.pairs[0][1]
    )
    if row is None:
        raise arm.not_found(target)
    return row


def target_of(row: AzureSqlInstance) -> arm.Target:
    """The address of a cache row, as its envelope needs it."""
    return arm.Target(
        row.subscription, row.resource_group or None, arm.CACHE, ((CACHE_TYPE, row.name),), None
    )


async def view(call: Call, row: AzureSqlInstance) -> dict[str, Any]:
    """The cache in Azure's shape. `port` is Azure's own field for the plain port. Azure's TLS port
    is not served here, so `sslPort` is null."""
    p = row.properties
    properties: dict[str, Any] = {
        "redisVersion": p["redis_version"],
        "enableNonSslPort": True,
        "minimumTlsVersion": p["tls"],
        "publicNetworkAccess": p["public_access"],
        "sku": p["sku"],
        "redisConfiguration": {"maxmemory-policy": p["policy"]},
        "hostName": AzureSqlSettings().sql_azure_host,
        "port": row.port,
        "sslPort": None,
        "provisioningState": "Succeeded" if row.state == "Ready" else "Failed",
        "disableAccessKeyAuthentication": False,
    }
    return arm.resource(target_of(row), properties, location=p["location"], tags=p["tags"])


def keys_of(call: Call, row: AzureSqlInstance) -> dict[str, str]:
    if row.secret is None:
        raise Refused("InternalServerError", "The keys of this cache are missing.", 500)
    return engine.open_keys(call.settings, row.secret)


def keys_view(call: Call, row: AzureSqlInstance) -> dict[str, str]:
    keys = keys_of(call, row)
    return {"primaryKey": keys["primaryKey"], "secondaryKey": keys["secondaryKey"]}


async def name_check(call: Call, target: arm.Target) -> Response:
    body = arm.body_of(call)
    name = str(body.get("name", ""))
    if not sizes.CACHE_NAME.fullmatch(name):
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
    return arm.answer({"nameAvailable": not taken}, call.request.request_id)


async def list_caches(call: Call, caller: auth.Caller, target: arm.Target) -> Response:
    query = select(AzureSqlInstance).where(
        AzureSqlInstance.kind == KIND, AzureSqlInstance.subscription == target.subscription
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


def _redis_version(props: dict[str, Any]) -> str:
    version = props.get("redisVersion", "latest")
    return sizes.check_choice(version, sizes.REDIS_VERSIONS, "Redis version")


def _policy(props: dict[str, Any], default: str = "volatile-lru") -> str:
    config = props.get("redisConfiguration") or {}
    if not isinstance(config, dict):
        raise Refused("InvalidParameter", "The Redis configuration must be a JSON object.")
    for key in config:
        if key not in REDIS_CONFIG:
            raise Refused(
                "NotSupported", f"The Redis setting '{key}' is not available on this server."
            )
    value = config.get("maxmemory-policy", default)
    return sizes.check_choice(value, sizes.REDIS_POLICIES, "eviction policy")


def public_access(props: dict[str, Any], default: str = "Enabled") -> str:
    value = props.get("publicNetworkAccess", default)
    return sizes.check_choice(value, frozenset({"Enabled", "Disabled"}), "network access")


def _check_refusals(props: dict[str, Any]) -> None:
    for key in REFUSED_PROPERTIES:
        if props.get(key) not in (None, 0, []):
            raise Refused("NotSupported", f"The '{key}' option is not available on this server.")
    if props.get("shardCount") not in (None, 0, 1):
        raise Refused("NotSupported", "Clustering is not available on this server.")


def _check_plain(props: dict[str, Any], *, create: bool) -> None:
    """The cache is served without TLS here, so a create must say so (Azure's default is no plain
    port), and an update may not turn the plain port off while the cache has no other."""
    if (create or "enableNonSslPort" in props) and props.get("enableNonSslPort") is not True:
        raise Refused(
            "NotSupported",
            "This server serves the cache without TLS only: send enableNonSslPort true.",
        )


def _cpus(family: str) -> int:
    """The CPUs of the container. Our choice, not Azure's: one for Basic and Standard, two for
    Premium."""
    return 2 if family == "P" else 1


def _sku(sku: dict[str, Any]) -> dict[str, Any]:
    """The sku as it is kept and shown: name, family and capacity, checked by redis_memory."""
    sizes.redis_memory(sku)
    return {"name": sku["name"], "family": sku["family"], "capacity": sku["capacity"]}


async def put(call: Call, target: arm.Target, name: str) -> Response:
    """Create when the name is new, otherwise update (Azure's PUT does both)."""
    arm.check_name(name, sizes.CACHE_NAME, "cache")
    body = arm.body_of(call)
    props = arm.properties_of(body)
    existing = await engine.find_row(
        call.session, KIND, target.subscription, target.resource_group, name
    )
    if existing is not None:
        await update(call, existing, body, props)
        return arm.answer(await view(call, existing), call.request.request_id, 200)
    row = await create(call, target, name, body, props)
    return arm.answer(await view(call, row), call.request.request_id, 201)


async def create(
    call: Call, target: arm.Target, name: str, body: dict[str, Any], props: dict[str, Any]
) -> AzureSqlInstance:
    settings = engine.enabled_settings()
    driver = engine.driver_of(call)
    _check_refusals(props)
    _check_plain(props, create=True)
    sku = _sku(arm.sku_of(props.get("sku")))
    location = body.get("location")
    if not isinstance(location, str) or not location:
        raise Refused("InvalidParameter", "The location is required.")
    row = await engine.book_row(
        call.session,
        settings,
        kind=KIND,
        target=target,
        name=name,
        memory_mb=sizes.redis_memory(sku),
        cpus=_cpus(sku["family"]),
        location=location,
    )
    # Every refusal of the values comes before the volumes are made, so a refused create leaves
    # no volume behind.
    kept = {
        "redis_version": _redis_version(props),
        "tls": props.get("minimumTlsVersion", "1.2"),
        "public_access": public_access(props),
        "sku": sku,
        "policy": _policy(props),
        "tags": body.get("tags") or {},
    }
    keys = engine.new_keys()
    row.secret = engine.seal(call.settings, keys)
    row.properties |= kept
    try:
        await engine.make_valkey_volumes(
            driver, row, valkey_snaps.data_mb(row.memory_mb), settings.sql_azure_export_max_mb
        )
        await remake(call, driver, row, keys, new=True)
    except Exception:
        # The volumes may have been made before the container; a failed step removes them again.
        await engine.discard(driver, row)
        raise
    return row


async def remake(
    call: Call, driver: Any, row: AzureSqlInstance, keys: dict[str, str], *, new: bool = False
) -> None:
    """The container again, keyed with the primary key, with the current size and policy."""
    await engine.remake_valkey(
        driver,
        row,
        cpus=_cpus(row.properties["sku"]["family"]),
        password=keys["primaryKey"],
        policy=row.properties["policy"],
        new=new,
    )


async def update(
    call: Call, row: AzureSqlInstance, body: dict[str, Any], props: dict[str, Any]
) -> None:
    """Changes the size, the policy, the network access, the TLS minimum and the tags. A change of
    size or policy makes the container again, with the same keys."""
    _check_refusals(props)
    _check_plain(props, create=False)
    p = dict(row.properties)
    if "redisVersion" in props and _redis_version(props) != p["redis_version"]:
        raise Refused("NotSupported", "A change of Redis version is not available on this server.")
    if "publicNetworkAccess" in props:
        p["public_access"] = public_access(props, p["public_access"])
    if "minimumTlsVersion" in props:
        p["tls"] = props["minimumTlsVersion"]
    if "tags" in body:
        p["tags"] = body["tags"] or {}
    remake_needed = "redisConfiguration" in props
    if "redisConfiguration" in props:
        p["policy"] = _policy(props, p["policy"])
    if "sku" in props:
        sku = _sku(arm.sku_of(props["sku"]))
        remake_needed = remake_needed or sku != p["sku"] or row.memory_mb != sizes.redis_memory(sku)
        row.memory_mb = sizes.redis_memory(sku)
        p["sku"] = sku
    row.properties = p
    if remake_needed:
        await remake(call, engine.driver_of(call), row, keys_of(call, row))


async def regenerate(call: Call, target: arm.Target) -> Response:
    """A new key. The primary key is the one the container checks, so that makes the container
    again with the new key. The secondary is stored and shown; the container checks only the
    primary, which is a difference from Azure (see docs/cloud/sql-azure.md)."""
    row = await find(call, target)
    key_type = sizes.check_choice(arm.body_of(call).get("keyType"), KEY_TYPES, "key type")
    keys = keys_of(call, row)
    field = "primaryKey" if key_type == "Primary" else "secondaryKey"
    keys[field] = engine.new_keys()[field]
    row.secret = engine.seal(call.settings, keys)
    if key_type == "Primary":
        await remake(call, engine.driver_of(call), row, keys)
    return arm.answer(keys_view(call, row), call.request.request_id)


async def reboot(call: Call, target: arm.Target) -> Response:
    row = await find(call, target)
    if arm.body_of(call).get("rebootType", "AllNodes") != "AllNodes":
        raise Refused("NotSupported", "Only a reboot of all nodes is available on this server.")
    await remake(call, engine.driver_of(call), row, keys_of(call, row))
    return arm.empty(call.request.request_id)


async def export_call(call: Call, target: arm.Target) -> Response:
    """Export: the cache's RDB file is kept in its backup volume. Azure answers 202, as for a long
    call."""
    row = await find(call, target)
    await exports.export(call, engine.driver_of(call), row, arm.body_of(call))
    return arm.empty(call.request.request_id, 202)


async def import_call(call: Call, target: arm.Target) -> Response:
    """Import: an export is copied back into the data volume, and the cache restarts to load it."""
    row = await find(call, target)
    driver = engine.driver_of(call)
    await exports.import_(call, driver, row, arm.body_of(call))
    await remake(call, driver, row, keys_of(call, row))
    return arm.empty(call.request.request_id, 202)
