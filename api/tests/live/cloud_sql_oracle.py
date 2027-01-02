# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official OCI Python SDK's Autonomous Database and Redis clients against a running
server.

Start the server with scripts/cloud_try.sh, then make a key with `python -m app.cloud key add
--cloud oracle --sql app-` and save its config lines to ORACLE_SQL_CONFIG. ORACLE_SQL_ENDPOINT is
the server's address, and ORACLE_SQL_COMPARTMENT is any compartment id string. Written, not run: the
main session runs it once, at the end. Nothing here calls Oracle."""

import os
import sys
from collections.abc import Callable

import oci

NAME = "app-live-db"


def _step(label: str, call: Callable[[], object]) -> object:
    try:
        result = call()
    except oci.exceptions.ServiceError as error:
        print(f"FAIL {label}: {error.status} {error.code}")
        raise
    print(f"ok   {label}")
    return result


def main() -> int:
    config = oci.config.from_file(os.environ["ORACLE_SQL_CONFIG"], "DEFAULT")
    endpoint = os.environ["ORACLE_SQL_ENDPOINT"]
    compartment = os.environ["ORACLE_SQL_COMPARTMENT"]
    database = oci.database.DatabaseClient(config, service_endpoint=endpoint)
    cache = oci.redis.RedisClusterClient(config, service_endpoint=endpoint)

    created = _step(
        "create database",
        lambda: (
            database.create_autonomous_database(
                oci.database.models.CreateAutonomousDatabaseDetails(
                    compartment_id=compartment,
                    db_name="appdb",
                    display_name=NAME,
                    admin_password="Passw0rd-Long",
                    db_workload="OLTP",
                    compute_count=1,
                    data_storage_size_in_tbs=0.01,
                )
            ).data
        ),
    )
    db_id = created.id
    _step("get database", lambda: database.get_autonomous_database(db_id).data)
    _step("list databases", lambda: database.list_autonomous_databases(compartment).data)
    _step("stop database", lambda: database.stop_autonomous_database(db_id))
    _step("start database", lambda: database.start_autonomous_database(db_id))
    _step(
        "update database",
        lambda: database.update_autonomous_database(
            db_id,
            oci.database.models.UpdateAutonomousDatabaseDetails(display_name=NAME + "-2"),
        ),
    )
    _step("delete database", lambda: database.delete_autonomous_database(db_id))

    cluster = _step(
        "create cache cluster",
        lambda: (
            cache.create_redis_cluster(
                oci.redis.models.CreateRedisClusterDetails(
                    compartment_id=compartment,
                    display_name="app-live-cache",
                    software_version="VALKEY_8_1",
                    node_count=1,
                    shard_count=1,
                    node_memory_in_gbs=1,
                    cluster_mode="NONSHARDED",
                )
            ).data
        ),
    )
    _step("get cache cluster", lambda: cache.get_redis_cluster(cluster.id).data)
    _step("list cache nodes", lambda: cache.list_redis_cluster_nodes(cluster.id).data)
    _step("delete cache cluster", lambda: cache.delete_redis_cluster(cluster.id))
    print("all steps ran")
    return 0


if __name__ == "__main__":
    sys.exit(main())
