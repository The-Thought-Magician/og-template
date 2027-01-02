# Azure Queue Storage on our server

This part answers the Queue Storage calls of Azure's own client, so an app that uses the Azure Storage Queue SDK can point at our server.
It is one part of the queue service in [queues.md](queues.md).
Azure Service Bus is not in this part, because it speaks AMQP: see [service-bus.md](service-bus.md).

## What is answered

- Service: set and get the service properties (kept, not acted on), statistics, and the list of queues (paged, with metadata on request).
- Queues: create, delete, get and set metadata, get and set the access policy (kept and read back).
- Messages: enqueue, dequeue, peek, update (text and visibility, with a new pop receipt), delete one message, clear all.
- The user delegation key: a bearer caller gets one, and a SAS signed with it is checked (see Sign-in).

## Setup

Make the storage account key once, with the same `CLOUD_SECRET` as the server:

```
.venv/bin/python -m app.cloud key add --cloud azure --account myaccount --queues app-
```

It prints `AZURE_STORAGE_ACCOUNT` and `AZURE_STORAGE_KEY`, once.
The account name is 3 to 24 lower-case letters and digits.
`--queues app-` lets the key use only queues whose names start with `app-`; `--queues ''` allows every queue, and leaving it out allows none.
A second key for the same account is not allowed.

## Pointing the official client at us

Use the connection string form, with plain http and our address:

```python
conn = (
    "DefaultEndpointsProtocol=http;AccountName=myaccount;"
    f"AccountKey={key};QueueEndpoint=http://127.0.0.1:8200/myaccount"
)
queue = QueueClient.from_connection_string(conn, "app-jobs")
```

The address must carry the account name in its path, because the client takes the account from the path on a local address.
Our server signs the full path the client sends, as Azure does.
Over https, use the server's TLS port with the same path.

## Sign-in

- Shared Key: the `Authorization: SharedKey account:signature` header, signed with the account key.
- SAS: a `sig` in the query, with the permissions `r`, `a`, `u` and `p` for read, add, update and process.
- A SAS with a stored access policy (`si`), or with another resource, is refused.
- The request date must be within 15 minutes of the server's clock.
- Entra bearer tokens: a token our Entra address gives out for `https://storage.azure.com`, for a key with a queue prefix. Key Vault's tokens have another audience and are refused here.
- A bearer call is claimed only when it carries `x-ms-version`, so other clouds' bearer calls are not taken.
- User delegation SAS: its key is made again from the key's own fields with the server's secret, so nothing is stored. The key must be valid now, and its tenant must be this server's.
- The user delegation key is asked with `POST /{account}?restype=service&comp=userdelegationkey`, with a KeyInfo body. A Shared Key or SAS caller is refused.

## Limits

- Queue name: 3 to 63 characters, lower-case letters, digits and single dashes, starting and ending with a letter or digit.
- Message text: up to 64 KB of UTF-8, in a `QueueMessage` XML document.
- `visibilitytimeout`: 0 to 604800 seconds on enqueue and update, 1 to 604800 on dequeue (default 30).
- `messagettl`: -1 for no expiry, or 1 to 2147483647 seconds. Default 7 days. The value 0 is refused. Not confirmed: the upper bound is ours, as the facts file has none.
- `numofmessages`: 1 to 32.
- `maxresults` on the list: up to 5000; a larger value gives 5000.
- Metadata: names are C# identifiers; the total is kept to 8 KB. Not confirmed: Azure's metadata size limit is not in the facts file, so 8 KB is ours.
- Service properties: a document up to 64 KB. Not confirmed: this limit is ours.

## How messages behave

- A dequeued message is hidden for its lease. Its pop receipt is the only handle that deletes or updates it, and only the last one works.
- Each dequeue, update and enqueue gives a new pop receipt.
- A peek shows messages without hiding them and without counting a delivery.
- A message is removed when it is deleted, when its time to live ends, or when its queue is deleted.
- Not confirmed: delivery is at least once, so a reader that dies with a message gets it again when its lease ends; the facts file names only the visibility timeout as the rule.
- Not confirmed: ordering. The facts file states no order, so none is promised here.

## Errors

Errors have Azure's shape: the HTTP status, the `x-ms-error-code` header, and an `<Error><Code>` document.
The codes this part uses: `QueueNotFound` (404), `QueueAlreadyExists` (409), `MessageNotFound` (404), `PopReceiptMismatch` (400), `MessageTooLarge` (400), `InvalidMetadata` (400), `MetadataTooLarge` (400), `OutOfRangeInput` (400), `OutOfRangeQueryParameterValue` (400), `InvalidQueryParameterValue` (400), `InvalidMarker` (400), `InvalidXmlDocument` (400), `MissingRequiredXmlNode` (400), `MissingRequiredQueryParameter` (400), `MissingRequiredHeader` (400), `UnsupportedHttpVerb` (405), `InvalidUri` (400), `AuthenticationFailed` (403), `AuthorizationPermissionMismatch` (403), `InvalidAuthenticationInfo` (401), `RequestBodyTooLarge` (413).
Create on an existing queue: the same metadata gives 204 and changes nothing, as Azure's document says; different metadata gives 409.

## Not confirmed

- `Service_GetStatistics` on our primary address: we answer `unavailable` with the current time as `LastSyncTime`. What Azure answers on a primary is not in the facts file.
- `AuthorizationPermissionMismatch` (403) for a queue name the key may not use: this is our own choice; Azure's code for that case is not confirmed.
- `AuthenticationFailed` (403) for the user delegation key asked with a Shared Key or SAS: our own choice; Azure's code is not confirmed.
- `MessageNotFound` for a message id that is not a UUID: we treat it as unknown.
- Duplicate metadata headers: the server's header reader joins a repeated header with a comma, so the value is kept as one; Azure's 400 is not checked here.
- The 2026-10-06 version (the SDK's default): no spec was found, so the version header is accepted as sent and its changes are not confirmed.
- Message and queue counts per account, and throughput: not found.
- Dead-letter queues and poison handling: not found, so none is built.
- Access policies with `si` in a SAS: stored and read back, but a SAS that names one is refused.
- Service properties (logging, metrics, CORS): kept and read back, not acted on.
- Live on 2027-01-02, passed: `tests/live/cloud_topics_azure.py` with azure-storage-queue 12.18.2 (14 checks), and `tests/live/cloud_topics_azure_bearer.py` with azure-storage-queue and azure-identity (not pinned).

## Files

- `api/app/cloud/topics/azure.py`: sign-in, routing and the error shape.
- `api/app/cloud/topics/azure_queues.py`, `azure_service.py`, `azure_params.py`, `azure_xml.py`: the calls, the account calls, the checks and the XML.
- `api/tests/cloud/test_topics_azure.py`: every call and refusal, with the official signing rules.
- `api/tests/live/cloud_topics_azure.py`: the official client against a running server.
