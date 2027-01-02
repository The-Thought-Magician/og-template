# Azure SQL calls on this server

This page is about the Azure part of the SQL service in `python -m app.cloud`.
It answers Azure's management calls for three services: Azure Database for PostgreSQL,
Azure Cache for Redis and Azure Managed Redis.

## What it does

A server, a cache or a cluster is one container on this machine.
Postgres runs in a `postgres` image, and the Redis services run in a `valkey` image, because Valkey
is the open Redis-compatible engine we have.
Each instance has one host port, on `127.0.0.1` only.

The calls are Azure Resource Manager calls, at `/subscriptions/...`.
The official clients `azure-mgmt-postgresqlflexibleservers`, `azure-mgmt-redis` and
`azure-mgmt-redisenterprise` change only the address and the credentials.
The sign-in uses the key's client id and secret, and the token is for Azure's management audience.

Calls that this part cannot run are refused with Azure's error body and a plain sentence.
They are never accepted and ignored.

## Setup

1. Make a client for the app with `key add --cloud azure --sql PREFIX`.
   An empty prefix lets the client use every name.
   The command prints the tenant id, the client id and the client secret once.
2. Set these in the environment, with the server's own address in `AZURE_AUTHORITY_HOST`.
3. Turn the part on with `SQL_AZURE_ENABLED=true`.
   It is off by default, and then every call of this part is refused.
4. Start the container driver with `CLOUD_RUN_CONTAINERS=true`.
   Without it, each call that needs a container is refused.
5. Optional settings, all with safe defaults:
   - `SQL_AZURE_HOST` (default `127.0.0.1`): the loopback address the ports are bound to.
   - `SQL_AZURE_PORT_FROM` and `SQL_AZURE_PORT_TO` (default `15432` to `15531`): the host ports of instances.
   - `SQL_AZURE_TOTAL_MEMORY_MB` (default `4096`): the memory all instances may use together.
   - `SQL_AZURE_MAX_INSTANCES` (default `8`): how many instances may exist.
   - `SQL_AZURE_POSTGRES_IMAGE` (default `postgres`): the tag is the version, such as `postgres:17`.
   - `SQL_AZURE_VALKEY_IMAGE` (default `valkey/valkey:8`).

## Calls that work

Postgres (api-version `2026-10-01`):

- Servers: create, read, list by resource group or subscription, update, delete.
- Start, stop and restart.
- Databases: create (UTF8 only), read, list, delete.
- Configurations: the Postgres parameters in the list below, read, list and set.
- Backups: taken by hand with a `pg_dump` file, read, list and delete.
- Cache export and import are built to this server's own backup volume, not to a storage container:
  an export keeps `export-<n>.rdb` there (the `prefix` and `container` text are kept as labels only), and an import names an export by its prefix and restarts the cache.
  The last ten exports are kept, and the total is `SQL_AZURE_EXPORT_MAX_MB`.
- Point-in-time restore: from the newest backup at or before the time asked for.
- The name check.

Azure Cache for Redis (api-version `2024-11-01`):

- Caches: create, read, list, update, delete, and the name check.
- The access keys: list, and regenerate (primary or secondary).
- Force reboot (all nodes).

Azure Managed Redis (api-version `2026-09-01`):

- Clusters: create, read, list, update, delete.
- The database `default`: read, and update of its eviction policy.
- The access keys of the database: list, and regenerate.

Sizes are the ones in `azure_sizes.py`.
Postgres: `Standard_B1ms`, `Standard_B2s`, `Standard_D2ds_v5`, `Standard_D4ds_v5`.
Redis: Basic and Standard (family C, capacity 0 to 6), Premium (family P, capacity 1 to 5).
Managed Redis: `Balanced_B0`, `Balanced_B1`, `Balanced_B3`, `Balanced_B5`.

Postgres parameters that can be set: `max_connections`, `work_mem`, `statement_timeout`,
`idle_in_transaction_session_timeout`, `log_min_duration_statement`.
Each one is a whole number in a range, and each one is passed to the server at start.

## Calls that are refused

These are refused with `NotSupported` and a sentence that says why:

- IP firewall rules, virtual networks, private endpoints and zones: this server listens on `127.0.0.1` only.
- High availability, replicas, geo-replication and linked servers: one machine.
- Microsoft Entra administrators and Entra sign-in: this server has no Entra directory.
- Customer-managed keys.
- Major version upgrades and storage changes.
- Redis clustering (`shardCount` above 1), flush, patch schedules, and Redis
  settings other than `maxmemory-policy`.
- Enterprise Managed Redis tiers, which need Redis Enterprise software.
- Modules, persistence to storage, and encrypted client access (TLS) for caches and clusters.
- Any call with a name outside the key's prefix (`403 AuthorizationFailed`).

## Differences from Azure

