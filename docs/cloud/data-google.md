# Google Cloud data: Firestore and Bigtable on our own server

Status: the Firestore and Bigtable clients pass live over gRPC; the combined script does not (see below).
The tests are in `api/tests/cloud/test_data_google*.py`, and the live script is `api/tests/live/cloud_data_google.py`.

Tested with the official clients over gRPC: google-cloud-firestore 2.34.3 and google-cloud-bigtable 2.52.0 on 2027-01-02, passed (`cloud_data_firestore_grpc.py`, `cloud_data_bigtable_grpc.py`). `cloud_data_google.py` passed the same day, with a SQL read of an aggregate family and of a logical view.
Google's reference says ExecuteQuery always streams the metadata first, but the client 2.52.0 refuses it after PrepareQuery, so a prepared query is answered without it.
Statements about how Google behaves come from reading the sources listed under "Sources".

## What this serves

Our server answers the calls of Firestore (native mode, v1, with admin) and Bigtable (data v2 and admin v2) with the same shapes as Google's.
The rows are in our Postgres.
The official Python clients speak gRPC, so they reach us through the gRPC server, which another piece writes.
The REST router in `api/app/cloud/data/google.py` serves the same calls over JSON, and the gRPC server calls the same handlers.

The code is in `api/app/cloud/data/`:

- `google.py`: the REST router, the sign-in, the answer, the error body, and the background `sweep`.
- `google_firestore.py`: the Firestore method table; `unary` for the one-answer calls.
- `google_documents.py`, `google_query.py`, `google_txn.py`, `google_filter.py`, `google_values.py`, `google_names.py`, `google_transforms.py`: Firestore documents, queries, transactions, values and names.
- `google_listen.py`: the Listen stream (watched documents and queries).
- `google_write.py`: the Write stream, one commit per request.
- `google_pipeline.py`, `google_pipeline_fn.py`, `google_pipeline_more.py`, `google_pipeline_base.py`, `google_pipeline_agg.py`: ExecutePipeline, its stages, expressions and aggregates.
- `google_fs_admin.py`, `google_fs_indexes.py`: Firestore admin: databases, operations, composite indexes, field settings (indexing and TTL), the TTL sweep.
- `google_fs_backup.py`, `google_fs_clone.py`, `tables_firestore.py`, `settings_firestore.py`: Firestore backup schedules, backups (kept in our own tables), clone and restore, and their settings.
- `google_pipeline_stages.py`, `google_pipeline_extra.py`, `google_pipeline_vec.py`: the pipeline stages added last (sample, let, unnest, find_nearest, union, subcollection, delete, update, literals), the scalar functions (maps, arrays, strings and regular expressions, timestamps, rand) and the vector functions.
- `google_bigtable.py`: the Bigtable method table.
- `google_bt_data.py`, `google_bt_filters.py`, `google_bt_cells.py`: Bigtable reads, writes and filters.
- `google_bt_admin.py`, `google_bt_clusters.py`: Bigtable instances, clusters, app profiles and tables.
- `google_bt_copies.py`: snapshots, backups, restores and their sweep.
- `google_bt_views.py`: authorized views, their reads, and schema bundles.
- `google_bt_agg.py`: aggregate column families (Sum, Max, Min over Int64) and the AddToCell and MergeToCell rules; `google_bt_cells.py` applies them.
- `google_sql_parse.py`, `google_sql_eval.py`, `google_sql_wire.py`: the SQL subset (a parser to a tree with limits), its three-valued evaluator, and the proto batches with CRC32C.
- `google_bt_sql.py`: PrepareQuery and ExecuteQuery, the source lookup and the prefix checks of a query.
- `google_bt_logical.py`: logical views (create, get, list, update, delete).
- `google_bt_iam.py`: access policies and hot tablets.
- The gRPC tables are `google_tables_firestore*.py` (see `docs/cloud/data-firestore-grpc.md`) and `google_tables_bigtable*.py` (see `docs/cloud/data-bigtable-grpc.md`): the services, messages and enums with their field numbers, read from the .proto files.

## Switched off by default

