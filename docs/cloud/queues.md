# Topics and queues of the clouds

`python -m app.cloud` answers the topic and queue calls of four clouds, on the same server and port as the secrets service, with the data in the app's Postgres.

- Amazon SNS: see [queues-amazon.md](queues-amazon.md).
- Google Pub/Sub and Cloud Tasks: see [queues-google.md](queues-google.md).
- Azure Queue Storage: see [queues-azure.md](queues-azure.md).
- Oracle Queue and Notifications: see [queues-oracle.md](queues-oracle.md).

An app that uses the cloud's official Python client switches to this server by changing only the address and the keys.
Azure Service Bus speaks AMQP and is served too: see [service-bus.md](service-bus.md).

## Setup

Run the server as for the secrets service, with the same Postgres and `CLOUD_SECRET`.
Make keys with `uv run python -m app.cloud key add --queues '' --groups ''`, which prints them once.
Every option of `key add` is in [keys.md](keys.md).
Put the address of the server in the official client, with the keys, and keep the rest of the code.

## How a call is recognised

The server looks at the address, the headers and the query of each call.
Topic calls are checked before the secrets calls and the queue calls, so each cloud's rule has to be exact.

- Amazon SNS: a signature whose credential scope names the service `sns`.
- Google Pub/Sub and Cloud Tasks: their paths under `/v1/projects/` and `/v2/projects/`.
- Azure Queue Storage: a `SharedKey` authorization header, or a `sig` in the query.
- Oracle Queue and Notifications: the `/20210201/` and `/20181201/` paths.

## Sign-in

- Amazon: AWS Signature Version 4, with the key of the app.
- Google: a self-signed JWT of a service account key that the app registered.
- Azure: Shared Key, or a Shared Access Signature in the query, with the account key.
- Oracle: the `Signature` header of the cloud's own API, with the key of the app.

Signing keys for signed pushes are made once, kept encrypted with `CLOUD_SECRET`, and never shown.

## Keys and names

A key's `--queues` prefix also limits its topics, subscriptions, queues and tasks.
A key with the prefix `app-` sees only the names that begin with `app-`.
A key with no prefix sees no name of its cloud, as for the queues of Amazon.
A key with an empty prefix (`--queues ''`) sees every name of its cloud.

## Limits

- Pushes go only to an https address whose every address is public.
- A push follows no redirect and reads at most 64 KB of the answer.
- Each try ends at the push's deadline: 10 seconds unless the push sets another, up to 30 minutes, as Cloud Tasks allows.
- At most 20 pushes are in the air at once, and 4 to one address.
- The pushes run beside the server's loop, so one slow address does not hold up the others or the schedules.
- A queue's pushes wait for its own limits, and a paused queue sends none.
- Each push is sent at least once, as in the clouds: a sender that dies sends it again after its lease.
- Retries, backoff, and dead letters follow each cloud's own rule.
- A signed push gets its token when it is sent, not when it is queued, so the token is always new.
- Messages whose retention is over are removed by the server's background loop.

## Queue settings

The sender reads these keys of a queue's `settings`.
A part sets them through its own code.

- `max_per_second` and `max_burst`: a rate, and the tokens it may save up. Without a burst, the burst is the rate rounded up.
- `max_concurrent`: the pushes of this queue in the air at once.
- `paused`: set with `set_paused`, which also sets the queue's state to `paused`. A resume wakes the loop.
- `retain_seconds`: how long an acknowledged message is kept, so a seek can bring it back. Without it, an acknowledged message is removed at once.

A seek to a time counts what was sent before it as acknowledged, and brings back what was sent after it, kept messages included.
A FIFO topic or queue drops a dedup id it saw inside its window, with or without a subscriber, and keeps that record apart from the message.

## Settings

- `CLOUD_PUSH_LOCAL` (off by default): allows http and private addresses for pushes. Use it only in development, because it lets a push reach the machines on your own network.
- `CLOUD_TOPIC_EMAIL` (off by default): allows email pushes through the app's mail sender, which is the one set by `EMAIL_PROVIDER`. On an https app with no provider set, an email push is dead with the sentence "Email is not set up here."

## Not built

- SMS, mobile push, and functions are refused with the cloud's own error, and nothing is accepted and ignored.
- Customer keys and access policies are refused, except where a client cannot work without the field.
- gRPC and streaming pull are not served: the Pub/Sub docs show the loop with pull over REST.

## Not confirmed

- Amazon SNS: the answer to a 3xx redirect from an endpoint (not found in the pages read).
- Amazon SNS: whether the official client needs the XML namespace and ResponseMetadata (not tested beyond the recorder).
- Oracle Notifications: the signing method and the verification steps (not found in the sources read).
- Google Cloud Tasks: the cloud follows a 3xx redirect, and this server does not, so a redirect is a failed try here.
- Google Cloud Tasks: the task size limit, which the two sources give as 100 KB and 1 MiB.
- Google Pub/Sub push: a receiver that checks the token's issuer against Google's will refuse our token.
