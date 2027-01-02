# Oracle Queue and Notifications

This server answers Oracle's Queue API (`/20210201/`) and Notifications API (`/20181201/`).
An app that uses Oracle's official Python SDK (`oci`) points the client at this server and keeps its own code.
The live check, `api/tests/live/cloud_topics_oracle.py`, passed with the official client (oci 2.195.1) on 2027-01-02.
Read [the topics and queues](queues.md) first for the keys, the limits and the settings that all clouds share.

## Setup

Make a key that may use the queues, topics and subscriptions whose names start with a prefix, and the consumer groups whose names start with another:

    uv run python -m app.cloud key add --cloud oracle --queues '' --groups ''

The command prints the config lines (tenancy, user, fingerprint, region, and the address of this server as `endpoint`) and the private key, once.
Save the key to a file and set the client's `key_file` to it.

An empty prefix means every name.
Leave a prefix out and the key can use no name of that kind.

## The official SDK

Point each client at this server with `service_endpoint`:

    import oci
    config = oci.config.from_file("oci.cfg")
    queues = oci.queue.QueueAdminClient(config, service_endpoint=server)
    messages = oci.queue.QueueClient(config, service_endpoint=server)
    topics = oci.ons.NotificationControlPlaneClient(config, service_endpoint=server)
    subscriptions = oci.ons.NotificationDataPlaneClient(config, service_endpoint=server)

The queue's `messagesEndpoint` in each answer is this server too, so `QueueClient` needs only the address above.
A publish goes to the client's address, and the topic's `apiEndpoint` is this server as well.

A subscription waits for its confirmation.
When the app creates an HTTPS subscription, the endpoint gets a push with `ConfirmationURL` in its JSON body and the headers `X-OCI-NS-ConfirmationURL`, `X-OCI-NS-State: Pending`, and `X-OCI-NS-MessageType: SubscriptionConfirmation`.
The endpoint reads the `token` and `protocol` from that URL, and the app calls `get_confirm_subscription` with them.
Until then nothing is delivered to that subscription.

## What is served

Queue admin: create, get, list, update, delete, purge, and change compartment for queues; create, get, list, update, and delete for consumer groups; get and list for work requests, with their logs and errors.
Each call that changes something leaves a finished work request, and its id comes back in `opc-work-request-id`.

Queue messages: put, get (a long poll when it waits), update and delete of one receipt or of a batch, stats, and the channels of a queue.

Topics: create, get, list, update, delete, and change compartment.
Subscriptions: create, get, list, update (the retry duration), delete, change compartment, confirm, unsubscribe, and resend the confirmation.
Publish: one message to a topic, sent to each active subscription.

The certificate that checks our signatures is at `/20181201/certificates/oracle.pem`.

## Sign-in

Each signed call carries Oracle's `Signature` header (rsa-sha256, version 1).
The date must be within five minutes of our clock.
The signature must cover the date, the host, and for a body the length, type and digest.
The confirmation and unsubscription links take only their token, and the certificate needs no sign-in.

## Messages and queues

- A message is at most 256 KB, and one put is at most 20 messages and 512 KB.
- A get returns at most 20 messages; the default is 1.
- A get hides what it returns for its visibility time: 0 is a peek, which does not hide it.
- Each get counts one more delivery of the message, and each receipt works only for the last delivery of its message.
- A long poll (`timeoutInSeconds` from 1 to 30) holds no database connection while it waits.
- A retention is from 10 seconds to 7 days, and the default is 1 day.
- A visibility is from 0 to 12 hours, and the default is 30 seconds.
- A queue may dead-letter a message after `deadLetterQueueDeliveryCount` deliveries (0 to 20).
  A message is dead-lettered on the take after its last allowed delivery expires.
- A FIFO queue needs a `channelId` on every message, and one put has one channel.
  A get gives each channel one batch at a time, and a `channelFilter` on a channel with a batch in flight answers 409 `ChannelBusy` at once.
- FIFO deduplication is per channel, from `messageDeduplicationId`, or from the content when `isContentBasedDedupEnabled` is TRUE.
- A consumer group gets its own copy of each new message, and has its own dead letter feed.
  A queue has at most ten consumer groups, and a FIFO queue has none.

## Notifications

- A message is at most 64 KB.
- A push is sent to an https address whose every address is public, as for the other clouds.
- A push that gets no 2xx answer is tried again: once at once, then after 1, 2, 4, 8, 16 and 32 minutes, until the subscription's retry duration is over (2 hours by default).
- Pushes are signed with the server's own key, RSA with SHA-256.
  The signed text is the `X-OCI-NS-Timestamp` value, a newline, and the body.
  The receiver checks it with the certificate at the address above.
- An email subscription needs `CLOUD_TOPIC_EMAIL=true`, as in [the topics and queues](queues.md).

## Not built

- Customer encryption keys, and channel consumption limits.
- The `LARGE_MESSAGES` capability.
- Consumer group filters: their grammar is not known, so a non-empty filter is refused, and an empty one means every message.
- SMS, Slack, PagerDuty and function subscriptions, whose delivery needs the cloud's own services.
- Oracle's rate limits (requests per minute), and its IAM checks. The names are checked by the key's prefixes only.
- Sorting on list calls, and conditional calls (`if-match`), which are refused.
- Reading a dead letter feed through the API. The count and the purge of it are served.
- Tag namespaces: tags are stored as given.

## Not confirmed

These are Oracle's facts that the sources read did not give, and the choices this server makes instead.

- Each success status of each operation as Oracle's own API reference gives it (the page did not render). The official SDK accepted the answers in the recorded run.
- The default of `deadLetterQueueDeliveryCount`, which this server sets to 0 (no dead letter feed is used).
- Which deliveries count toward the dead letter limit: this server dead-letters a message on the take after its `deadLetterQueueDeliveryCount + 1`-th delivery.
- The dedup window of a FIFO queue: default 300 seconds, range 1 to 86400 in this server.
- The default and the largest page of a list call, which this server sets to 100 and 1000, and the default `limit` of a get, which is 1.
- Sort order of the lists: by OCID, or by name for topics.
- The receipt lifetime after its visibility time, and what a stale receipt answers. This server answers `InvalidParameter` 400, and in a batch the entry's error code is the same.
- A get with no channel on a FIFO queue returns the oldest ready message of every channel that has none in flight. Oracle's text says one random channel.
- The signed text and the header names of a push, and which statuses Oracle retries. This server retries any answer but 2xx.
- The response of `resendConfirmation` (this server answers 204), of `unsubscription` (this server answers a short message), and the response body of `update_subscription` (this server answers the delivery policy, as the SDK reads its model).
- The endpoint format of HTTPS, email, and the other protocols, beyond what the SDK documents.
- The name length and character rules of a topic.
- The messageType of a publish: this server defaults to RAW_TEXT when the header is missing.
- The address of the certificate, `/20181201/certificates/oracle.pem`, which is this server's own choice.
- The queue's `messagesEndpoint` format. This server uses its own address, without the `/20210201` part, because the SDK adds it.
