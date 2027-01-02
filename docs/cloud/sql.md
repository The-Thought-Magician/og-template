# SQL services of the new cloud

This part answers the management calls of four clouds for databases and caches, on this machine.
An instance is a Postgres or Valkey container from the shared container driver.
The official client of each cloud works when only its address and its keys change.

## What is covered

- Amazon RDS (Postgres) and ElastiCache (Valkey): `docs/cloud/sql-amazon.md`.
- Google Cloud SQL (Postgres) and Memorystore (Valkey): `docs/cloud/sql-google.md`.
- Azure Database for PostgreSQL, Azure Cache for Redis and Azure Managed Redis: `docs/cloud/sql-azure.md`.
- Oracle Autonomous Database (Postgres) and OCI Cache (Valkey): `docs/cloud/sql-oracle.md`.

Each part's doc lists its calls, its refusals and its "Not confirmed" facts.
Where the join changed a part's behaviour, this file wins (see "Changes made at the join").

## What runs the instances

- Every instance is one container of the shared driver (`app/cloud/containers`).
- The driver refuses root, host folders and the Docker socket, and it checks every limit.
- Containers bind their ports on 127.0.0.1 only, and each carries the driver's label.
- Postgres runs as the image's own user (999), so the data volume is writable and root is not used.
- `CLOUD_RUN_CONTAINERS=false` is the default, so no container starts.
  Then every call that needs one is refused with a plain sentence.

## Where the code is

- `app/cloud/sql/__init__.py`: `claims`, `serve` and `settle_starting`.
- `app/cloud/sql/box.py`: the one door to the driver; it turns its refusals into the cloud's refusal.
- `app/cloud/sql/amazon*.py`, `google*.py`, `azure*.py`, `oracle*.py`: one group of files per cloud.
- `app/cloud/sql/tables_*.py`: the tables, on the app's `Base`. One migration creates them all.
- `app/cloud/sql/settings_*.py`: each part's settings, off or safe by default.

## Settings

Each part reads its own names. The names are in `app/cloud/sql/settings_*.py`, one class for each part, with the defaults.

- Amazon: `CLOUD_SQL_ENABLED` (false), `CLOUD_SQL_MAX_INSTANCES`, `CLOUD_SQL_SNAPSHOT_MAX_MB`, `CLOUD_SQL_PORT_FROM`, `CLOUD_SQL_PORT_TO`.
- Google: `GOOGLE_SQL_PORTS_FROM`, `GOOGLE_SQL_PORTS_TO`, `GOOGLE_SQL_MAX_DISK_GB`, `GOOGLE_SQL_MAX_INSTANCES`.
- Azure: `SQL_AZURE_ENABLED` (false), `SQL_AZURE_HOST`, `SQL_AZURE_PORT_FROM`, `SQL_AZURE_PORT_TO`, `SQL_AZURE_TOTAL_MEMORY_MB`, `SQL_AZURE_MAX_INSTANCES`, `SQL_AZURE_POSTGRES_IMAGE`, `SQL_AZURE_VALKEY_IMAGE`.
- Oracle: `ORACLE_SQL_ENABLED` (false), `ORACLE_SQL_POSTGRES_IMAGE`, `ORACLE_SQL_VALKEY_7_2_IMAGE`, `ORACLE_SQL_VALKEY_8_1_IMAGE`, `ORACLE_SQL_VALKEY_9_2_IMAGE`, `ORACLE_SQL_MAX_INSTANCES`, `ORACLE_SQL_MEMORY_PER_CPU_MB`, `ORACLE_SQL_PORT_FROM`, `ORACLE_SQL_PORT_TO`.
- Shared driver: `CLOUD_RUN_CONTAINERS`, `CONTAINER_PORT_MIN`, `CONTAINER_PORT_MAX` and the container totals (see `app/cloud/containers`).

The default host ports are 26000 to 26099 (Amazon), 26100 to 26199 (Google), 26200 to 26299 (Azure) and 26300 to 26399 (Oracle).
They are inside the driver's default range, 20000 to 29999, and they do not overlap.

## Keys and sign-in

- Every call is signed with the app's keys, as the other cloud parts are.
- A key may carry a SQL name prefix (`key add --cloud azure --sql app-`).
  With a prefix, the key sees and changes only names that start with it.
  An empty prefix lets the key use every name.
- Each part checks the sign-in before it reads or changes anything.

## What is refused, and why

- Snapshot files are kept only on this server, in the instance's own backup volume; a copy to another region or account is refused.
  The driver cannot copy a file out of a container, so a helper container copies a file between two volumes of this server, and nothing else.
- Cloud SQL clone, replicas, export to object storage and client certificates. Memorystore backups.
- Export to object storage (Azure's export to a storage container keeps the file here, see below) and Google's import.
- Exadata and dedicated infrastructure in Oracle. Storage resize and engine upgrades in Oracle.
- Any engine we do not have. The answer names the cloud's own error and a plain sentence.

## Changes made at the join

These change what the four part docs say.

- Host ports: the defaults moved into the driver's range and apart (see above).
  The Azure and Google defaults used to overlap, and the Amazon and Azure defaults were outside the driver's range.
- Names: container and volume names are at most 40 characters, the driver's limit.
  Each part uses 20 hex digits of the row's id, with a prefix.
- Google settings: renamed from `CLOUD_SQL_*` to `GOOGLE_SQL_*`, because the Amazon part already used `CLOUD_SQL_MAX_INSTANCES`.
- Postgres runs as user 999 without extra rights. The earlier plan gave it capabilities, which the driver does not allow.
- Valkey starts `valkey-server` directly. The earlier start script waited in a loop for a marker file, which a restore needed.
- SQL text for a password goes to psql as one argument (`-c`), not on stdin.
  A password in an argument is visible inside that container only, as a Valkey password is.
- Environment variables given to a command (such as `PGPASSWORD`) are passed as `env NAME=value` in front of the command.
- Capacity checks and the port pick take a transaction lock per part, so two parallel creates cannot pass the same count or port.
- Each part exposes `matches(raw_path, query, headers)` and `serve(http, request_id, sessions, settings)`, the same as the topic parts.
- One background step runs at start: the Google instances that were starting are looked at once.
  The other parts settle an instance when it is described, so no loop runs in the background.

## Not confirmed

- The real clouds' exact error codes, texts and password rules. Each part's doc marks the ones it guessed.
- The Memorystore locations and operations paths are shared with Secret Manager: a key with a SQL prefix gets the Memorystore answer, and any other key gets the secrets answer.
- The Google client passed on 2027-01-02 (see `sql-google.md`). The Azure Postgres steps did not run, because of the 1024 MB cap (see `sql-azure.md`).
- How long a start takes on the owner's machine: the Azure and Google checks wait a bounded time, then refuse.
- Postgres 16 accepts user 999 on a new volume: the Google and Oracle live runs started it. Postgres 17 and the Alpine tags are not checked.
- Each part's live check and its date are in its docs page (`sql-amazon.md`, `sql-google.md`, `sql-azure.md`, `sql-oracle.md`).
