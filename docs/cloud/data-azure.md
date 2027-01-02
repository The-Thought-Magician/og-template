# Azure data services on our cloud server

This page covers Azure Table Storage and Cosmos DB for NoSQL, served by our own cloud server (`python -m app.cloud`).
The goal is that Microsoft's own Python clients work against it by changing only the address and the keys.
Nothing here calls a real Azure API.
Both services are off until the owner switches them on.

## What runs where

- Code: `api/app/cloud/data/azure*.py`, with the tables in `tables_azure.py` and the settings in `settings_azure.py`.
- Rows live in our Postgres; the Table and Cosmos keys are encrypted with `CLOUD_SECRET`.

## Switches and limits

| Setting | Default | What it does |
| --- | --- | --- |
| `AZURE_TABLES_ENABLED` | false | Table calls are refused with a plain sentence until it is true. |
| `AZURE_COSMOS_ENABLED` | false | Cosmos calls are refused with a plain sentence until it is true. |
| `AZURE_DATA_SCAN_ROWS` | 10000 | Rows one query or filter may read in one call; past it the answer carries a continuation. |
| `AZURE_DATA_QUERY_SECONDS` | 10 | Seconds one query may run before it stops. |
| `AZURE_COSMOS_ITEM_BYTES` | 2097152 | Largest document. The 2 MB figure comes from the SDK source, not the docs. |
| `AZURE_COSMOS_SQL_BYTES` | 262144 | Longest SQL text or filter text. |

Table filters are also capped at 8 KB and 40 levels of nesting.
Cosmos SQL is capped at 64 levels of nesting.

## Keys

- `--tables PREFIX` switches Table Storage on for a storage account. The account key is the same one the queue service uses, so it signs both. The prefix limits which table names the key may use; an empty prefix means every name.
- `--cosmos PREFIX` makes a Cosmos master key named `cosmos-<name>`. The prefix limits database names.
- A new key is shown once. A key holds no queue or table access it was not given.

## Table Storage

Implemented: the table list, create and delete; table ACL (up to five stored access policies); service properties and statistics kept on the account key; insert, get, replace (PUT), merge (PATCH and MERGE), upsert, delete; query with `$filter`, `$select`, `$top` and continuation; `$batch` with one changeset.

- Signing: Shared Key with the account key, and a bearer token from our token address for the storage audience.
- A Table Shared Key signs the verb, Content-MD5, Content-Type, the date, and the resource with `comp` only; the `x-ms-*` headers are not signed, as the official client signs them.
- PUT or PATCH without If-Match is an upsert; with If-Match it is a replace or merge, and `*` ignores the version.
- ETags change with every write, because each write sets a later Timestamp.
- Entities keep their types: a plain JSON string is a String, a whole number in the Int32 range is an Int32, and every other number is a Double unless it carries an `Edm.Int64` annotation.
- Every other Edm type (Int64, DateTime, Guid, Binary) is written with its `@odata.type` annotation.
- Entity keys are ordered by their UTF-8 bytes, so "111" sorts before "2".
- A batch is all or nothing: 100 changes at most, one table, one PartitionKey, each entity once, 4 MiB at most.

Shared access signatures (SAS) are checked in `azure_sas.py`, as the Azure Tables SDK signs them.

- A link is signed with the account key over twelve fields: `sp`, `st`, `se`, the canonical resource `/table/{account}/{table in lower case}`, `si`, `sip`, `spr`, `sv`, `spk`, `srk`, `epk` and `erk`, joined by new lines.
- A link names its table with `tn`, and it covers only that table, with the letters it gives: r for read, a for add, u for update, d for delete.
- A `si` link takes its letters and times from the stored access policy of that name; an unknown name is refused.
- A link may cover a key range (`spk`, `srk`, `epk`, `erk`); an entity outside it, and a query's rows outside it, are left out.
- A link may make a batch, an entity call, a query and an insert into its table. Tables, the table ACL and the service calls are refused for a link.
- A link with `sip` (an IP range) or `spr=https` is refused: the request does not carry the client address or the scheme.
- A link with a queue-shaped path and no DataServiceVersion header is left to the queue service.