Every call is refused with status 503 until `GOOGLE_DATA_ENABLED=true`.
The backup calls (schedules, backups, clone and restore) are refused with status 503 until `FIRESTORE_BACKUPS_ENABLED=true`.
`FIRESTORE_BACKUP_DOCUMENT_LIMIT` (100000 by default) is the most documents one backup copies; a bigger database is skipped, and the skip goes to the log.
The limits are `GOOGLE_DATA_SCAN_LIMIT` (documents or rows one call may read, 100000 by default) and `GOOGLE_DATA_TIME_LIMIT` (seconds, 10 by default).

## Pointing a client at us

- Firestore: `firestore.Client(project=P, credentials=C, client_options={"api_endpoint": HOST}, database="(default)")`, where `C` is a token of ours.
- Bigtable: `bigtable.Client(project=P, admin=True, credentials=C, client_options={"api_endpoint": HOST})`.
- Only the address and the keys change.
- The gRPC server uses TLS (the certificate of `CLOUD_TLS_CERT`), so the clients need our root certificate.
- The emulator path is not used: its literal `Bearer owner` is not accepted, because it would let anyone in.
- Sign-in: the token is checked by `auth.google_caller` with the audience `firestore`, `bigtable` or `bigtableadmin`.
- A key may have prefixes: `--firestore PREFIX` for the database IDs and `--bigtable PREFIX` for instance, table and view names; a name outside the prefix is refused with PERMISSION_DENIED.

## Firestore calls served

Documents (REST form, and the gRPC name):

- GetDocument, ListDocuments (ordering and showing missing documents are refused), CreateDocument, UpdateDocument (update mask, preconditions), DeleteDocument (preconditions).
- BatchGetDocuments (answers in the order of the names), BatchWrite (each write in a savepoint, so one failure does not undo the others), Commit (all writes or none).
- BeginTransaction and Rollback: a read-write transaction keeps the update time of every document it read, and its Commit refuses with ABORTED when one has changed; a lock per document name serializes parallel writers.
- Write (gRPC stream): the handshake answer first, then one commit per request that has writes; each commit takes its locks, so two streams on one document take turns.
- Listen (gRPC stream): targets are documents or queries; the first answer for a target is ADD, then the documents, then CURRENT; later polls send the changes (DocumentChange, DocumentRemove when a document leaves a query, DocumentDelete when it is deleted); RemoveTarget and `once` targets are answered; a resume token resets the target and sends a fresh snapshot.
- RunQuery (where with all operators, order, cursors, offset, limit, projection, nearest-vector search), RunAggregationQuery (count, sum, avg), PartitionQuery, ListCollectionIds.
- ExecutePipeline: a source (database, collection, collection group, documents or literals), then the stages where, sort, select, add_fields, remove_fields, limit, offset, aggregate (with groups), distinct, replace_with, sample, let (variables), unnest, find_nearest (nearest vectors, by euclidean, cosine or dot product), union (of two pipelines), subcollection, delete and update; the expressions are the functions in `google_pipeline_fn.py`, `google_pipeline_more.py`, `google_pipeline_extra.py` and `google_pipeline_vec.py`.
- Pipelines in a transaction: `transaction` or `newTransaction` (read-only unless read-write is asked) run the reads into the transaction, and the answer carries the new transaction's ID. A pipeline with delete or update needs a read-write transaction with `autoCommitTransaction` set: its reads are checked at that point, and its writes are applied together, or not at all. Without those it is refused with INVALID_ARGUMENT.
- Transforms: increment, maximum, minimum, append and remove array elements, and the server time.

Firestore admin (REST form):

- Databases: create (the location is required; Datastore mode and the Enterprise edition are refused), get, list, update (delete protection, point-in-time recovery, access modes; the immutable fields are refused), delete (refused while delete protection is on; removes the documents, indexes and field settings of the database), bulk delete of documents by collection ID.
- Composite indexes: create (a second index with the same definition is refused with ALREADY_EXISTS; at most 200 per database), get, list (paged; a filter is refused), delete.
- Field settings: get, list, update of the index and TTL settings. A TTL setting deletes documents whose TTL field has passed, in batches of 500, from the background sweep.
- Operations: get, list, delete, cancel (refused: every operation here is already done).

Firestore backups (schedules and copies, in our own tables) and clone and restore are served: see the section below.

