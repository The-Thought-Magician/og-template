# Amazon SNS topics and subscriptions

The server answers the Amazon SNS calls of the official AWS SDKs, such as boto3, on the same address as its queue and secrets calls.
An app switches to it by changing the address and the keys.
Each call is a form post to `/`, signed with AWS Signature Version 4 for the service `sns`.

See [queues.md](queues.md) for the setup, the keys and the limits that all four clouds share.

## Operations served

- Topics: CreateTopic, DeleteTopic, ListTopics, GetTopicAttributes, SetTopicAttributes.
- Tags: TagResource, UntagResource, ListTagsForResource.
- Subscriptions: Subscribe, ConfirmSubscription, Unsubscribe, ListSubscriptions, ListSubscriptionsByTopic, GetSubscriptionAttributes, SetSubscriptionAttributes.
- Messages: Publish, PublishBatch.

## Subscribers

- SQS: a queue of this server, with the queue's own rules for dedup, groups and size.
- https: an address that is https, and public unless `CLOUD_PUSH_LOCAL` is on.
- http: only with `CLOUD_PUSH_LOCAL`, because it is not https.
- email and email-json: only with `CLOUD_TOPIC_EMAIL`, which is off and not yet wired to the mail sender.

An https, http or email subscriber gets nothing until it confirms.
The confirmation token is valid for two days.

## Refused, and why

Each refusal says its reason in one sentence, with the code `InvalidAction` for an operation and `InvalidParameter` for an attribute or a protocol.

- SMS: the 11 SMS operations, and the protocols `sms` and a phone number in Publish. This server has no carrier.
- Mobile push: the 10 platform and endpoint operations, the protocol `application`, and `TargetArn`. This server has no APNs, FCM or ADM account.
- Data protection policies: the 2 operations, and the `DataProtectionPolicy` attribute. AWS closed them to new customers.
- Access policies: AddPermission, RemovePermission, and the `Policy` attribute. Limit a key with its `--queues` prefix instead.
- Customer keys: `KmsMasterKeyId`.
- Lambda and Firehose: the protocols `lambda` and `firehose`, and `SubscriptionRoleArn`.
- Delivery status feedback: the `*FeedbackRoleArn` and `*FeedbackSampleRate` attributes, which write CloudWatch Logs.
- X-Ray: `TracingConfig` set to `Active`. Only `PassThrough` is kept.
- Archives and replay: `ArchivePolicy` and `ReplayPolicy`.
- Throttling: `throttlePolicy` in a delivery policy.

## Messages

- Each notification is signed with SNS's version 2 format, RSA with SHA-256, over the fields in the order the Developer Guide gives.
- The signing certificate is ours. It is served at `/sns/certificate.pem`, and the envelope names it in `SigningCertURL`. A receiver that checks against AWS's certificates refuses our signature.
- Raw delivery sends the message text alone. For SQS, the message attributes arrive as SQS attributes.
- A message attribute has one of the types String, String.Array, Number or Binary. A publish has at most 10 attributes (not confirmed, see below).
- A subscription filter policy matches attributes or, with `FilterPolicyScope` set to `MessageBody`, the body. It supports exact values, `anything-but`, `prefix`, `suffix`, `equals-ignore-case`, `numeric`, `exists`, nested keys and `$or`. `ip-address` is refused.
- A FIFO topic takes only SQS FIFO subscribers. A repeat of a deduplication id inside the queue's window is accepted and not delivered.
- With `ContentBasedDeduplication` on, the id is the SHA-256 of the message text.
- A delivery policy sets the retries of an https push: `numRetries`, `numNoDelayRetries`, `minDelayTarget` and `maxDelayTarget`, and `headerContentType`.
- A dead letter queue is set with `RedrivePolicy` on a subscription. It must be a standard queue of this server. A push that fails for good goes there.

## Limits

- A message and its attributes are at most 256 KiB, or up to 1 MiB with `MaximumMessageSize`.
- A batch of 10 entries, with a total no larger than the topic's maximum size.
- A push is sent only to an https address whose every address is public, unless `CLOUD_PUSH_LOCAL` is on.
- A push follows no redirect, reads at most 64 KB of the answer, and waits at most 10 seconds.
- Retries, backoff and dead letters follow the delivery policy.
- Rate limits of AWS are not enforced.

## Example with boto3

```python
import boto3

sns = boto3.client(
    "sns",
    endpoint_url="https://cloud.example.internal:8200",
    region_name="us-east-1",
    aws_access_key_id="AKIA...",  # the key the server printed
    aws_secret_access_key="...",
)
```

Use https in production.
The client then needs a certificate it trusts, or `verify=` set to the server's certificate.

## Live check

The script runs the official boto3 client against a running server, and prints `passed` or `FAILED` for each step.
It starts a receiver on 127.0.0.1 for the pushes, so the server needs `CLOUD_PUSH_LOCAL=true`.

```bash
uv run --with boto3 --with cryptography python tests/live/cloud_topics_amazon.py
```

Set `AWS_SNS_URL`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` first.
Passed with the official client (boto3 1.45.11) on 2027-01-02: all 17 checks, against our server on localhost.
That includes the XML namespace and the ResponseMetadata element, and the empty TagResourceResult and UntagResourceResult that the official model requires.

## Not confirmed

- The literal `pending confirmation` that Subscribe returns for an unconfirmed subscription is not in the pages read.
- The shape of the backoff in a delivery policy is approximate: linear and arithmetic grow by the minimum, exponential and geometric double up to the maximum. The three-stage policy of SNS is not kept.
- A 3xx answer from an endpoint: SNS's rule is not found, so here it is a failed try.
- The full JSON of a SubscriptionConfirmation and a Notification: only the fields in the facts file are sent, and no others are added.
- The 10-attribute cap per publish: it comes from AWS's own docs, not from the pages read for this part.
- The 100-character cap on DisplayName: not found in the pages read.
- A FIFO publish with no subscriber returns the sequence number `0`.
- The final cancellation message that SNS sends on an unauthenticated Unsubscribe is not sent here.
- A standard topic's ordering and exactly-once behaviour: not found in the pages read.
- The filter policy size cap and the numeric cap for nested combinations: not found in the pages read.
