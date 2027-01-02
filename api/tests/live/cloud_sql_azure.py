# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs Azure's official management clients (azure-mgmt-postgresqlflexibleservers, azure-mgmt-redis
and azure-mgmt-redisenterprise) against a running server.

It prints each check that passed. It is not part of the test run, and it is run once, at the end
of the list, by the main session. Set these first, with the values `key add --cloud azure --sql`
printed:

    SQL_AZURE_URL             the server address, for example http://127.0.0.1:8200
    AZURE_TENANT_ID           the tenant the server printed
    AZURE_CLIENT_ID           the client id the server printed
    AZURE_CLIENT_SECRET       the client secret the server printed
    AZURE_AUTHORITY_HOST      the server address again, for the sign-in

Then run it with the project's Python, as `python tests/live/cloud_sql_azure.py`. It makes one
Postgres server, one database, one cache and one Managed Redis cluster, and removes them again.
Names are made with a prefix, so the keys must allow it.
"""

import os
import uuid

from azure.identity import ClientSecretCredential
from azure.mgmt.postgresqlflexibleservers import PostgreSQLManagementClient
from azure.mgmt.redis import RedisManagementClient
from azure.mgmt.redisenterprise import RedisEnterpriseManagementClient

SUBSCRIPTION = "00000000-0000-4000-8000-000000000003"
GROUP = "live-sql"
SUFFIX = uuid.uuid4().hex[:6]
SERVER = f"live-pg-{SUFFIX}"
CACHE = f"live-cache-{SUFFIX}"
CLUSTER = f"live-mr-{SUFFIX}"
PASSWORD = "Live-pass-1"


def checked(label: str) -> None:
    print(f"ok: {label}")


def main() -> None:
    base = os.environ["SQL_AZURE_URL"].rstrip("/")
    credential = ClientSecretCredential(
        tenant_id=os.environ["AZURE_TENANT_ID"],
        client_id=os.environ["AZURE_CLIENT_ID"],
        client_secret=os.environ["AZURE_CLIENT_SECRET"],
        authority=os.environ["AZURE_AUTHORITY_HOST"],
        # Without this, the sign-in asks login.microsoftonline.com about our local authority.
        disable_instance_discovery=True,
    )
    scope = ["https://management.azure.com/.default"]
    pg = PostgreSQLManagementClient(
        credential, SUBSCRIPTION, base_url=base, credential_scopes=scope
    )
    redis = RedisManagementClient(credential, SUBSCRIPTION, base_url=base, credential_scopes=scope)
    managed = RedisEnterpriseManagementClient(
        credential, SUBSCRIPTION, base_url=base, credential_scopes=scope
    )

    server = pg.servers.begin_create_or_update(
        GROUP,
        SERVER,
        {
            "location": "westus",
            "sku": {"name": "Standard_B2s", "tier": "Burstable"},
            "properties": {
                "administratorLogin": "live_admin",
                "administratorLoginPassword": PASSWORD,
                "version": "16",
                "storage": {"storageSizeGB": 32},
            },
        },
    ).result()
    assert server.properties.state == "Ready"
    checked("postgres server created and ready")

    pg.databases.begin_create(GROUP, SERVER, "shop", {"properties": {}}).result()
    names = [item.name for item in pg.databases.list_by_server(GROUP, SERVER)]
    assert "shop" in names
    checked("postgres database created and listed")

    pg.servers.begin_delete(GROUP, SERVER).result()
    checked("postgres server removed")

    redis.redis.begin_create(
        GROUP,
        CACHE,
        {
            "location": "westus",
            "properties": {
                "sku": {"name": "Standard", "family": "C", "capacity": 1},
                "enableNonSslPort": True,
            },
        },
    ).result()
    keys = redis.redis.list_keys(GROUP, CACHE)
    assert keys.primary_key
    checked("redis cache created and its keys listed")
    redis.redis.begin_delete(GROUP, CACHE).result()
    checked("redis cache removed")

    managed.redis_enterprise.begin_create(
        GROUP,
        CLUSTER,
        {"location": "westus", "sku": {"name": "Balanced_B0"}, "properties": {}},
    ).result()
    managed.databases.begin_create(GROUP, CLUSTER, "default", {"properties": {}}).result()
    managed.redis_enterprise.begin_delete(GROUP, CLUSTER).result()
    checked("managed redis cluster created and removed")
    print(f"all checks passed for {SERVER}, {CACHE} and {CLUSTER}")


if __name__ == "__main__":
    main()
