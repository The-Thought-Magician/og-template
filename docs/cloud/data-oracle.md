# Oracle NoSQL tables

Our server answers the JSON API of Oracle NoSQL Database (`/20190828`) in the shapes of the cloud's
official Python SDK (`oci.nosql.NosqlClient`).
Nothing here calls Oracle.

## Off by default

Set `ORACLE_NOSQL_ENABLED=true` to turn it on.
Until then every call is refused with a plain sentence.

## What works

- Tables from their DDL: `CREATE TABLE` with scalar, ARRAY, MAP, ENUM, RECORD, TIMESTAMP and BINARY types, and a primary key with a shard key.
- `ALTER TABLE` to add or drop a non-key column, and to set the time to live.
- Get, list (with a name pattern and pages), update, delete and change the compartment of a table.
- Indexes: create, get, list and delete. They are kept as metadata; queries scan the primary key, so results do not depend on them.
- Rows: put with `IF_ABSENT` or `IF_PRESENT`, get, and delete, with `if-match` on the row's version.
- Queries: `SELECT` with `WHERE` (AND, OR, NOT, comparisons, IN, IS NULL), `ORDER BY` on a prefix of the primary key, and `LIMIT`.
  Pages come with an `opc-next-page` token sealed with the server secret.
- Prepare and summarize of a statement.
- Work requests: each table change is recorded and finished at once.
- Configuration: the multi-tenancy environment.

## Limits on one machine

- A table key may use only tables whose name starts with the key's table prefix (`--nosql PREFIX`, which stores `table_prefix` in the key settings).
- Writes lock the table's row, so parallel writers to one table run one after the other.
- A query stops after `ORACLE_NOSQL_QUERY_ROWS` rows, `ORACLE_NOSQL_QUERY_SECONDS` seconds or `ORACLE_NOSQL_QUERY_BYTES` bytes.
- The number of tables is capped by `ORACLE_NOSQL_MAX_TABLES`.

## Refused with a plain sentence

- Replicas in other regions, and the cloud's key service for encryption (one machine).
- The hosted environment.
- `isExactMatch` on a row write; use `if-match`.
- Identity columns and `identityCacheSize`.
- Auto-reclaim of tables.
- `OFFSET`, and `ORDER BY` in descending order.
- Dropping a primary key column.
- Borneo system requests (op codes 23 and 24), the old V2 scans and DDL ops (16 to 22, 17), and replica operations (33 to 35): one machine cannot run them, and the answer is error 21 with a sentence.
- A time to live in hours (`tt` of `N HOURS`): the row time to live is in days here, so hours are refused with error 21.
- `updateTtl` on its own (`ut`), and `isExactMatch` in the binary protocol (`ec`): error 21.

## Stored, not enforced

- `tableLimits` (read units, write units, storage and capacity mode) are kept and shown.
  This server does not throttle, so they do not stop a write.

## The Borneo client (NSON)

- The Borneo client (borneo 5.6.1, the official Python SDK) talks to `/V2/nosql/data` with NSON, a binary format, under the same OCI signature as the JSON API.
  The code is `oracle_nson.py` (the format), `oracle_borneo.py` (the envelope and the op codes), `oracle_borneo_rows.py`, `oracle_borneo_query.py`, `oracle_borneo_tables.py` and `oracle_borneo_values.py`.
- The format is read from borneo's source: `borneo/nson.py` (maps, arrays, the request shapes), `serdeutil.py` (type codes, error codes, lengths), `common.py` (the sorted packed integers and the byte streams) and `nson_protocol.py` (the field names).
  The wheel is `borneo-5.6.1-py3-none-any.whl` from PyPI, and the lines cited are in the files above.
- A request is a serial version (a 2-byte big-endian short, 4), then one NSON map with `h` (the header: version 4, op code `o`, table name `n`, timeout `t`) and `p` (the payload).
- A reply is HTTP 200 with one NSON map.
  A refusal is the map `{e: code, x: sentence}` with the client's error number, because the client reads the number from the map and not from the HTTP status.
- Each operation runs in a savepoint, so a refused call undoes only its own writes.
- Ops built: get, put (plain, `IF_ABSENT`, `IF_PRESENT`, `IF_VERSION`), delete (plain and `IF_VERSION`), write multiple (all or nothing, or an operation marked to abort the batch), multi-delete (a shard-key prefix and a range on the next key column, in batches of rows with a continuation token), query and prepare (a prepared statement is the text with a keyed tag, so a forged one is refused), get table, get indexes, list tables (by start index), and the table request (one DDL statement).
- The client's write batch sends a put with its op code (3 to 6) and a delete with 0 or 1, and its abort flag in `a`.
- Units are counted per call that reads or writes a row, one unit each, not per kilobyte, so the kilobyte counts repeat the units.
- Table usage answers the table's name with no records, as the JSON API does, because the cloud's meter rules are not confirmed.
- The namespace (`x-nosql-default-ns`) is ignored, and the compartment comes from `x-nosql-compartment-id`.
- Not built: the replica and key services, usage metering, and the scan ops.
- `tests/cloud/test_data_oracle_nson.py` checks the format, and `tests/cloud/test_data_oracle_borneo.py` checks each op and refusal through the HTTP door with two writers at once.
- `tests/live/cloud_data_oracle.py` runs the official SDK against a running server.
  It passed with the official client (borneo 5.6.1) on 2027-01-02.

## Not built yet

- Usage metering and the replica and key services.
- Scans of the old protocol (ops 16 and 17).
- The result schema of a query (`gs` on prepare).

## Not confirmed

- The `keyId` format and how the cloud's signature check reads the date header.
- HTTP status codes and error names for most refusals: the codes here (`NotAuthorizedOrNotFound`, `TableExists`, `PreconditionFailed`, `IndexNotFound`) follow the cloud's usual names, and are not checked against its error list.
- Whether a table call returns a work request header, and its name (`opc-work-request-id` is used here).
- Case of table names: they are lower-cased here.
- Whether a row takes its table's default time to live, and the unit of a row's `ttl` (days here).
- The names of query variables (`$name` and `name` are both accepted).
- Numeric limits: row size, key size, page size and query size.
- Whether a deleted table's work request is kept, and for how long.
- Whether the Borneo client's request signature covers `content-type: application/octet-stream` as the JSON calls' does (the check in `auth.oracle_caller` is the same for both).
- Whether the cloud answers a prepared statement with a query plan the client needs (`is simple query`); this machine sends none.
- The row's `ct`, `md` and `em` times are the last write time, since no creation time is kept.
- Whether the table's `primary` list in the schema holds the shard key columns first, which multi-delete assumes.
- The path form of an index key in a get-indexes reply (`columnName` and `jsonPath` joined with nothing).
- The cloud's limit on a write batch (50 here) and on a multi-delete batch (2,000 rows read, 1,000 deleted per call here).
- The direction of the list-tables index (`li` is the last index returned) and its behaviour at the end of the list.
- The `ttl` text for a row (`N DAYS`) and whether `0 DAYS` means no expiry.
