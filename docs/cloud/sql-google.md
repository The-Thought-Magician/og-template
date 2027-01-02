# Google Cloud SQL and Memorystore on this server

Status: tested with the official client on 2027-01-02 (see "Checks").

## What it does

This server answers Google's Cloud SQL Admin API (`/sql/v1beta4/`) and the Memorystore instance calls (`/v1/projects/P/locations/L/instances`).
The official Python clients can use it by changing only the address and the key file.
An instance is a container from the shared container driver.
A Cloud SQL instance is a Postgres server.
A Memorystore instance is a Valkey server.

## Off by default

Both services need containers.
`CLOUD_RUN_CONTAINERS` is false by default, so every call that needs a container is refused with a plain sentence.
Set it to `true` to run instances.

## Settings

All settings are in `api/app/cloud/sql/settings_google.py`.

- `CLOUD_RUN_CONTAINERS`: false by default. Shared with the container driver.
- `CLOUD_SQL_PORTS_FROM` and `CLOUD_SQL_PORTS_TO`: the host ports that instances take, in order, on 127.0.0.1. Default 15400 to 15499.
- `CLOUD_SQL_MAX_DISK_GB`: the biggest data disk an instance may ask for. Default 1024.
- `CLOUD_SQL_MAX_INSTANCES`: how many instances one project may hold here. Default 5.

## Keys

A key made with `--sql PREFIX` may use only the instances whose names start with PREFIX.
A key without the option may use no instance.

## Cloud SQL: what is served

- Instances: insert, get, list, patch, update (full replace), delete.
- Start, stop and restart. The official client stops and starts an instance with a patch of `settings.activationPolicy`: `NEVER` stops it and `ALWAYS` starts it. A stored policy is shown back in the settings, and an insert with `NEVER` makes a stopped instance.
- Connection settings: the address 127.0.0.1 and the instance's port (see "Not confirmed").
- Users: list, get, insert, update (password), delete. The `postgres` user cannot be deleted.
- Databases: list, get, insert, delete. The `postgres` database cannot be deleted.
- Backups: take one, list, get, delete. A backup is a logical dump (`pg_dumpall`), not a physical snapshot.
- Restore a successful backup into the same instance.
- Operations: get, list. Cancel is refused, because nothing here runs for long.
- Tiers and database flags (the list of allowed Postgres settings).

### Sizes

Each tier is a set of our own limits for one container.
The tiers are `db-f1-micro`, `db-g1-small`, `db-custom-1-3840`, `db-custom-2-7680`, `db-custom-4-15360` and `db-custom-8-30720`.
The numbers are our limits, not Google's sizes.
A data disk has a size from 10 GB up to `CLOUD_SQL_MAX_DISK_GB`.
A disk can only grow.

### Postgres versions

Versions 13 to 18 are served, as `POSTGRES_13` to `POSTGRES_18`.
Other Google versions are refused with "not built on one machine".

### Database flags

Only these flags can be set, and each one is checked:

- `max_connections`: 10 to 500.
- `work_mem`: 64 to 2097152 (KB).
- `log_min_duration_statement`: -1 and up.
- `log_statement`: `none`, `ddl`, `mod` or `all`.

Flags are passed to the server as start-up options, so a change restarts the container.

### Passwords and names

Names must be Postgres names, and a name that starts with `pg_` is refused.
Names and passwords reach the server as psycopg identifiers and literals, never as pasted text.
The root password is kept encrypted with `CLOUD_SECRET`.
A restore brings back the root password of the backup, because the dump holds it.

## Cloud SQL: what is refused

Each of these is refused with a sentence that names the feature.

- Replicas, failover, switchover and promotion.
- Clone and point-in-time restore.
- Export to and import from Cloud Storage.
- Running SQL through the API.
- Client certificates and our own certificate authority.
- Automatic backups, and a backup of another instance's data.
- Public addresses, regional availability, storage auto resize, and a data disk type.
- Customer keys, maintenance windows and disk shrinking.

A setting that this server keeps is shown back exactly as it was sent.
A setting that it cannot make true is refused, and never accepted and ignored.

## Memorystore: what is served