Refused with a sentence and the UNIMPLEMENTED code: export and import (Cloud Storage), clones at a time other than a kept backup's snapshot time (they need past versions), change streams to BigQuery, MongoDB-compatible user credentials, locations, the search stage and the geo and score functions (they need a search service), and customer-managed encryption keys.

## Firestore backups, clone and restore

- A backup schedule is one per kind on a database: one daily and one weekly, at most two. A daily one copies the database every day, and a weekly one on its named day, both at 00:00 UTC (our choice; the cloud's hour is not in the sources read here).
- The retention is a duration in seconds, above zero and at most 14 weeks.
- The sweep makes a due backup, and expires the backups past their retention. A backup is READY at once; the cloud's backups can be CREATING for a while.
- A backup keeps the documents, the composite indexes, the field settings, and the database's settings as they were at that time. Its stats are counted here: the size is the JSON length of the documents, an estimate.
- The only filter on backups is `database_uid = VALUE`.
- Deleting a database removes its schedules; its backups stay until they expire.
- Restore (`RestoreDatabase`) makes a new database from a backup that is READY and not expired. The new database stays in the backup's location.
- Clone (`CloneDatabase`) takes a snapshot time. It works only when a kept backup of that database has exactly that time; any other time is refused with FAILED_PRECONDITION, because past versions are not kept.
- A clone or restore is an operation that is already done when it answers.
- Customer-managed encryption keys are refused with UNIMPLEMENTED; the default and the source's own keys are accepted.

## Bigtable calls served

Data (gRPC name):

- ReadRows (row sets, and every filter kind except the sink), SampleRowKeys, MutateRow, MutateRows (each row atomic, the batch not), CheckAndMutateRow, ReadModifyWriteRow (append and increment), PingAndWarm.
- Mutations: SetCell, DeleteFromColumn, DeleteFromFamily, DeleteFromRow.
- GC rules (maxNumVersions, maxAge, intersection, union) are applied when a row is read and when it is written.
- ReadRows through an authorized view: the row prefixes and family and qualifier subsets of the view are applied; a write through a view is refused.

Admin:

- Instances, clusters and app profiles: create, get, list, update, partial update, delete.
- Tables: create (with column families and GC rules), get, list, update (deletion protection), delete (refused while deletion protection is on; the table and its cells are kept for 7 days), UndeleteTable (brings back a table deleted within those 7 days, with its cells; the name of a deleted table stays taken until the sweep removes it), ModifyColumnFamilies, DropRowRange, CheckConsistency, GenerateConsistencyToken.
- Access policies of an instance or a table: GetIamPolicy, SetIamPolicy (a stale etag is refused with ABORTED), TestIamPermissions (answers the permissions asked; no role rules are evaluated).
- Hot tablets: ListHotTablets answers an empty list for a known cluster.
- Change streams: a table gets a changeStreamConfig (retentionPeriod, at most 7 days; the default 1 day is not confirmed); every write through the data calls (MutateRow, MutateRows, CheckAndMutateRow, ReadModifyWriteRow) is kept in a change log for that retention.
- ReadChangeStream replays the log in order as DataChange messages (type USER, the mutations as applied), one heartbeat, then a close message.
  A read returns at most 500 logged writes; the close carries a continuation token, and the next read starts after it.
  A start time or a continuation token starts a read, and an end time ends it once the log is read to its end.
- GenerateInitialChangeStreamPartitions answers one partition that covers every row; a partition is never split here.
- Removing the changeStreamConfig turns streams off and empties the log.
- Snapshots: SnapshotTable, GetSnapshot, ListSnapshots, DeleteSnapshot, CreateTableFromSnapshot.
- Backups: CreateBackup (at most 90 days ahead), GetBackup, ListBackups, UpdateBackup (the expiry time), DeleteBackup, CopyBackup, RestoreTable.
- Authorized views: create, get, list, update, delete (delete protection applies).
- Logical views: create, get, list (paged), update (the query or deletion protection, with an etag), delete (delete protection applies). Reads are by SQL; see "SQL calls served".
- Aggregate column families: Sum, Max and Min over Int64 with the big-endian encoding. AddToCell adds an input to a cell's state; MergeToCell merges a state (a NULL merge does nothing). A SetCell into such a family is refused.
- Schema bundles: create, get, list, update, delete; the descriptor bytes are kept as sent.
- Long-running calls answer a finished Operation with the result in it.

Refused with a sentence and the UNIMPLEMENTED code:

- Materialized views (a SQL query kept up to date in the background), and reads of one; writes through an authorized view.
- SQL beyond the subset in "SQL calls served": other functions and casts, ORDER BY, GROUP BY, joins, unions, subqueries, and the history arguments (with_history, after, before, latest_n).
- HyperLogLog++ aggregate families and the ordered-code Int64 encoding (their byte formats are not confirmed here).
- Garbage collection is not logged as a change (the cloud reports it as its own kind of change).
- Memory layers (the cloud's cache tier; this server has one tier).
- Autoscaling clusters, and changing a cluster's location or storage type.
- The sink filter, and reads at an earlier time (readTime).

## SQL calls served

- PrepareQuery checks a query and its parameter types, and answers the column schema and an opaque prepared query, valid for one hour.
- ExecuteQuery runs a prepared query, or a query text, with its parameters. It answers the schema, then the rows in batches of about 1 MB. Each batch has its CRC32C and a resume token.
- Supported: SELECT of `_key`, of `family['qualifier']` (the latest visible value, or NULL), and of named columns with AS.
- Supported: FROM a table or a logical view, with `as_of => TIMESTAMP(...)` or `TIMESTAMP_FROM_UNIX_MILLIS(n)`.
- Supported: WHERE with `=`, `!=`, `<>`, `<`, `<=`, `>`, `>=`, `IS [NOT] NULL`, `AND`, `OR`, `NOT` and parentheses; `CAST(x AS STRING)`; parameters `@name` with declared types; and `LIMIT n`.
- A string compares with bytes as bytes. NULL follows SQL: a NULL condition drops the row.
- A row with no visible cell (after the GC rules or as_of) does not appear.
- A result over the row limit is refused with RESOURCE_EXHAUSTED, never cut short. Add a LIMIT or a narrower WHERE.
- A resume token names the last row key of a batch, and a retry skips the rows up to it. A resume over a view is refused.
- A logical view is a saved SELECT. Creating or changing it checks the query as a view: every column is a plain name or is named with AS, it takes no parameters, and every table or view it names exists and is in the key's prefix.
- Reads check only the view's own name, not the tables under it (definer rights). A view's name shares one space with the table names of its instance.
- Logical views are read only with SQL. ReadRows does not read them.

## Limits kept here (not Google's)

- A backup schedule's retention is at most 14 weeks, and a database has at most two schedules (one daily, one weekly).
- A backup copies at most `FIRESTORE_BACKUP_DOCUMENT_LIMIT` documents.

- A document path is at most 2,000 bytes, so that the unique index fits.
- A Bigtable row key, family and qualifier together are at most 2,000 bytes, for the same reason.
- A regular expression is at most 1,000 characters.
- A read touches at most the scan limit of rows or documents, then refuses with RESOURCE_EXHAUSTED.
- A list call answers at most 1,000 items (instances, tables, clusters, app profiles, authorized views, snapshots, backups); a longer list is refused with RESOURCE_EXHAUSTED, never cut short.
- A name prefix is matched literally: an underscore or a percent sign in it is not a wildcard.
- Snapshots and backups are checked against the prefix of the table they copy, as well as the instance they are kept in.
- A SQL query is at most 10,000 bytes and 2,000 tokens, and an expression is nested at most 24 levels.
- A SQL query returns at most `GOOGLE_SQL_ROW_LIMIT` rows (default 10,000), then is refused with RESOURCE_EXHAUSTED.
- A logical view names another view at most four levels down.
- A page of logical views is at most 1,000 views (default 100).
- A pipeline has at most 100 stages and a function at most 50 arguments; an expression is nested at most 20 levels. A function in the arity table of `google_pipeline_fn.py` takes only the arguments that table gives.
- Listen watches at most 100 targets per stream and reads each target on every poll (one second), so a watch is for a small set.
- A query or a read runs under the time limit (a Postgres statement timeout).
- A backup is kept at most 90 days ahead.

## Sources

- Bigtable v2 protos (google/bigtable/v2/bigtable.proto: ReadChangeStreamRequest and Response, GenerateInitialChangeStreamPartitions; data.proto: StreamPartition, StreamContinuationToken), on the master branch of https://github.com/googleapis/googleapis.
- Round 3 (Bigtable aggregates, SQL and logical views): the googleapis protos (google/bigtable/v2/data.proto, bigtable.proto, types.proto; admin/v2/types.proto, table.proto) on the master branch, the Bigtable v2 and admin v2 discovery documents (revision 20261227), and the Bigtable documentation pages on aggregates, logical views and GoogleSQL.
- Firestore REST discovery document (v1), read for the paths and schemas of the admin calls and the pipeline messages: https://firestore.googleapis.com/$discovery/rest?version=v1.
- The .proto files of google/firestore/admin/v1 (firestore_admin.proto, index.proto, field.proto, database.proto, operation.proto) on the master branch of https://github.com/googleapis/googleapis, for the field numbers and enums of the admin tables.
- The Firestore and Bigtable discovery documents and the official client sources, (the earlier round).
- The client's pipeline stage and function names (google-cloud-firestore 2.34.3 wheel, pipeline_stages.py and pipeline_expressions.py): the names in the evaluator are those of the client.

## Not confirmed

- Firestore backups: the hour the cloud makes a daily or weekly copy, and whether a copy is made at creation; the error codes we use for a second schedule of a kind (ALREADY_EXISTS) and for a change of kind are ours.
- Firestore clone: the cloud accepts a snapshot time within the past hour or a minute within seven days with point-in-time recovery; only a kept backup's time is accepted here.
- Pipelines: whether the client sends `autoCommitTransaction` with a pipeline's writes, and the order in which its delete and update stages are applied (the client marks both as beta).
- The gRPC-only restriction of Listen and Write rests on the REST discovery text ("not REST"); the REST reference does not repeat it.
- Whether the Firestore client's bulk writer uses Write (bidirectional) or BatchWrite.
- Firestore's field name rule beyond the dot, bracket, star, backquote and slash; the document ID rule for names with two underscores at each end is taken from the Firestore rules as we know them.
- Firestore's exact distance for DOT_PRODUCT and the sense of the threshold for it; EUCLIDEAN and COSINE follow the usual definitions.
- Bigtable UndeleteTable: the 7-day window and the rule that a deleted table's name stays taken are our choice, not checked against the cloud's text in this round.
- The names of the operations and the types of their metadata (`type.googleapis.com/google.firestore.admin.v1.IndexOperationMetadata` and the others) follow the messages of the .proto files; the operation names here are ours (`DATABASE/operations/ID`).
- Whether an index creation is a long-running call that ends later: here it is READY at once.
- Firestore's database ID rule (4 to 63 lower-case characters, digits or dashes, or `(default)`) and location ID rule are as we know them.
- Bigtable's instance, cluster and table ID rules (6 to 30 characters for instances and clusters, 1 to 50 for tables, views, bundles and backups).
- Bigtable's snapshot call: the REST verb is `:snapshot` in this code; the discovery text for it was not read here.
- Bigtable's authorized view subset rules: a family that is not named is not shown, and a family with neither qualifiers nor qualifier prefixes shows every qualifier; both are as we read the proto comments.
- Bigtable's Condition filter with no true or no false branch: here an empty branch gives no cells.
- Bigtable's regular expressions: RE2 matches the whole value; here Python's `re` is used with a full match, and RE2 has no backtracking, which Python's does.
- Bigtable change streams: one stream is answered per call and ends with a close message that carries a continuation token, where the cloud keeps one stream open; the official client's reaction to that close (it reopens with the token) is not run here.
- Bigtable change streams: the default retention (1 day), the rule that null removes the config, the heartbeat's watermark (the read time, which is an estimate), and the absence of a watermark on each data change are as we read the proto comments, not confirmed against a run.
- Bigtable's RateLimitInfo and the flow control the official client reads from it: not sent.
- The Google error reasons in ErrorInfo: the reason here is the status name.
- The read-only transaction and the state it reads: here a read-only transaction reads the current state at each call, not one snapshot.
- Phantoms: a commit does not check documents that a query found and that appeared later.
- Listen: a change is found by re-reading each target, so no resume token is needed; the official client's reaction to a fresh snapshot after RESET is read from the protocol text, not run.

- Sum overflow: a Sum wraps to 64 bits here; the cloud's rule is not read.
- Aggregate cells: one state per row, family, qualifier and timestamp. The change log records the resulting SetCell of the new state.
- The timestamp rule of aggregate mutations: the MILLIS rule applies here to AddToCell and MergeToCell; the cloud's truncation for client-generated timestamps is not built.
- SQL functions and casts: only the names read here. CAST to INT64 and TO_INT64 are refused because their byte rules are not read.
- SQL ORDER BY: refused; rows come in row-key order here. The cloud's ordering rule is not read.
- SQL as_of: a row whose cells are all newer than the time is omitted here.
- The resume token format ("k:" and the hex of the last row key) and the one-hour validity of a prepared query are this server's own.
- The CRC32C and the batch bytes are checked against the protos and the CRC32C check value; the official client's parse of them is the live script's check.
- Logical view output with NULL only is typed as BYTES here.

- Backups and clones: a backup copies its tables one statement at a time, so a write during the copy can leave the copy a few writes apart (ours; the cloud's copy is not described in the sources read here).
- The time zone of a backup schedule is UTC, and its hour is 00:00 (our choice).
- The rule that a write stage needs a read-write transaction with `autoCommitTransaction` (ours; the sources read here do not say it).
- The rest of the pipeline rules that are ours and not in the sources: a `let` name is bound in order; an `unnest` of a field that is not an array leaves the document out, and keeps its name; a `subcollection` takes a collection ID or a relative path; a `union` keeps duplicates; `sample` with a percent takes a value from 0 to 100; `find_nearest` with dot product orders by the negative product, and its distance field holds that value.
- The string functions count characters, not bytes; `string_index_of` and `split` are not checked against the cloud on non-ASCII text.
- `timestamp_extract` with `dayofweek` counts Sunday as 1 (our reading of the client's name).
- `timestamp_diff` cuts toward zero; `storage_size` is the JSON length of a value, an estimate.
- `rand`, `current_timestamp` and `current_document` are read from the call's clock and documents; `rand` cannot be checked against a value.
- The `update` and `delete` stages' results keep the document's old times, and a deleted document is still shown in the results.

## Least sure (check these first)

- The conflict of `/v1/projects/P/databases` and `/v2/projects/P/instances` with other groups' paths; the join must confirm the claims order.
- The Firestore transaction expiry error code (here ABORTED with 409).
- The `PartitionQuery` cursors (which side of a cut a partition starts on).
- The Bigtable `SampleRowKeys` spacing (about 100 keys).
- The SQL subset: the field numbers and the JSON names come from the protos and the discovery document (round 3 above).
- Whether the official clients accept our answers without the optional fields we leave out (`readTime` on a batch item, `failedLocations` on lists, `unreachable` on the database list).
- The Google version of the Firestore `Write` stream answer (streamId and streamToken), and whether the client sends its requests before it waits.
- The Listen answers' order (ADD, the documents, CURRENT, then the changes) against what the client's watch code expects.
- The pipeline results: whether a result keeps its name after a projection stage (here it does not), and the name of each aggregate field.
- The pipeline `distinct` and `aggregate` argument shapes (read from the client's stage classes, not from a run).
- The TTL sweep's text comparison of timestamps, which depends on every stored timestamp having the same form.
- The change stream close message with a continuation token and no new partition (the client reopens with it), and the names of the change stream heartbeat fields (read from the proto, not run).
- The Bigtable copy of a snapshot or backup keeps the raw cells, so garbage-collected versions are copied too; the read applies the GC rules again.
- Firestore backup schedules: the hour of the daily copy and the rule for a weekly one's day are ours; the admin client's backup messages are written from the protos (field numbers in `google_tables_firestore_admin.py`), not from a run.
- The gRPC tables omit the encryption config of clone and restore, and the metadata messages of the backup operations (their field numbers are not confirmed here).