- The port is in the response as `port`. Azure's Postgres model has no port, and each instance has its own port here.
  Read it from the response; the SDK keeps unknown fields out of its model, so read it from the raw body.
- Redis is served without TLS. The create call must send `enableNonSslPort: true`, and `sslPort` is null.
- The host is `SQL_AZURE_HOST` for every instance, and the instances differ by port.
- A Valkey cache keeps nothing across a restart, as a cache does. A Postgres server keeps its data.
- A change of size or parameter restarts the container. The data is kept. The restart is the interruption.
- Automatic backups are not taken: there is no background loop. Backups are taken by a `PUT` on `backups/{name}`.
  A point-in-time restore uses the newest backup at or before the time. It is not a log-based restore,
  so the time between two backups is lost.
- The restore needs the admin password in the request. The old password is not kept, so the restored
  server takes the one sent.
- The Redis secondary key is stored and shown, but the container checks only the primary key.
  Azure accepts both; here a client that uses only the secondary key will not connect.
- A refusal after a container change leaves the container changed. The container calls are not part of the database transaction.
- The resource group is a name in the address. Resource groups are not created or removed here.

## Security

- The admin password is not stored in our tables. It is given to the Postgres container as an environment variable at create.
  `docker inspect` on this machine can show it, which only the owner can run.
- The Redis keys are stored encrypted with the server's secret, as the cloud keys are.
- The container has its own network, its memory, CPU, process and disk limits, no extra rights beyond the
  Postgres start-up rights (`CHOWN`, `SETUID`, `SETGID`, `DAC_OVERRIDE`, `FOWNER`), no host folder and no Docker socket.
- A server has a second volume for its backups, as large as its data volume, and both count towards `CONTAINER_TOTAL_DISK_MB`: a full backup can be as large as the data.
- The password changed by `ALTER USER` is read from the container's environment (`PW`) by a fixed psql script, `box.SET_PASSWORD_SCRIPT`, and is never in argv.
  It can be seen by `docker top` on this machine, which only the owner has.

## Passwords and failed servers

- An administrator password is sent in the container's environment only (`PW`, `ROLE`, `DB`), never in argv.
- A server or cache whose new container does not start is kept in state `Failed` with its data volume.
  A retry of the change is not built for Azure yet; a delete removes it.
- Whether Azure shows `Failed` for this case is Not confirmed; the name is the ARM provisioning name.

## Not confirmed

- The sizes' memory and CPU numbers are this server's choice, near Azure's cache sizes. They are not Azure's published numbers.
- The Postgres parameter defaults are Postgres's documented defaults.
- The ARM error codes other than the common ones, and Azure's exact codes for password and name rules.
- That `psql -c` substitutes a psql variable (`:'pw'`) in the password change. This is the least sure part of the code.
- That Azure's clients accept the empty 200 answers for start, stop and restart, and a 201 without a polling header.
- The token scope for the management audience: the official clients sign in with `https://management.azure.com/.default` and the Redis calls were accepted on 2027-01-02 (see Checks).
- The container driver's names and its `execute` result fields, which are the contract in `app/cloud/containers/driver.py`.

## Files

- `api/app/cloud/sql/azure.py`: the entry point, the address check, the refusals.
- `api/app/cloud/sql/azure_arm.py`: the address, the api-version, the caller, the bodies and the envelope.
- `api/app/cloud/sql/azure_postgres.py` and `azure_postgres_parts.py`: Postgres servers and their children.
- `api/app/cloud/sql/azure_redis.py` and `azure_redis_enterprise.py`: the caches and Managed Redis.
- `api/app/cloud/sql/azure_engine.py`: the containers, the ports, the limits and the readiness wait.
- `api/app/cloud/sql/azure_sizes.py`: the sizes, names, passwords and parameters.
- `api/app/cloud/sql/tables_azure.py` and `settings_azure.py`.
- Tests: `api/tests/cloud/test_sql_azure_pure.py`, `test_sql_azure_servers.py`.
- Live check: `api/tests/live/cloud_sql_azure.py`.

Tested with the official clients on 2027-01-02: `azure-identity` 1.27.1, `azure-mgmt-redis` 14.5.0 and `azure-mgmt-redisenterprise` 4.0.0.
The Redis cache (created, keys listed, removed) and the Managed Redis cluster (created, database made, removed) passed.
The Postgres steps did not run, and the script stops at the Postgres create: the smallest Azure Postgres size (`Standard_B1ms`) needs a 2048 MB container, and the owner allows 1024 MB per check.
The Redis steps were run alone from a scratch copy of the script without the Postgres steps.
The script asks for Postgres 16, not 17: `postgres:17` is 672 MB on disk, over the 400 MB limit.
The sign-in turns off instance discovery, which would otherwise send a request to login.microsoftonline.com about the local authority.
