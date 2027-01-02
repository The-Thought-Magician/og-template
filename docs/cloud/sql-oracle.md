# Oracle Cloud: Autonomous Database and OCI Cache

Our server answers the Autonomous Database and OCI Cache calls of the official OCI Python SDK.
Nothing here calls Oracle.
Read [the secrets service](secrets.md) first for setup and for the keys that all four clouds share.

## What works

- Autonomous Database: create, get, list (filters, sorting and paging), update, delete, start, stop, restart, and change compartment.
- Each database is one PostgreSQL container from the shared container driver.
- Backups of a database: create (a full one, or a long-term one with a retention period), get, list, update the retention of a long-term one, and delete.
- Restore a database in place, to the latest backup or to the newest backup at or before a time with a time zone.
- Each backup is a `pg_dump -Fc` file in the database's own backup volume, written and read by `pg_dump` and `pg_restore` in the container.
- OCI Cache clusters: create (also from a cache backup, with `backupId`), get, list, update, delete, change compartment, and list nodes.
- Cache backups: create (`sourceClusterId`), get, list and delete; each is the cluster's RDB file in its backup volume (`snap-<id>.rdb`).
- Each cluster is one Valkey container, for engine versions `VALKEY_7_2`, `VALKEY_8_1` and `VALKEY_9_2`.
- Cache users with PASSWORD hashes and ACL rules, switched ON or OFF, attached to and detached from a cluster.
- Config sets with three parameters (`maxmemory-policy`, `timeout`, `maxclients`), default config sets, and engine options.
- Work requests: each change writes one, already SUCCEEDED, and the answer names it in `opc-work-request-id`.

## Refused with Oracle's error

Each refusal has the code `MethodNotImplemented` (HTTP 501) and one plain sentence.
The route is listed, so the client gets an answer and not a missing address.

- Wallets, Oracle versions (`dbVersion`), character sets, software images, and Oracle-only features.
- Clones and refreshable clones of a database, and restores to an SCN.
- Backups to object storage (`backupDestinationDetails`).
- Data Guard, switchover, failover, and peers.
- Data Safe, Database Management, Operations Insights, vault keys, and SaaS admin users.
- Cache backup changes and exports to object storage, replicas, and an import from object storage.
- Redis engine versions `REDIS_7_0` and `V7_0_5`, and more than one node or shard.
- Changing the storage of a database, or the engine version of a cluster.
- Dedicated infrastructure (autonomous container databases, Exadata, VM clusters) is not routed, so it answers `NotFound`.

## Setup

Turn the part on and let it run containers, in the server's environment:

```bash
ORACLE_SQL_ENABLED=true
CLOUD_RUN_CONTAINERS=true
```

Without `CLOUD_RUN_CONTAINERS=true`, every call that needs a container is refused with `ServiceUnavailable`.

Make a key with the server running:

```bash
python -m app.cloud key add --cloud oracle --sql app-
```

`--sql app-` lets the key use only the names that start with `app-`.
An empty prefix lets it use every name, and a key with no prefix sees no names at all.
The output is shown once, with the config values and the private key.

Point the SDK at the server:

```python
import oci

config = oci.config.from_file("oci-config.ini", "DEFAULT")
database = oci.database.DatabaseClient(config, service_endpoint="http://127.0.0.1:8200")
cache = oci.redis.RedisClusterClient(config, service_endpoint="http://127.0.0.1:8200")
```

## Choices

- An Autonomous Database is a PostgreSQL container, because this server has no Oracle engine.
  Its `dbVersion` reads `PostgreSQL`, and the image tag in settings sets the real version.
- The admin password is 12 to 30 characters, with an upper-case letter, a lower-case letter and a digit.
  It may not contain `admin` or the database name.
  It is kept encrypted with `CLOUD_SECRET`, and it is passed to the container as an environment variable, so the owner can see it with `docker inspect`.
- One CPU is given `ORACLE_SQL_MEMORY_PER_CPU_MB` of memory (2048 by default), and the container limits in `app/cloud/containers` still apply.
- A backup file is kept only on this server's disk, and the backups of one database must fit in `ORACLE_SQL_BACKUP_MAX_MB` (2048 by default).
- Terminating a database deletes its backups, and no background loop expires a backup: a restore skips one past its retention.
- A restore runs `pg_restore --clean`, so a failed restore can leave the database partly changed.
- A resize removes the old container before the new one starts.
  If the new one is refused, the call is refused, but the old container is already gone, so the row and the container can disagree.
  Fixing that needs a rollback path, and it is not built yet.
- The port on 127.0.0.1 comes from the container port range, and each instance keeps its own.
  The database's `connectionStrings` carry the port.
  A cluster reports its port in `endpointPort`, which is our own field and not one of the cloud's.
- A cluster has one node in one shard.
  Its admin user makes the ACL and sets the parameters, and the default user is switched off.
  The ACL and the parameters live in memory, so a restart or resize sets them again.
- Each change locks its row, so two changes sent at once run one after the other.
- A list pages with a sealed token, and a token of another list is refused.
- An admin password is sent in the container's environment only: `REDISCLI_AUTH` for valkey-cli, and `PW`
  for the psql script `box.SET_PASSWORD_SCRIPT`. It is never a word of argv or of the SQL text.
- A database or cache whose new container does not start keeps its volume and is left in a failed state:
  `UNAVAILABLE` for an Autonomous Database and `FAILED` for a cache. The same change tries it again.
  The real cloud's state for this case is Not confirmed.

## Not confirmed

- The real cloud's codes and texts for the refusals and for `NotAuthorizedOrNotFound`, `IncorrectState`, `LimitExceeded` and `ServiceUnavailable`.
- The real cloud's password rules.
- Running `ALTER USER` through `psql -v` inside the container, and the local login it uses.
- The Valkey image tags for `7.2` and `9.2` (`8.1` ran on 2027-01-02, see Checks), and the PostgreSQL tag `16-alpine`, which was not pulled: it is 435 MB on disk.
- Whether a container started as uid 999 can set up its named volume, and whether `/backups` in a new backup volume is writable by that user (it may be root-owned, which would need a derived image).
- The real cloud's backup codes and texts, its default and maximum retention, and whether it keeps long-term backups after termination.
- Whether the real cloud accepts `retentionPeriodInDays` on a full backup (we refuse it there).
- Whether valkey-cli reads `REDISCLI_AUTH` together with `--user admin` as the cache expects, and whether a failed ACL command exits with a non-zero code.
- Whether `UNAVAILABLE` is the state the real cloud shows after a change that did not start.
- The shape of `defaultConfigurationDetails` values, such as `dataType` and `allowedValues`.
- Whether a cluster's port should be 6379 on the real cloud, while ours is from the range.

## Live check

Tested with the official client on 2027-01-02: `oci` 2.195.1, with `tests/live/cloud_sql_oracle.py`.
All 11 steps passed: the Autonomous Database (create, get, list, stop, start, update, delete) and the cache cluster (create, get, list nodes, delete).
The first run failed at create: the SDK sends `"source": "NONE"`, which means a new database, and the server refused it. It is now accepted; other sources are refused.
The check ran `postgres:16`, not the Alpine tag, which is 435 MB on disk, and it set `ORACLE_SQL_MEMORY_PER_CPU_MB=1024`, because the 2048 MB default is over the 1024 MB the owner allows for a check.
The cache ran `valkey/valkey:8.1-alpine`.
