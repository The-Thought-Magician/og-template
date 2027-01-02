"""Azure Managed Redis (`Microsoft.Cache/redisEnterprise`): the cluster and its one database.

A cluster is one Valkey container with one database, which Azure names `default`. Create, read,
update, delete, list, the key calls on the database, and regenerateKey are here. Enterprise
tiers, clusters (sharding), geo-replication, modules, persistence, customer keys and zones need
software or machines this server does not have, and are refused with a plain sentence.
"""

from typing import Any

from sqlalchemy import select
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.sql import azure_arm as arm
from app.cloud.sql import azure_engine as engine
from app.cloud.sql import azure_redis as redis
from app.cloud.sql import azure_sizes as sizes
from app.cloud.sql import valkey_snaps
from app.cloud.sql.settings_azure import AzureSqlSettings
from app.cloud.sql.tables_azure import AzureSqlInstance

KIND = "redis_enterprise"
CLUSTER_TYPE = "redisEnterprise"
DATABASE = "default"
# Azure's eviction names, and the Valkey policy each one runs as.
EVICTION = {
    "NoEviction": "noeviction",
    "VolatileLRU": "volatile-lru",
    "AllKeysLRU": "allkeys-lru",
    "VolatileLFU": "volatile-lfu",
    "AllKeysLFU": "allkeys-lfu",
    "VolatileTTL": "volatile-ttl",
    "VolatileRandom": "volatile-random",
    "AllKeysRandom": "allkeys-random",
}
CPUS = 2
REFUSED_CLUSTER = (
    "zones",
    "identity",
    "encryption",
    "privateEndpointConnections",
    "redundancyMode",
)
REFUSED_DATABASE = ("geoReplication", "modules", "notifyKeyspaceEvents")
REFUSED_CHILDREN = frozenset(
    {"privateEndpointConnections", "migrations", "accessPolicyAssignments", "privateLinkResources"}
)


def not_built(word: str) -> Refused:
    return Refused("NotSupported", f"This server does not do '{word}'.")


async def route(call: Call, caller: auth.Caller, target: arm.Target) -> Response:
    """The list, one cluster, its database, or the key calls of the database."""
    method = call.request.method
    tail = target.tail or ""
    if not target.pairs:
        if tail.lower() == CLUSTER_TYPE.lower() and method == "GET":
            return await list_clusters(call, caller, target)
        raise not_built(tail or method)
    if target.resource_group is None:
        raise Refused("NotSupported", "A cluster call needs a resource group in its address.")
    arm.may_use(caller, target.pairs[0][1])
    if tail in REFUSED_CHILDREN:
        raise not_built(tail)
    if len(target.pairs) == 1 and tail == "databases" and method == "GET":
        return await list_databases(call, target)
    if len(target.pairs) == 1 and tail == "":
        return await cluster(call, target)
    if len(target.pairs) == 2 and target.pairs[1][0] == "databases" and tail == "":
        return await database(call, target)
    if len(target.pairs) == 2 and target.pairs[1][0] == "databases" and method == "POST":
        if tail == "listKeys":
            return arm.answer(
                redis.keys_view(call, await find(call, target)), call.request.request_id
            )
        if tail == "regenerateKey":
            return await regenerate(call, target)
    raise not_built(tail or target.pairs[-1][0])


async def find(call: Call, target: arm.Target) -> AzureSqlInstance:
    row = await engine.find_row(
        call.session, KIND, target.subscription, target.resource_group, target.pairs[0][1]
    )
    if row is None:
        raise arm.not_found(cluster_only(target))
    return row


def cluster_only(target: arm.Target) -> arm.Target:
    return arm.Target(
        target.subscription, target.resource_group, target.namespace, target.pairs[:1], None
    )


def cluster_target(row: AzureSqlInstance) -> arm.Target:
    return arm.Target(
        row.subscription, row.resource_group or None, arm.CACHE, ((CLUSTER_TYPE, row.name),), None
    )


def database_view(target: arm.Target, row: AzureSqlInstance) -> dict[str, Any]:
    """The `default` database: its port, its policy and its settings, in Azure's shape."""
    p = row.properties
    properties: dict[str, Any] = {
        "clientProtocol": "Plaintext",
        "port": row.port,
        "clusteringPolicy": "NoCluster",
        "evictionPolicy": p["eviction"],
        "persistence": {"aofEnabled": False, "rdbEnabled": False},
        "modules": [],
        "accessKeysAuthentication": "Enabled",
        "redisVersion": p["redis_version"],
        "provisioningState": "Succeeded",
        "resourceState": "Running",
    }
    return arm.resource(target, properties)