## Cosmos DB for NoSQL

Implemented: the account, databases, containers (one Hash partition key path, or a hierarchical MultiHash key of two or three paths, version 2), container replace and delete, documents (create, upsert, read, replace, patch, delete), read feed, change feed, queries, transactional batch, partition key ranges, users, permissions with resource tokens, offers (throughput kept as data).

- Signing: master key, a resource token (`type=resource`), and an Entra-style token for the Cosmos audience.
- The SDK sends no account name in the path, so the account is the first label of the address the client calls (`<account>.host`).
- Only that account's key is opened for a master-key signature; an address with no account name, or an IP address, is refused.
- A resource token is issued by a permission and lasts the seconds asked, at most a day; Read permits only GET and HEAD.
- Every write locks the container's row, so writers of one container run in turn and each gets the next change number for the change feed.
- Documents with a TTL past their time are treated as gone.
- Queries read documents in id order within a window of `AZURE_DATA_SCAN_ROWS`; results past the window come back with a continuation.
- Expired rows count against that window too, and a change feed moves past them, so it never stalls on them.
- Lists of databases, containers, users, permissions and offers take `x-ms-max-item-count` and `x-ms-continuation`.
- ORDER BY, GROUP BY and an aggregate over more rows than one window are refused, since a partial total would be wrong.

Unique key constraints are built (`azure_cosmos_unique.py`): a container may hold up to 10 constraints and 16 paths, each a list of paths that start with `/`.

- A document may not repeat a value of a constraint within its partition; a repeat is a 409 Conflict with "Resource with specified ID, name, or unique index already exists."
- A missing path counts as null, and null takes part, so one document in a partition may lack the path.
- Values are case-sensitive, and a composite constraint covers all its paths together.
- A value is kept in `azure_cosmos_unique_keys` as a SHA-256 digest, under a unique index; a value of a document that has expired is released when the next write checks it.
- Writes hold the container's row lock, so two writers of one value run in turn: one is created and the other gets 409.
- A container's unique keys are fixed at creation: a replace with other constraints is a 400.
- A delete releases the values of its document, and dropping a container releases all of them.

SQL supported: SELECT with DISTINCT, TOP, VALUE, aliases, WHERE, ORDER BY, OFFSET and LIMIT; comparisons, AND, OR, NOT, BETWEEN, IN, `||`, arithmetic, `@` parameters, arrays and objects; aggregates COUNT, SUM, AVG, MIN and MAX as whole selected items.
GROUP BY (`azure_cosmos_eval.py`): each selected item is a group expression or an aggregate; one output per distinct key, in the order the keys first appear; a missing key is its own group.
JOIN over arrays: `JOIN x IN p.arr`, several in a row, one row per value of the cross product; `SELECT *` is refused with a JOIN.
Subqueries: `(SELECT VALUE COUNT(1) FROM t IN c.arr WHERE ...)` as a scalar, `EXISTS (SELECT ...)` and `ARRAY (SELECT ...)`; a subquery runs once per outer row, and may name the outer alias.
Subqueries nest at most 8 deep; a scalar subquery with more than one value is a 400.
A query makes at most 200,000 rows from JOIN and subqueries together, and stops at the time limit.
Functions: STARTSWITH, ENDSWITH, CONTAINS, LOWER, UPPER, LENGTH, TRIM, REPLACE, SUBSTRING, CONCAT, ARRAY_CONTAINS, ARRAY_LENGTH, the IS_ type tests, IS_DEFINED, IS_NULL, ABS, CEILING, FLOOR, ROUND and SQRT.

Refused by name: UNION, HAVING, ORDER BY with GROUP BY, subqueries in FROM or JOIN, SELECT * with JOIN, a subquery's FROM without `alias IN field`, iteration of a field in a top-level FROM, several sources, the `?` operator, stored procedures, triggers and user functions (they need a script runtime).
The topology call is refused with one sentence: it lists the regions of an account, and this server has one region.

