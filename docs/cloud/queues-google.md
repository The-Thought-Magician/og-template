# Google Pub/Sub and Cloud Tasks on this server

This page is about the Google part of [queues.md](queues.md).
The server answers the REST form of Pub/Sub v1 and Cloud Tasks v2.
gRPC is not served.

## Setup

Make a key with `uv run python -m app.cloud key add --cloud google`.
It prints a service account key file whose token address is ours.
Point the official client at the server and give it the file.

```python
from google.cloud import pubsub_v1, tasks_v2
from google.oauth2 import service_account

creds = service_account.Credentials.from_service_account_file(
    "key.json", scopes=["https://www.googleapis.com/auth/cloud-platform"]
)
options = {"api_endpoint": "https://queues.example.com"}
publisher = pubsub_v1.PublisherClient(client_options=options, transport="rest", credentials=creds)
queues = tasks_v2.CloudTasksClient(client_options=options, transport="rest", credentials=creds)
```

Pass `transport="rest"` to every client.
The default transport is gRPC, which this server does not answer.

## Sign-in

The official client signs a JWT with the key in the file and sends it as `Authorization: Bearer`.
The server checks the signature with the public key of the file, and the audience.
The audience must be `https://pubsub.googleapis.com/` for Pub/Sub, `https://cloudtasks.googleapis.com/` for Cloud Tasks, or the address of this server.
A token lives for one hour at most.

The token address `/google/token` of the secrets service is not used here, because the queue clients do not call it.

## Keys and prefixes

A key made with `--queues PREFIX` may use only the topics, subscriptions, snapshots and queues whose names start with that prefix.
A list shows only those names.
A key without a prefix may use no name of its cloud.
A key made with an empty prefix may use every name.

## What is served

Pub/Sub:

- Topics: create, get, list, update (labels and retention), delete, publish, and the list of a topic's subscriptions.
- Subscriptions: create, get, list, update, delete, pull, acknowledge, modify the ack deadline, modify the push config, detach, and seek.
- Subscription filters, dead-letter policies, and kept acked messages (`retainAckedMessages`): see "Pub/Sub features" below.
- Snapshots: create, get, list, update labels, delete, and the list of a topic's snapshots.
- Schemas: create, get, list, delete, commit, rollback, list revisions, delete a revision, validate a schema, and validate a message. Avro only.

Cloud Tasks:

- Queues: create, get, list, update (rate limits and retry config, with an update mask), delete, pause, resume and purge.
- Tasks: create, get, list, delete, run, batch create and batch delete.
- Locations: list and get, for this server's region only.

## What is not built

These calls are refused with status 501 and a sentence that says what to do instead.