def cluster_view(row: AzureSqlInstance) -> dict[str, Any]:
    p = row.properties
    properties: dict[str, Any] = {
        "hostName": AzureSqlSettings().sql_azure_host,
        "minimumTlsVersion": p["tls"],
        "publicNetworkAccess": p["public_access"],
        "highAvailability": "Disabled",
        "redisVersion": p["redis_version"],
        "provisioningState": "Succeeded",
        "resourceState": "Running",
    }
    return arm.resource(
        cluster_target(row),
        properties,
        location=p["location"],
        tags=p["tags"],
        sku={"name": p["sku"]},
    )


async def list_clusters(call: Call, caller: auth.Caller, target: arm.Target) -> Response:
    query = select(AzureSqlInstance).where(
        AzureSqlInstance.kind == KIND, AzureSqlInstance.subscription == target.subscription
    )
    if target.resource_group is not None:
        query = query.where(AzureSqlInstance.resource_group == target.resource_group)
    rows = (await call.session.execute(query.order_by(AzureSqlInstance.name))).scalars().all()
    items = [
        cluster_view(row)
        for row in rows
        if caller.sql_prefix is not None and row.name.startswith(caller.sql_prefix)
    ]
    return arm.answer(arm.list_of(items), call.request.request_id)


async def list_databases(call: Call, target: arm.Target) -> Response:
    row = await find(call, target)
    base = target.child("databases", DATABASE)
    return arm.answer(arm.list_of([database_view(base, row)]), call.request.request_id)


async def cluster(call: Call, target: arm.Target) -> Response:
    method = call.request.method
    if method == "GET":
        return arm.answer(cluster_view(await find(call, target)), call.request.request_id)
    if method == "PUT":
        return await put(call, target)
    if method == "PATCH":
        row = await find(call, target)
        body = arm.body_of(call)
        await update(call, row, body, arm.properties_of(body))
        return arm.answer(cluster_view(row), call.request.request_id)
    if method == "DELETE":
        row = await find(call, target)
        await engine.retire(engine.driver_of(call), row)
        await call.session.delete(row)
        return arm.empty(call.request.request_id)
    raise not_built(method)


async def database(call: Call, target: arm.Target) -> Response:
    """The `default` database. Its settings are kept on the cluster row."""
    if target.pairs[1][1] != DATABASE:
        raise Refused(
            "NotSupported", "Only the database named default is available on this server."
        )
    row = await find(call, target)
    method = call.request.method
    if method == "GET":
        return arm.answer(database_view(target, row), call.request.request_id)
    if method == "PUT":
        body = arm.body_of(call)
        await update_database(call, row, arm.properties_of(body))
        return arm.answer(database_view(target, row), call.request.request_id, 200)
    if method == "PATCH":
        body = arm.body_of(call)
        await update_database(call, row, arm.properties_of(body))
        return arm.answer(database_view(target, row), call.request.request_id)
    raise Refused("NotSupported", "The default database cannot be removed on this server.")


async def put(call: Call, target: arm.Target) -> Response:
    arm.check_name(target.pairs[0][1], sizes.CACHE_NAME, "cluster")
    body = arm.body_of(call)
    props = arm.properties_of(body)
    existing = await engine.find_row(
        call.session, KIND, target.subscription, target.resource_group, target.pairs[0][1]
    )
    if existing is not None:
        await update(call, existing, body, props)
        return arm.answer(cluster_view(existing), call.request.request_id, 200)
    row = await create(call, target, body, props)
    return arm.answer(cluster_view(row), call.request.request_id, 201)


def _check_cluster(props: dict[str, Any]) -> None:
    for key in REFUSED_CLUSTER:
        if props.get(key) not in (None, 0, [], {}, "None"):
            raise Refused("NotSupported", f"The '{key}' option is not available on this server.")
    if props.get("highAvailability", "Disabled") != "Disabled":
        raise Refused("NotSupported", "High availability is not available on this server.")


def _check_database(props: dict[str, Any]) -> None:
    """Refuses the database options this server does not run. Absent means the default."""
    if props.get("clientProtocol", "Plaintext") != "Plaintext":
        raise Refused("NotSupported", "Encrypted client access is not available; use Plaintext.")
    if props.get("clusteringPolicy", "NoCluster") != "NoCluster":
        raise Refused("NotSupported", "Clustering is not available on this server.")
    if props.get("accessKeysAuthentication", "Enabled") != "Enabled":
        raise Refused("NotSupported", "Only access keys are available on this server.")
    persistence = props.get("persistence") or {}
    if persistence.get("aofEnabled") or persistence.get("rdbEnabled"):
        raise Refused("NotSupported", "Persistence to storage is not available on this server.")
    for key in REFUSED_DATABASE:
        if props.get(key) not in (None, 0, [], {}, ""):
            raise Refused("NotSupported", f"The '{key}' option is not available on this server.")
    if props.get("redisVersion", "latest") not in sizes.ENTERPRISE_VERSIONS:
        raise Refused("NotSupported", "That Redis version is not available on this server.")


