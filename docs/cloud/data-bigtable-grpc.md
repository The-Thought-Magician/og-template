# Bigtable over gRPC

The official Bigtable clients speak only gRPC, so the server answers them on the gRPC port as well as on the REST door.
The calls are the same calls: each gRPC method is answered by the same handler as its REST route, in `app/cloud/data/google_bigtable.py`.
The gRPC server is in `app/cloud/grpc/bigtable.py`.

## What is served

- `google.bigtable.v2.Bigtable`: every method of the published service.
- `google.bigtable.admin.v2.BigtableTableAdmin` and `google.bigtable.admin.v2.BigtableInstanceAdmin`: every method of each published service.
- `google.iam.v1.IAMPolicy`: GetIamPolicy, SetIamPolicy and TestIamPermissions, which the admin clients call on the same address.
- Unary calls answer once: MutateRow, CheckAndMutateRow, ReadModifyWriteRow, PingAndWarm, PrepareQuery and every admin call.
- Server streams send each item of the answer as one message: ReadRows (its chunks), SampleRowKeys, MutateRows, ExecuteQuery, ReadChangeStream and GenerateInitialChangeStreamPartitions.
- No call goes both ways.
- Not built, refused with UNIMPLEMENTED and a sentence before any sign-in: OpenTable, OpenAuthorizedView and OpenMaterializedView (the session calls, which go both ways) and GetClientConfiguration.
- Refused by the REST door by name (memory layers and materialized views) are refused the same way, after the sign-in, with the sentence of the REST door.
- The long-running operations service (`google.longrunning.Operations`) is not served here.
  The Firestore door serves it, and Bigtable's admin calls answer with operations that are already done, so no client polls them.

## Where the definitions come from

- The tables are in `app/cloud/data/google_tables_bigtable.py` (v2 messages and enums), `app/cloud/data/google_tables_bigtable_session.py` (the session messages), `app/cloud/data/google_tables_bigtable_admin.py` (admin messages and enums), `app/cloud/data/google_tables_bigtable_admin_api.py` (the admin call messages and the IAM messages) and `app/cloud/data/google_tables_bigtable_services.py` (the service methods).
- They are read from the published `.proto` files of the googleapis repository, at the commit named in `SOURCE_COMMIT` of each file (commit `376e6be375320fe2b5c3539e2de10752406fff4b`).
- The files are `google/bigtable/v2/*.proto`, `google/bigtable/admin/v2/*.proto`, `google/iam/v1/*.proto`, and copies of `google/rpc/status.proto`, `google/rpc/error_details.proto`, `google/longrunning/operations.proto` and `google/type/expr.proto`.
- The tables were made by a short script that read those files, and no number or name was typed by hand.
  The script is not part of the repository, the same as the Firestore tables' generator.
- Copies of other Google packages keep their field numbers and are named with a prefix: `Rpc_`, `Longrunning_`, `Iam_` and `Gtype_`.
- The well-known types `Timestamp`, `Duration`, `Empty`, `FieldMask`, `Any` and the wrappers are the protobuf package's own.
- A nested message or enum is named `Outer_Inner`, as in the Firestore tables.
- A `oneof` is read as plain optional fields: the wire format is the same, and the server fills one member per answer.

## Sign-in and names

- Each call sends its access token as `authorization: Bearer <token>` metadata.
  The token is one from our `/google/token`, or a signed key of a service account, the same as on the REST door.
- The sign-in audience is `bigtable` for the data service and `bigtableadmin` for the two admin services and the IAM service.
- Each call signs in inside its own transaction, then checks the key's Bigtable name prefix.
  A key with no Bigtable prefix is refused with PERMISSION_DENIED.
- The prefix comes from the key's settings, never from the request.
- Each call is one transaction of its own, as on the REST door.
- The service is off unless `GOOGLE_DATA_ENABLED=true`.
  When it is off, every call is refused with the sentence the REST door gives.

## Messages and errors

- A request message becomes the JSON object the handler reads: field names in lower camel case, int64 as strings, bytes as base64.
- The handler's answer becomes the response message, and an answer that does not fit its message is an INTERNAL failure of the server.
- A refusal ends the call with the gRPC status named by its code (Google's own names), or else by its HTTP status.
- A database error is a STORE refusal, and any other failure is an INTERNAL refusal, as on the REST door.
- An Any in an answer is packed as binary only when its type is a message of the admin tables; any other type is an INTERNAL failure.

## Streams

- A server stream has one request and sends each item of its answer as one message.
- A stream whose answer is not a list sends one message.

## Tests

- `api/tests/cloud/test_data_bigtable_grpc.py` runs the handlers through an in-process channel on 127.0.0.1, with a fake port and no database.
- It covers a unary call, the chunks of ReadRows, a refusal by code and by HTTP status, the session calls refused before any work, an answer that does not fit, an Any packed as binary, the four services, and the sign-in and its refusals.
- `api/tests/live/cloud_data_bigtable_grpc.py` runs the official Bigtable data client and table admin client against a running server.
  It is run by hand, and is not part of the test run.
  It makes its instance first when it is not there.
- Tested with the official client: google-cloud-bigtable 2.52.0 on 2027-01-02, passed.

## Wiring

- `api/app/cloud/server.py` adds the Bigtable handlers to the gRPC server, beside the Firestore and monitor handlers.
- No setting, no key option, no migration and no change to `auth.py`, `keys.py`, `commands.py`, `models.py` or `config.py` for this part.

## Not confirmed

- The official client's use of GetClientConfiguration was not read: it is refused here, and a client that needs it would fail at that call.
- The last key of SampleRowKeys being empty is the published description, not a run.
- The handlers read the canonical JSON names of the messages, as the REST door's builders write them.
- Bigtable's `x-goog-request-params` routing metadata was not read, and this server does not use it.
- The session messages were read from the published file, but no session call is built.
- Whether the official clients of this version send any call this table does not name was not read beyond the published services.
