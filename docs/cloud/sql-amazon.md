# Amazon RDS and ElastiCache on this server

This server answers the management calls of Amazon RDS and ElastiCache.
The official AWS SDK for Python (boto3) works against it when you change the address and the keys.
Nothing here starts a database or a cache unless the owner turns containers on.

## What runs

- RDS runs Postgres (versions 16 and 17) in one container per instance.
- ElastiCache runs Valkey (versions 8.0 and 8.1) in one container per cluster.
- Each instance has its own volume, so a stop keeps its data.
- Every address is `127.0.0.1`, on a port from the configured range.

## Turning it on

- Set `CLOUD_SQL_ENABLED=true` and `CLOUD_RUN_CONTAINERS=true`.
- Both are off by default.
- With either off, each call that needs a container is refused with a plain sentence.
- Parameter groups, tags, and the reading calls work with containers off.

## Settings

| Name | Default | What it does |
| --- | --- | --- |
| `CLOUD_SQL_ENABLED` | false | Turns the database and cache calls on. |
| `CLOUD_SQL_MAX_INSTANCES` | 4 | The most instances and clusters together. |
| `CLOUD_SQL_SNAPSHOT_MAX_MB` | 256 | The largest snapshot the database keeps. |
| `CLOUD_SQL_PORT_FROM` | 55432 | The first host port an instance may use. |
| `CLOUD_SQL_PORT_TO` | 55499 | The last host port an instance may use. |

The code is in `app/cloud/sql/settings_sql_amazon.py`, which `app/cloud/sql/amazon_common.py` reads.

## Keys

- A key sees and changes only the names that start with its SQL prefix.
- Make a key with `--sql PREFIX`.
- A key with no prefix can see nothing and create nothing.
- For another key's name the answer is the same as for a name that does not exist.

## Calls that run

RDS: CreateDBInstance, DescribeDBInstances, DeleteDBInstance, ModifyDBInstance, StartDBInstance, StopDBInstance, RebootDBInstance, RestoreDBInstanceFromDBSnapshot, CreateDBSnapshot, DescribeDBSnapshots, DeleteDBSnapshot, CreateDBParameterGroup, DescribeDBParameterGroups, DescribeDBParameters, ModifyDBParameterGroup, ResetDBParameterGroup, DeleteDBParameterGroup, DescribeDBEngineVersions, AddTagsToResource, RemoveTagsFromResource, ListTagsForResource.

ElastiCache: CreateCacheCluster, DescribeCacheClusters, DeleteCacheCluster, ModifyCacheCluster, RebootCacheCluster, CreateSnapshot, DescribeSnapshots, DeleteSnapshot, CreateCacheParameterGroup, DescribeCacheParameterGroups, DescribeCacheParameters, ModifyCacheParameterGroup, ResetCacheParameterGroup, DeleteCacheParameterGroup, DescribeCacheEngineVersions, AddTagsToResource, RemoveTagsFromResource, ListTagsForResource.

## What is refused, and why

- Every other action in the models is refused with `UnsupportedOperation` and its reason.
- An option this server cannot make true is refused, never ignored.
- Multi-AZ, public access, subnets, security groups, encryption, automatic backups, maintenance windows, replicas, clusters, replication groups, and Outposts are not run.
- Redis, MySQL, and every other engine are refused with `InvalidParameterValue`.
- Postgres storage must be from 20 to 1024 gigabytes.

## Differences from Amazon

- An instance is one container, so it is less separate than a real database server.
- A parameter group takes effect when the instance next starts.
- Asking for an `immediate` apply on a parameter group is refused.
- A modify without ApplyImmediately is applied at once, because there is no maintenance window.
- The master password and the cache token are stored encrypted with CLOUD_SECRET.
- The cache token is kept in the container's environment (`VALKEY_PASSWORD`, `REDISCLI_AUTH`), not in its command; Docker keeps that environment, as it keeps the Postgres password.
- A cache's snapshot is its RDB file: `SAVE` runs in the cache, then a helper container copies `dump.rdb` into the backup volume as `snap-<id>.rdb`; a cache from a snapshot gets that file copied into its new data volume before it starts.
- A start whose container is not running is set to `failed`, and a start that never answers stays pending until the next describe.
- A Postgres snapshot is a `pg_dump -Fc` file in the instance's backup volume (`<volume>-bk`, mounted at `/backups`), made inside its container.
- A restore runs `pg_restore` in the new instance, which mounts the source's backup volume at `/restore`; it runs once, when the engine first answers.
- A snapshot over `CLOUD_SQL_SNAPSHOT_MAX_MB` in total for its backup volume is refused and its file removed.
- Deleting a snapshot removes its file with a short container of the same image, then removes the backup volume once no snapshot is in it and its instance is gone.
- Not confirmed: a named volume at `/backups` is root-owned unless the image has that folder owned by uid 999; the official Postgres image may need a small derived image. The live script decides.
- Not confirmed: that valkey-cli reads `REDISCLI_AUTH` as the official client does, and that `SAVE` answers `OK`; the live script decides.
- Not confirmed: the cloud's own error for a snapshot that is too big; we use `SnapshotQuotaExceeded`.
- A restore keeps the source's master user and password.
- The volume's size is not capped by the requested storage size; the driver's disk limit applies.

## Not written yet

- ElastiCache users and user groups (CreateUser, DescribeUsers, CreateUserGroup and the rest) are not run.
- Their calls are refused with the cloud's own error name.

## Passwords and failed instances

- A master password is sent in the container's environment only (`PW`, `ROLE`, `DB`), through `box.SET_PASSWORD_SCRIPT`.
- An instance whose new container, or whose restore, does not start is `failed` and keeps its data volume.
  A later ModifyDBInstance or ModifyCacheCluster with the same change tries it again, and a delete removes it.
- Which failed state the real cloud shows, and whether it keeps the data, is Not confirmed.

## Not confirmed

- The status words of instances and clusters are from the AWS guides and were not checked against them.
- The error names InsufficientDBInstanceCapacity and InsufficientCacheClusterCapacity were not found in the models.
- Whether `valkey-cli` reads its password from the environment was not checked. The Amazon live script starts no container, so this stays open.
- Whether `pg_dump` and `pg_restore` connect without a password through the local socket in the official image was not checked.

## Live check

- Tested with the official client on 2027-01-02: `boto3` 1.45.11, with `tests/live/cloud_sql_amazon.py`.
  All 6 checks passed: the RDS parameter group (made, read, settings, tags), MySQL refused, the Valkey parameter group, and the cleanup.
  The script starts no database or cache, so the container paths are not covered by it.