def _eviction(props: dict[str, Any], default: str) -> str:
    value = props.get("evictionPolicy", default)
    if value not in EVICTION:
        raise Refused("InvalidParameter", f"The eviction policy '{value}' is not available here.")
    return value


async def create(
    call: Call, target: arm.Target, body: dict[str, Any], props: dict[str, Any]
) -> AzureSqlInstance:
    """The cluster and its default database, with Azure's defaults. The database's own settings
    are changed by a call on the database, as on Azure."""
    settings = engine.enabled_settings()
    driver = engine.driver_of(call)
    _check_cluster(props)
    sku = arm.sku_of(body.get("sku"))
    sku_name = str(sku.get("name", ""))
    memory = sizes.enterprise_memory(sku_name)
    location = body.get("location")
    if not isinstance(location, str) or not location:
        raise Refused("InvalidParameter", "The location is required.")
    row = await engine.book_row(
        call.session,
        settings,
        kind=KIND,
        target=target,
        name=target.pairs[0][1],
        memory_mb=memory,
        cpus=CPUS,
        location=location,
    )
    keys = engine.new_keys()
    row.secret = engine.seal(call.settings, keys)
    row.properties |= {
        "sku": sku_name,
        "tls": props.get("minimumTlsVersion", "1.2"),
        "public_access": redis.public_access(props),
        "redis_version": sizes.check_choice(
            props.get("redisVersion", "latest"), sizes.ENTERPRISE_VERSIONS, "Redis version"
        ),
        "eviction": "NoEviction",
        "tags": body.get("tags") or {},
    }
    # The data and backup volumes are made here, as Azure Cache for Redis makes them; the
    # container mounts both.
    await engine.make_valkey_volumes(
        driver,
        row,
        valkey_snaps.data_mb(row.memory_mb),
        settings.sql_azure_export_max_mb,
    )
    try:
        await _remake(driver, row, keys, new=True)
    except Exception:
        await engine.discard(driver, row)
        raise
    return row


async def _remake(
    driver: Any, row: AzureSqlInstance, keys: dict[str, str], *, new: bool = False
) -> None:
    await engine.remake_valkey(
        driver,
        row,
        cpus=CPUS,
        password=keys["primaryKey"],
        policy=EVICTION[row.properties["eviction"]],
        new=new,
    )


async def update(
    call: Call, row: AzureSqlInstance, body: dict[str, Any], props: dict[str, Any]
) -> None:
    """Changes the size, the network access, the TLS minimum and the tags of the cluster."""
    _check_cluster(props)
    p = dict(row.properties)
    if "minimumTlsVersion" in props:
        p["tls"] = props["minimumTlsVersion"]
    if "publicNetworkAccess" in props:
        p["public_access"] = redis.public_access(props, p["public_access"])
    if "tags" in body:
        p["tags"] = body["tags"] or {}
    remake_needed = False
    if "sku" in body and body["sku"] is not None:
        name = str(arm.sku_of(body["sku"]).get("name", ""))
        memory = sizes.enterprise_memory(name)
        remake_needed = memory != row.memory_mb
        row.memory_mb = memory
        p["sku"] = name
    row.properties = p
    if remake_needed:
        await _remake(engine.driver_of(call), row, redis.keys_of(call, row))


async def update_database(call: Call, row: AzureSqlInstance, props: dict[str, Any]) -> None:
    """Changes the eviction policy of the default database. Other settings are checked and kept
    as they are. A change of eviction makes the container again."""
    _check_database(props)
    p = dict(row.properties)
    new = _eviction(props, p["eviction"])
    changed = new != p["eviction"]
    p["eviction"] = new
    row.properties = p
    if changed:
        await _remake(engine.driver_of(call), row, redis.keys_of(call, row))


async def regenerate(call: Call, target: arm.Target) -> Response:
    """A new key for the cluster's one database. The primary key is the one the container checks,
    so its change makes the container again, as on Azure Cache for Redis."""
    row = await find(call, target)
    key_type = sizes.check_choice(arm.body_of(call).get("keyType"), redis.KEY_TYPES, "key type")
    keys = redis.keys_of(call, row)
    field = "primaryKey" if key_type == "Primary" else "secondaryKey"
    keys[field] = engine.new_keys()[field]
    row.secret = engine.seal(call.settings, keys)
    if key_type == "Primary":
        await _remake(engine.driver_of(call), row, keys)
    return arm.answer(redis.keys_view(call, row), call.request.request_id)