- Instances: create, get, list, update (with `updateMask`), delete.
- Engine versions `VALKEY_7_2` and `VALKEY_8_0`.
- Node types `SHARED_CORE_NANO`, `CUSTOM_MICRO`, `CUSTOM_MINI`, `STANDARD_SMALL` and `STANDARD_LARGE`, with our own limits.
- Engine configs `maxmemory-policy` and `maxclients`, each checked.
- Each change answers with an operation that is already done, and keeps it under its name.
- Operations: get and delete by name (`operations/operation-<32 hex digits>`), list with `pageSize` and `pageToken`, and cancel, which is refused because every kept operation is done.
- Locations: list and get, for the regions in `GOOGLE_SQL_LOCATIONS` (default `us-central1`). A create in another region is not found.
- A key with no SQL prefix gets nothing for these shared paths: the server asks the secrets code, as before.
- The operation's response is not kept; read the instance for it.

## Memorystore: what is refused

- Redis. Its fields (`redisVersion`, `tier`, `memorySizeGb`, and the rest) are refused by name.
- Cluster mode, more shards, replicas, IAM and token authorization, and transit encryption.
- Backups, exports, migrations, maintenance windows, token users and the certificate authority.

The locations and the list of operations share their paths with Secret Manager.
A key with a SQL prefix gets Memorystore's answer for them; any other key gets Secret Manager's.
Not confirmed: a Memorystore client that sends a Secret Manager-only token to these paths gets the secrets answer.

## Errors

Cloud SQL errors use Cloud SQL's shape: `error.code`, `error.message`, and `error.errors[]` with a `reason`.
Memorystore errors use Google's standard shape, with `error.status`.

## Containers

Each instance gets its own network, volumes, and a label that says it is ours.
Each container has a memory, CPU, process and disk limit.
Ports are bound on 127.0.0.1 only.
The driver never touches a container without our label.
The shared container driver is used through `api/app/cloud/sql/box.py`.

## Not confirmed

- The Cloud SQL operation type names for users, databases, backup deletion, start and stop. The discovery document lists only the instance types, so the names used here (`UPDATE`, `CREATE_USER`, `DELETE_BACKUP` and others) are our choice.
- A client that reads `connectSettings` gets no port. The instance's port is on this machine, and it is not in the reply. Clients that assume 5432 will not reach an instance on another port.
- The Memorystore REST paths come from the client package `google-cloud-memorystore` 0.5.9 (the file `rest_base.py`), because the discovery document for Memorystore is not public.
- The Memorystore discovery document is not public: its download was refused, so the client package was used instead.
- The Postgres image tags (`postgres:16`, and the others) float on minor versions. They are not pinned.
- The Valkey image tags (`valkey/valkey:8.0`, `valkey/valkey:7.2`) are not checked against Google's list of versions.
- `pg_dumpall --clean --if-exists` loaded with `psql -v ON_ERROR_STOP=1` into an empty server is not checked on a real server.
- Container-local commands (`pg_isready`, `psql`, `pg_dumpall`) rely on the image letting the local `postgres` user in without a password. This is not checked.
- A Redis client sends the same address as a Memorystore client. Only the Redis fields are refused; other Redis calls get Valkey answers. A client with a Redis-only token cannot be told apart here.
- The node type sizes and the flag ranges are our choices, not Google's.

## Checks

The tests are in `api/tests/cloud/test_sql_google_units.py` and `api/tests/cloud/test_sql_google_handlers.py`.
The live check is `api/tests/live/cloud_sql_google.py`, which uses the official clients.

Tested with the official clients on 2027-01-02: `google-api-python-client` 2.204.1, `google-auth` 2.63.7 and `google-cloud-memorystore` 0.5.9, on a throwaway server on 127.0.0.1.
All 22 checks passed: the Cloud SQL calls (insert, operation, get, list, user, database, connect settings, backup, tiers, flags, export refused, stop and start by a patch of the activation policy, delete) and the Memorystore calls (create, get, list, update, delete).
The instances ran as containers: `postgres:16` and `valkey/valkey:8.0`.
The script uses `POSTGRES_16`, not `POSTGRES_17`: `postgres:17` is 672 MB on disk, over the 400 MB limit, and `postgres:16` was already on the machine.
The Memorystore client sends `$alt` in its query, which the server accepts.
