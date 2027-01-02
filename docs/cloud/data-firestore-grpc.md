# Firestore over gRPC

The official Firestore clients speak only gRPC, so the server answers them on a gRPC port as well as on the REST door.
The calls are the same calls: each gRPC method is answered by the same handler as its REST route, in `app/cloud/data/google_firestore.py`.
The gRPC server is in `app/cloud/grpc/firestore.py`.

## What is served

- `google.firestore.v1.Firestore`: every method of the published service.
- `google.firestore.admin.v1.FirestoreAdmin`: every method of the published service.
- `google.longrunning.Operations`: the operations that the admin calls return (get, list, delete, cancel, wait).
- Unary calls answer once: GetDocument, ListDocuments, CreateDocument, UpdateDocument, DeleteDocument, Commit, BeginTransaction, Rollback, PartitionQuery, ListCollectionIds, BatchWrite and the admin calls.
- Server streams send each item of the answer as one message: RunQuery, BatchGetDocuments, RunAggregationQuery and ExecutePipeline.
- Two streams go in both directions: Listen and Write.
- Some admin calls are refused by name, as the REST door refuses them: export, import, user credentials and the change streams.
  Each is refused with the sentence the REST door gives, and the gRPC status UNIMPLEMENTED.

## Where the definitions come from

- The tables are in `app/cloud/data/google_tables_firestore.py` (v1 messages and enums), `app/cloud/data/google_tables_firestore_admin.py` (admin messages and enums, with the operations messages) and `app/cloud/data/google_tables_firestore_services.py` (the service methods).
- They are read from the published `.proto` files of the googleapis repository, at the commit named in `SOURCE_COMMIT` of each file (commit `376e6be375320fe2b5c3539e2de10752406fff4b`).
- The files are `google/firestore/v1/*.proto`, `google/firestore/admin/v1/*.proto`, `google/longrunning/operations.proto`, and the copies of `google/type/latlng.proto`, `google/type/dayofweek.proto` and `google/rpc/status.proto`.
- The tables were made by a short script that read those files, and no number or name was typed by hand.
  The script is not part of the repository, the same as the monitor's table generator.
- Copies of other Google packages keep their field numbers and are named with a prefix: `Type_`, `Rpc_` and `Longrunning_`.
- The well-known types `Timestamp`, `Duration`, `Empty`, `FieldMask`, `Struct`, `Value`, `ListValue`, `Any` and the wrappers are the protobuf package's own.
- `google.protobuf.NullValue` is copied as `Protobuf_NullValue`, with its one value.
- A nested message or enum is named `Outer_Inner`, as in the monitor's tables.

## Sign-in and names

- Each call sends its access token as `authorization: Bearer <token>` metadata.
  The token is one from our `/google/token`, or a signed key of a service account, the same as on the REST door.
- Each call signs in inside its own transaction, then checks the key's Firestore name prefix.
  A key with no Firestore prefix is refused with PERMISSION_DENIED.
- The prefix comes from the key's settings, never from the request.
- A stream signs in once, when it opens, and then runs without that transaction.
  The stream's own calls read and write each in their own transaction.
- The service is off unless `GOOGLE_DATA_ENABLED=true`.
  When it is off, every call is refused with UNAVAILABLE and the sentence the REST door gives.

## Update names

- The REST door puts the name of an update at the top of its request.
  gRPC carries the name inside the message that is updated (`database.name`, `field.name`, `backupSchedule.name`).
- The gRPC server copies that name to the top for the handler, so each handler reads the same fields on both doors.
- An update's mask is the comma-joined text of the FieldMask, as the JSON form has it.

## Answers and Any

- A handler's JSON answer is parsed into the response message with the canonical JSON names.
  A name the message does not have is ignored, so the answer keeps what the message has.
- An operation's `metadata` and `response` are Any fields.
  The REST door gives them as JSON with an `@type`.
  The gRPC server packs each one as binary: the message its type names is built from the admin table, and the Any gets its type URL.
  A type that is not in the admin table is a failure of the server, and it is refused with INTERNAL.

## Errors

- A refusal ends the call with the gRPC status named by its code, such as NOT_FOUND, ABORTED or ALREADY_EXISTS.
- When the code is not a gRPC status name, the HTTP status of the refusal is used: 400 is INVALID_ARGUMENT, 401 UNAUTHENTICATED, 403 PERMISSION_DENIED, 404 NOT_FOUND, 409 ALREADY_EXISTS, 413 INVALID_ARGUMENT, 429 RESOURCE_EXHAUSTED, 500 INTERNAL, 501 UNIMPLEMENTED, 503 UNAVAILABLE, and any other status is UNKNOWN.
- A database error that Postgres cannot store (a NUL character) is refused with INVALID_ARGUMENT, as on the REST door.
- Any other failure is refused with INTERNAL and the sentence "The server failed. Try again.".
  Only the type of the error is logged, because a database error can quote a value.

## Limits

- The gRPC server listens on 127.0.0.1 only, on `CLOUD_GRPC_PORT`; 0 turns it off.
- With `CLOUD_TLS_CERT` and `CLOUD_TLS_KEY` set, it uses them; one without the other is refused at start.
- A message is at most 4 MB, and at most 100 calls run at once, as `app/cloud/grpc/__init__.py` sets.
- A stream may carry at most 1000 messages; a longer one ends with RESOURCE_EXHAUSTED.
- A Listen target is read again on every poll, and a stream watches at most 100 targets, as `google_listen.py` sets.

## Streams

- Listen: the client sends ListenRequest messages, and the server sends ListenResponse messages as the targets change.
  The stream ends when the client ends its requests.
- Write: the first request names the database and gets the handshake answer; each later request with writes is one commit, answered at once.
- A stream is not checked again for sign-in after it opens.
  A key that is removed while its stream is open keeps that stream until it ends.

## Tests

- `api/tests/cloud/test_data_firestore_grpc.py` runs the services through a real in-process gRPC channel on 127.0.0.1.
  Its handlers are fake ports, so no database, sign-in or network is needed.
- `api/tests/live/cloud_data_firestore_grpc.py` runs the official clients against a running server.
  It needs `FIRESTORE_GRPC_ADDRESS`, `FIRESTORE_TOKEN` and `FIRESTORE_DATABASE` set by the owner.
- Tested with the official client: google-cloud-firestore 2.34.3 on 2027-01-02, passed.

## Wiring

- `api/app/cloud/server.py` adds these services to the gRPC server, beside the other handlers.
- No setting is new: the gRPC port is `CLOUD_GRPC_PORT` and the data switch is `GOOGLE_DATA_ENABLED`.

## Not confirmed

- Whether the official clients read every message of a server stream the same way as a list answer is not confirmed.
  The answer is computed in full, then sent one item at a time; the cloud streams as it reads.
- `WaitOperation` is in the operations service, but no handler serves it, so it is refused as UNIMPLEMENTED with the generic sentence.
- `google.cloud.location.Locations` (ListLocations and GetLocation) is not served over gRPC; the REST door refuses those two by name.
- Whether the official clients send metadata that the server must answer (such as resource prefixes) is not confirmed; the server ignores it.
- The live run has not been done.