- Protocol buffer schemas: reading a `.proto` needs a compiler this server does not have.
- A filter on the list of queues.
- Dead letters for push subscriptions: only a pulled subscription forwards its messages.
- IAM on every resource: this server has no policies.
- Customer keys (`kmsKeyName`, Cloud KMS on Cloud Tasks).
- Message transforms and ingestion from other services.
- BigQuery, Cloud Storage and Bigtable subscriptions.
- Regional storage of messages.
- gRPC, so StreamingPull is refused.
- OAuth tokens on a task (they need Google's token service).
- App Engine targets and routing.
- Cloud Logging on a queue.
- Task-level retry settings.

## Pub/Sub features

- Filters: set when a subscription is created, and refused on update, as Google does.
  The language is the docs': `attributes:KEY`, `attributes.KEY = "v"` and `!=`, `hasPrefix(attributes.KEY, "v")`, `NOT` or `-`, `AND`, `OR`, and parentheses.
  A comparison on a key the message does not have is false, and so is its `!=`.
  A publish sends a message only to the subscriptions whose filter it passes.
- Dead letters: `deadLetterPolicy` names a topic that must exist in the project, and `maxDeliveryAttempts` is from 5 to 100, default 5.
  A message that has used up its tries is moved when the next pull on that subscription runs, not on a timer.
  The forwarded copy keeps the attributes, with the four `CloudPubSubDeadLetter...` names Google adds.
  `deliveryAttempt` is the count of deliveries on a subscription with a dead-letter policy, and 0 without one.
- Kept acked messages: `retainAckedMessages` keeps an acked message for `messageRetentionDuration`, so a seek can bring it back.
- Seek to a time: a time in the past needs `retainAckedMessages`.
  Messages sent before the time count as acked, and later ones are ready again.
- Seek to a snapshot: the snapshot and the subscription must be on the same topic.
  A snapshot keeps its own copies of the unacked messages, so it works without `retainAckedMessages`.
  It lasts 7 days, or less when the oldest unacked message is older than that, and a backlog that would end in under an hour is refused.
- Expiry: a subscription with no `expirationPolicy` ends after 31 days of no use, and one with a `ttl` ends after that time.
  A subscription with an expiration policy but no `ttl` never ends.
  An ended subscription is not found, and the background loop removes it with `expire_due`.
  Snapshots end the same way and are removed the same way.
- No-wrapper pushes: `noWrapper` sends the data as the body, with `Content-Type: application/octet-stream`.
  `writeMetadata` adds headers with the message id, the publish time, the ordering key, and each attribute as a header.
  A push with both `noWrapper` and `pubsubWrapper` is refused.
- Schemas: an Avro schema is checked when it is made and when it is committed.
  A topic with `schemaSettings` checks each message before any is written, so one bad message refuses the whole publish.
  A message is checked as JSON or as binary Avro, against the revisions from the first to the last named (or all of them).
  A schema keeps at most 20 revisions and 300 KB of definition.

## Pull

A pull waits up to 10 seconds when no message is ready and `returnImmediately` is not true.
The wait holds no database connection.
The official Pub/Sub `subscribe()` loop uses StreamingPull, which is gRPC only, so a worker must loop on `pull` and `acknowledge`.

```python
while True:
    got = subscriber.pull(request={"subscription": sub, "max_messages": 10})
    for item in got.received_messages:
        handle(item.message.data)
        subscriber.acknowledge(request={"subscription": sub, "ack_ids": [item.ack_id]})
```

## Push

A push subscription sends each message to its endpoint as a JSON envelope, with `Content-Type: application/json`.
The endpoint must be an https address whose name resolves to public addresses only.
The sender does not follow redirects, reads at most 64 KB of the answer, and gives each try 10 seconds.
A status of 102, 200, 201, 202 or 204 is done, and any other status is tried again.
Retries keep going until the message's retention is over, with the subscription's retry policy (10 seconds to 600 seconds by default).
Retry steps are not confirmed: Google's docs did not give the backoff for push subscriptions.

With an OIDC token, the push carries `Authorization: Bearer` with a token of our own key.
The key is served at `/google/push/keys`, so a receiver can check the signature.
Not confirmed: a Google receiver checks the issuer `https://accounts.google.com`, so it will refuse our tokens.
A token is made when the push is queued and lasts one hour, so a push retried after that hour arrives with an old token.

Cloud Tasks HTTP tasks use the same sender.
A 2xx status removes the task, and any other status, including a redirect, is a failed try.
Cloud Tasks' `maxAttempts`, `maxRetryDuration`, `minBackoff`, `maxBackoff` and `maxDoublings` are used as the docs describe.
A task is kept for at most 31 days.
A task that is done or has used up its retries stops being listed.

## Limits

- The sender's timeout is 10 seconds, whatever a task's `dispatchDeadline` says.
- Queue rate limits are stored and shown, but dispatch does not yet stop at them.
- A paused queue is shown as paused, but its waiting tasks are still sent. Not confirmed: this is a known gap of the shared sender.
- Queue `maxDispatchesPerSecond` is at most 500 and `maxConcurrentDispatches` at most 5000, as the docs say.
- A task's name is free again once the task is gone. Not confirmed: Cloud Tasks keeps a name for up to 24 hours after a delete.
- A batch is all or nothing here. Not confirmed: Google's batch may be partial.
- Batch operations are answered `done` at once and are not kept, so a poll of their name finds nothing.
- Expired subscriptions and snapshots are hidden at once, and removed only when the background loop calls `expire_due`.
- A dead letter is forwarded only when a pull runs on its subscription, so a subscription nobody pulls keeps its messages past their tries.
- A message's `messageId` is a UUID here, not a number as Google sends.
- Task size: Cloud Tasks gives 100 KB in its API text and 1 MiB in its quota page. Not confirmed which is right; this server takes the body up to 8 MiB.
- Pub/Sub maximum `pageSize` is 1000 here. Not confirmed for Google.
- An array or map in an Avro message may have at most 100,000 items here, a limit this server sets.
- The Avro checks skip logical types: a `date` or `timestamp-millis` is checked as its base type.

## Not confirmed

- The HTTP status of each gRPC status name in an error body: the code used here is the usual one, but the fetched error docs did not list it.
- Status 501 for the refused features: Google has no such answer, so the status is chosen here.
- Whether a pull on a push subscription returns FAILED_PRECONDITION.
- The header names of `writeMetadata`: the docs show `x-goog-pubsub-:` and `:` placeholders only, so the names used here (`x-goog-pubsub-message-id`, `x-goog-pubsub-publish-time`, `x-goog-pubsub-ordering-key`, and attributes as plain headers) are our choice.
- The `Content-Type` of a no-wrapper push: the docs say only that the raw data is the body.
- Whether a filter can compare a key that a message lacks with `!=`: the docs do not say, so a missing key is false here.
- The status code of a seek to a past time without `retainAckedMessages`, and of a snapshot seek that crosses topics: 400 here.
- The status code of a dead-letter topic that does not exist: 404 here.
- The `schemaId` query parameter of schema create, with the name in the body as the fallback: the discovery text was not read in full.
- Whether a topic's `schemaSettings` needs an encoding: an unset encoding is refused here.
- The meaning of `firstRevisionId` and `lastRevisionId`: a message may match any revision in the range, our reading.
- Whether deleting a schema that a topic uses is refused by Google: it is allowed here.
- The `HttpBody` fields of `buffer` (contentType and data, as the standard google.api.HttpBody) were not read from the facts or a run.
- Which value wins when a queue's target and a task give the same method or header, and what UNSPECIFIED means for `uriOverrideEnforceMode`: our reading, not run.
- Whether a task keeps the queue's target from when it was made: we apply the target at creation.
- The `FULL` view permission, which is not checked here.

## Cloud Tasks buffer and queue HTTP target

- A queue may have an `httpTarget`: `httpMethod`, `headerOverrides`, `uriOverride` (scheme, host, port, path, query and enforce mode), and `oidcToken`.
- `oauthToken` is refused with a sentence: it needs Google's token service.
- The target is laid over each task when the task is made: the queue's method wins, its header overrides replace headers of the same name, and its URI parts follow the enforce mode.
- With `ALWAYS` (and unspecified) the given parts replace the task's; with `IF_NOT_EXISTS` only the parts the task lacks are filled in.
- A task with no `httpRequest` is allowed only when the queue's target gives a scheme and a host.
- `tasks:buffer` and `tasks/{id}:buffer` send a body (`contentType` and base64 `data`) as a task of the queue's target. `extensions` are refused.
- `buffer` on a queue with no target is refused with FAILED_PRECONDITION.
- Pause and the rate limits are read from the queue by the sender: a paused queue shows `PAUSED` and its rate is what the sender uses.
- A mask that names `httpTarget` needs the field in the body: clearing the target by mask is not built.

## Tests

These are tested with a fake, not live.
The tests are in `tests/cloud/test_topics_google.py`, `tests/cloud/test_topics_google_pubsub.py`, `tests/cloud/test_topics_google_filter.py`, `tests/cloud/test_topics_google_avro.py`, and the live script `tests/live/cloud_topics_google.py`.
The live script needs `api/scripts/cloud_try.sh`, which starts a server with `CLOUD_PUSH_LOCAL=true` so the push receiver on 127.0.0.1 is reached.

## Tests with the official client

Tested with the official clients on 2027-01-02: google-cloud-pubsub 2.44.1, 34 checks passed (`cloud_topics_google.py`), and google-cloud-tasks 2.26.0, 10 checks passed (`cloud_topics_google_tasks.py`). Client 2.26.0 has no buffer method, so the buffer call there is a REST call made with google-auth.
