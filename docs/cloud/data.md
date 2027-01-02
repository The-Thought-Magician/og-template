# Data services: DynamoDB, Firestore, Bigtable, Table Storage, Cosmos DB and Oracle NoSQL

The cloud server answers the data calls of four clouds in their own shapes, so that their official
clients work when only the address and the keys change.
Rows live in Postgres tables; conditions and transactions hold under parallel writers.
Everything here is off by default, except Amazon DynamoDB, which is on once a key may use a table.

Each cloud's own page has the calls, the refusals and the facts not confirmed:

- [Amazon DynamoDB and Streams](data-amazon.md)
- [Google Firestore and Bigtable](data-google.md)
- [Azure Table Storage and Cosmos DB for NoSQL](data-azure.md)
- [Oracle NoSQL](data-oracle.md)

## How a call is routed

`app/cloud/data/__init__.py` holds the parts `amazon`, `google`, `azure` and `oracle`.
Each part has `matches(raw_path, query, headers)`, so the first part whose `matches` is true
answers the call.
The matches are exact: DynamoDB needs the `X-Amz-Target` prefix, Firestore and Bigtable need their
paths, Cosmos needs the `type=` authorization form with a date or version header, Table Storage
needs the `DataServiceVersion` header and a table-shaped path, and Oracle needs the `/20190828/`
path or the Borneo path.

The server calls `claims` from its dispatch and `serve` to answer.
`sweep` is the one background step; only Amazon has work for it (TTL expiry, point-in-time
history, stream and idempotency-token trimming).

Every call runs in one database transaction.
A refusal is returned in the cloud's own error shape with a plain sentence.
An unexpected error is logged by its type only and answered with the cloud's internal-error shape.

## Keys and what they may use

A key may be limited by a name prefix, set with a command-line option:

| Cloud | Option | Stored as |
| --- | --- | --- |
| Amazon DynamoDB | `--dynamodb PREFIX` | `CloudKey.table_prefix` |
| Google Firestore | `--firestore PREFIX` | key settings `firestore` |
| Google Bigtable | `--bigtable PREFIX` | key settings `bigtable` |
| Azure Table Storage | `--tables PREFIX` | key settings `tables` |
| Azure Cosmos DB | `--cosmos PREFIX` | a master key `cosmos-<name>` with settings `databases` |
| Oracle NoSQL | `--nosql PREFIX` | key settings `table_prefix` |

A key with no prefix for its cloud sees and changes nothing of that cloud.
A Google key with no prefix setting may use every name, because Google's own keys work that way.
Every name a call names is checked against the key's prefix before any row is read or written.
Lists show only the names the key may use.

## Settings

Each part has its own settings file, read from the environment.
Each name is its upper-case form.

- `settings_amazon.py` (prefix `DYNAMO_`): `DYNAMO_MAX_TABLES` (2500), `DYNAMO_STREAM_HOURS` (24),
  `DYNAMO_HISTORY_DAYS` (35, at most 35), `DYNAMO_TTL_BATCH` (500), `DYNAMO_TOKEN_MINUTES` (10).
- `settings_google.py`: `GOOGLE_DATA_ENABLED` (false), `GOOGLE_DATA_SCAN_LIMIT` (100000 rows or
  documents one call may read), `GOOGLE_DATA_TIME_LIMIT` (10 seconds).
- `settings_azure.py`: `AZURE_TABLES_ENABLED` (false), `AZURE_COSMOS_ENABLED` (false),
  `AZURE_DATA_SCAN_ROWS` (10000), `AZURE_DATA_QUERY_SECONDS` (10), `AZURE_COSMOS_ITEM_BYTES`
  (2 MB), `AZURE_COSMOS_SQL_BYTES` (256 KB).
- `settings_oracle.py`: `ORACLE_NOSQL_ENABLED` (false), `ORACLE_NOSQL_MAX_TABLES` (100),
  `ORACLE_NOSQL_QUERY_ROWS` (10000), `ORACLE_NOSQL_QUERY_SECONDS` (5),
  `ORACLE_NOSQL_QUERY_BYTES` (16 MB), `ORACLE_NOSQL_PAGE_LIMIT` (1000).

The Google and Azure settings are read each time a call needs them, so a change needs no restart.
The Amazon settings are read once and kept.

## Tables

`tables_amazon.py`, `tables_azure.py`, `tables_google.py` and `tables_oracle.py` hold the rows,
all on the shared `Base`.
One migration, `api/migrations/versions/e1b7c30a95d2_data_tables.py`, creates them all and adds
`cloud_keys.table_prefix`.
It revises `d93a5e7c1b48`, the Cloud Monitor migration.

Three orders matter, and the columns are stored so that Postgres keeps them:

- DynamoDB sort keys are kept as text in `C` collation, plus typed columns for numbers and bytes.
- Table Storage `PartitionKey` and `RowKey` are `C` collation, because the service orders them by
  bytes.
- Oracle rows are one JSON value keyed by canonical text, and the etag is the row version.

## Not built

These calls are refused by name, with a sentence.
Each cloud page lists the full refusals.

- Firestore admin (indexes, databases, backups, import and export), and Firestore Listen and
  ExecutePipeline.
- Bigtable change streams, IAM, views, snapshots, backups, schema bundles, SQL, aggregate cells,
  undelete and autoscaling.
- Table Storage SAS tokens.
- The Borneo protocol of Oracle NoSQL, at `/V2/nosql/data`; it answers 501.

## Tests

- `tests/cloud/test_data_*.py`: pure unit tests, with no database.
  `test_data_join.py` covers the claims of each cloud, the Google settings and scope, the Table
  key order and the Cosmos key name.
- `tests/live/cloud_data_*.py`: the official clients against a running server, with a database.
  The Amazon one passed on 2027-01-02 (see [data-amazon.md](data-amazon.md)); the others are not tested live.

## Not confirmed

- The per-cloud pages list what was not confirmed against the official documents.
- No real cloud was called.
