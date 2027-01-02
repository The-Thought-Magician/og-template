# Amazon DynamoDB and DynamoDB Streams on our server

This part lets the official AWS Python client (boto3) talk to our own server, with only the
address and the keys changed.
It follows the botocore model, version 2012-08-10.
Nothing here was run against a real AWS account, and no real AWS API was called.

## What it is

- The calls are JSON posts to `/`, with `X-Amz-Target: DynamoDB_20120810.<Operation>`.
- Streams use `DynamoDBStreams_20120810.<Operation>` on the same address.
- Every call is checked with Signature Version 4 for the service `dynamodb`.
- A key may use only the tables whose names start with its table prefix.
  A key made without a prefix uses no table.
- Each call runs in one database transaction.
  A refused call is undone as a whole.

## Operations built

- Items: GetItem, PutItem, UpdateItem, DeleteItem, Query, Scan, BatchGetItem, BatchWriteItem.
- Transactions: TransactGetItems and TransactWriteItems, with ClientRequestToken.
- PartiQL: ExecuteStatement, BatchExecuteStatement, ExecuteTransaction, for the subset below.
- Tables: CreateTable, DescribeTable, UpdateTable, DeleteTable, ListTables, with global and local indexes.
- Table settings: DescribeTimeToLive and UpdateTimeToLive, DescribeContinuousBackups and UpdateContinuousBackups.
- Tags and policies: TagResource, UntagResource, ListTagsOfResource, and the three resource policy calls.
- Backups: CreateBackup, DescribeBackup, DeleteBackup, ListBackups, RestoreTableFromBackup, RestoreTableToPointInTime.
- Streams: ListStreams, DescribeStream, GetShardIterator, GetRecords.
- Account: DescribeLimits and DescribeEndpoints.
- Read-only answers that show nothing exists: DescribeExport, ListExports, DescribeImport, ListImports,
  DescribeBulkOperation, CancelBulkOperation, ListBulkOperations, DescribeGlobalTable,
  DescribeGlobalTableSettings, ListGlobalTables, DescribeContributorInsights, ListContributorInsights,
  DescribeTableReplicaAutoScaling, DescribeKinesisStreamingDestination.

## Expressions

- Condition, filter, key condition, projection and update expressions are read into a tree by a parser.
- They are never run as code or as SQL.
- Names start with `#` and values with `:`; an unknown name, and an unused one, is refused.
- Expressions are at most 4 KB, with at most 300 operators and functions.
- The legacy forms (Expected, KeyConditions, QueryFilter, ScanFilter, AttributeUpdates) are read into the same trees.

## Storage

- Items are rows of `dynamo_items`, keyed by the text of the partition key and the sort key.
- The sort key is also kept in typed columns (text in C collation, numeric, bytes), so Postgres orders rows as DynamoDB does.
- A write locks its item's row before it checks a condition, so parallel writers of one key run one after the other.
- Index rows (global and local) are kept in `dynamo_index_items`, and a new global index is filled at once.
- Point-in-time history keeps the image before each change, for the recovery period.
- Stream records are rows with sequence numbers taken from their ids.

## PartiQL subset

- `SELECT * | attr, ... FROM "table" [WHERE attr op value AND ...]`
- `INSERT INTO "table" VALUE {'attr': value, ...}`
- `UPDATE "table" SET attr = value, ... [REMOVE attr, ...] WHERE key = value AND ...`
- `DELETE FROM "table" WHERE key = value AND ...`
- UPDATE and DELETE need the full key in WHERE.
- Any other statement is refused with a plain sentence.

## Refused, with the reason

These calls are refused with `ValidationException` (status 400) and one sentence:

- Bulk loads (StartBulkPutItems): they need Amazon S3 buckets.
- Exports and imports to a folder work only with `DYNAMO_EXPORT_DIR` set; without it they are refused with a sentence that names the folder.
- Kinesis streaming destinations: they need Kinesis Data Streams.
- Global tables and replicas: they need several AWS Regions.
- Vector indexes and SearchVectors: not built.
- Warm throughput on an index: it reserves capacity, which one machine does not reserve.
- Keys in AWS KMS: use AES256.
- Contributor Insights changes: they need CloudWatch metrics.
- AWS Backup: it needs the AWS Backup service.

## Settings

Read from the environment, each with a safe default (`api/app/cloud/data/settings_amazon.py`):