Hierarchical partition keys: a container may have two or three paths, kind `MultiHash`, version 2; a document's partition key header is a JSON array with one value per path, and a header of the wrong length is a 400.
A prefix of the key is read by a query that filters on the leading paths; permissions on a prefix stay refused, as Cosmos refuses them.

## Not on one machine

- Regions, failover and multiple writers: one region only.
- Entra role assignments: an Entra caller has full access to its key's accounts.
- Signed links limited to an IP range or to https: the request here does not carry the client address or the scheme.
- Table names in a link are matched as given, in the stored name, while the signature uses the lower case name.
- Vector, full-text and hybrid search: refused.
- Analytics logs and metrics in Table service properties: stored as settings, not delivered anywhere.
- The Table service properties share the root path with the queue service; the data claim takes a root call only when it carries DataServiceVersion, so a queue-only client sees the queue properties.

## Not confirmed

- HAVING: the official GROUP BY page was fetched; the HAVING page returned 404 while this part was written, so HAVING stays refused and is unconfirmed.
- ORDER BY with GROUP BY, and the error for a scalar subquery with two values, are refused here; the official wording was not fetched.
- The topology call: azure-cosmos 4.17.2 names the `topology` resource type but sends no topology request; its path is not confirmed.
- The account in the address: the client's endpoint for a local server must be `<account>.<host>`; how the SDK sets it for a local address is not confirmed.
- Container list and partition key ranges: the `DocumentCollections` key and the one-range `pkranges` body are not checked against the client source.
- Offer limit: the 1,000,000 throughput maximum is not read from the docs.

These are marked because the sources read did not settle them, and the live script is where they are checked.

- Table SharedKey: the signed text has no `x-ms-*` headers, as the official client shows. The Lite form was not read.
- Table ACL and service calls: which of them reach the data handler when the request has no DataServiceVersion header.
- Table error codes other than the common ones (`ResourceNotFound`, `TableNotFound`, `TableAlreadyExists`, `EntityAlreadyExists`, `UpdateConditionNotSatisfied`, `InvalidInput`).
- Table batch failure body: the facts give the rule, not the wire form; the answer is a plain error for the whole batch.
- Null properties in a merge: kept as the stored value here.
- Double values always carry an `Edm.Double` annotation on the way out; the SDK's wire form was not read.
- Cosmos error body: the facts file has no confirmed shape, so the answer is `{"code", "message"}`.
- Cosmos signature link: the server tries the link as sent, then in lower case, because the SDK's rule for RID links was not read in full.
- Table SAS: the error code of a refused link is AuthorizationFailure (403) for every refusal; the service may use other codes for some of them.
- Table SAS: a link with `si` takes its letters and times from the policy only, and any `sp`, `st` or `se` in the link is ignored.
- Table SAS: whether a link needs an expiry time when it has no policy; we refuse one without it.
- Table SAS: the batch check of a link is written, but no test sends a batch with a link yet.
- Table SAS: the version `sv` is signed as sent and not checked against a list.
- Cosmos change feed headers: the continuation is sent in `x-ms-continuation` and `etag`; the SDK's start and stop rules are not confirmed.
- Cosmos query plan: a single range is answered for every query; the plan's fields are the minimum the SDK is known to read.
- Cosmos version header: every `x-ms-version` is accepted.
- Cosmos document size: 2 MB, from the SDK source.
- Cosmos unique keys: the 409 message (the docs give two texts; we send the second), and the shape of `uniqueKeyPolicy` in a container body (we show it only when the container has one).
- Cosmos unique keys: the docs say a sparse key is not supported, so a missing path is null; the docs page is read, the SDK's own check is not.
- Cosmos unique keys: the expiry of a document that holds a value is checked by the TTL rule of this server, not read from the docs.
- Cosmos id characters: only length is checked.
- Least sure: the patch operations, the offer shape, and the container `partitionKey` JSON.

## Tests and live check

- Unit tests: `api/tests/cloud/test_data_azure_*.py`, which need no database or network.
- Live: `api/tests/live/cloud_data_azure.py` runs Microsoft's Table and Cosmos clients against a local server.
It passed on 2027-01-02 with azure-data-tables 12.7.0 and azure-cosmos 4.17.2.