- `DYNAMO_MAX_TABLES`: tables a server may hold, default 2500.
- `DYNAMO_STREAM_HOURS`: hours a stream keeps its records, default 24.
- `DYNAMO_HISTORY_DAYS`: days of point-in-time history, default 35 (the most allowed).
- `DYNAMO_TTL_BATCH`: items a TTL round deletes per table, default 500.
- `DYNAMO_TOKEN_MINUTES`: minutes an idempotency token is kept, default 10.
- `DYNAMO_EXPORT_DIR`: the folder exports and imports use, one folder per bucket name; empty by default, which refuses them.
- `DYNAMO_FILE_MAX_ITEMS`: items one export or one import may hold, default 100000.
- `DYNAMO_FILE_MAX_BYTES`: bytes of one file read or written, uncompressed, default 64 MiB.

## Exports and imports

Files live in `DYNAMO_EXPORT_DIR/<S3Bucket>/<S3Prefix>/AWSDynamoDB/<export id>/`, as DynamoDB lays them out: `data/00000000.json.gz` holds one `{"Item": ...}` JSON object per line, and `manifest-summary.json` says what it holds.

- ExportTableToPointInTime writes the table's items, or the items at `ExportTime` within the point-in-time history; each export is COMPLETED or FAILED in the call, never IN_PROGRESS.
- Bucket names must be S3 bucket names; each prefix part is a plain name, so no call can leave the folder.
- `ClientToken` gives the same export again for the same table.
- ImportTable reads DYNAMODB_JSON with `InputCompressionType` GZIP or NONE, creates the table from `TableCreationParameters`, and loads every item in the same transaction; a key held twice is refused.
- Refused: ION and CSV formats, ZSTD compression, incremental exports, filters, KMS and AES256 encryption of the files, and any export or import past the item limit.
- A backup, and a point-in-time read of a table, copy its items in one transaction, so a table past `DYNAMO_FILE_MAX_ITEMS` is refused with LimitExceededException rather than copied in part. The same limit applies to the history a point-in-time read compares.
- DescribeExport, ListExports, DescribeImport and ListImports read the rows this server keeps; a key sees only the tables its prefix allows.

## Limits enforced

- Item size 400 KB; partition key 2048 bytes; sort key 1024 bytes.
- Expression 4 KB; 300 operators and functions.
- BatchGetItem 100 keys; BatchWriteItem 25 requests.
- Transactions 100 items and 4 MB.
- Query and Scan read at most 1 MB per call, and stop at `Limit` items.
- A parallel Scan's segment is decided by Postgres's `hashtext` of the partition key.

## Not built, and how it differs

- Throughput is not enforced: no ProvisionedThroughputExceededException.
- Warm throughput on a table is kept and shown as a setting (`ReadUnitsPerSecond`, `WriteUnitsPerSecond`, and `Status` ACTIVE), as on-demand throughput is; no capacity is reserved.
- Consistent reads return the committed data; the distinction is not modelled.
- ItemCollectionMetrics are not returned.
- Scan on a base table walks the key space in key order, not in DynamoDB's hash order.
- PartiQL covers the subset above.
- Stream sequence numbers are the row ids, zero-padded to 21 digits.
- A stream has one shard, and it is never split.
- Tables do not restore their streams.
- Encryption with AES256 is recorded but not applied to the data at rest.

## Not confirmed

- The field names of the export and import descriptions were written from DynamoDB's documented shapes; the botocore model was not fetched.

- The HTTP status of TransactionCanceledException, TransactionConflictException and TransactionInProgressException.
  The server answers 400 for the first and for IdempotentParameterMismatch.
- The message of a canceled transaction, and which reason codes it lists.
- The capacity unit rules: 4 KB per read unit (half for eventually consistent), and 1 KB per write unit.
- The item size counting for numbers and containers, beyond the rule as we know it.
- The account and table capacity limits in DescribeLimits, and the table and index limits (20 global, 5 local).
- The reserved word list: our parser does not refuse a bare reserved word.
- The stream retention of 24 hours, and the iterator lifetime (our tokens last an hour).
- The `x-amz-crc32` check of the Python client, which the server sends.
- The answer of `<>` between values of two kinds (we answer true).
- The exact error names for the policy revision mismatch and the ExpectedRevisionId case.
- The minimum of each warm throughput count: the shape gives a long, and we ask for at least 1.
- The status of a warm throughput change: we answer ACTIVE at once, with no UPDATING step.

## Tests and the live check

- The unit tests are `api/tests/cloud/test_data_amazon_*.py`.
- The live check with the official client is `api/tests/live/cloud_data_amazon.py`.
- The live check passed with the official client (boto3 1.45.11) on 2027-01-02: 8 of 8 checks, against our server on localhost.
