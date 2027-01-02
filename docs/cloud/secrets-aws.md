# Amazon Secrets Manager on our server

This is the Amazon part of the secrets service.
The general setup, the keys and the limits are in [secrets.md](secrets.md).
Nothing here calls Amazon.

## Using it

Make a key that may use secrets, and keep the printed values.

```
python -m app.cloud key add --cloud amazon --secrets ""
```

An empty prefix means every name.
A prefix such as `app-` limits the key to names that start with it.
A key with no secret prefix can use no secrets.

Then point the AWS SDK at the server.
The endpoint, the key and the secret are the only changes.

```python
import boto3

client = boto3.client(
    "secretsmanager",
    endpoint_url="http://127.0.0.1:8200",
    region_name="us-east-1",
    aws_access_key_id="AKIA...",
    aws_secret_access_key="...",
)
client.create_secret(Name="db/password", SecretString="one")
print(client.get_secret_value(SecretId="db/password")["SecretString"])
```

The server signs nothing itself; the SDK signs each call with Signature Version 4, and the server checks it with the key.
The region and the account in ARNs are the server's `CLOUD_REGION` and `CLOUD_ACCOUNT_ID`.

## What works

Every operation of Secrets Manager is answered, except the ones listed under "Refused".

- Secrets: `CreateSecret`, `DescribeSecret`, `UpdateSecret`, `DeleteSecret`, `RestoreSecret`, `ListSecrets`.
- Values: `GetSecretValue`, `PutSecretValue`, `BatchGetSecretValue`, `ListSecretVersionIds`, `UpdateSecretVersionStage`.
- Tags: `TagResource`, `UntagResource`.
- Passwords: `GetRandomPassword`.

A secret is found by its name, by its full ARN, or by a partial ARN.
A name may use letters, digits and `/_+=.@-`.
A value is a string of up to 65536 characters, or binary of up to 65536 bytes, sent as base64.

Versions have the labels `AWSCURRENT`, `AWSPREVIOUS` and any other name you give.
When a put moves `AWSCURRENT`, the old current version becomes `AWSPREVIOUS`.
A version with no label is deprecated.
The server keeps the 100 most recent versions and every version of the last 24 hours, and removes other deprecated versions.

A `DeleteSecret` call sets a deletion window of 7 to 30 days, 30 by default, or removes the secret at once with `ForceDeleteWithoutRecovery`.
A secret scheduled for deletion can only be described or restored until its time is up; every other call is refused.
When its time is up, it is not readable, and the background loop removes it.

A `ClientRequestToken` of 32 to 64 characters is the id of the version it makes.
Sending the same token with the same value again returns that version, as a retry should.
Sending the same token with another value is refused with `ResourceExistsException`.

## Refused

These parts need a service this server does not have.
Each is refused with `InvalidRequestException` and a plain sentence, and nothing is accepted and ignored.

- Customer keys: a non-empty `KmsKeyId`.
- Replicas in other regions: `AddReplicaRegions`, `ReplicateSecretToRegions`, `RemoveRegionsFromReplication`, `StopReplicationToReplica`, and `ForceOverwriteReplicaSecret` set to true.
- Sharing with other accounts: `CrossAccountPrimaryARN`, `AssociateCrossAccountReplica`, `DisassociateCrossAccountReplica`.
- Rotation: `RotateSecret`, `CancelRotateSecret`, `RotationToken`.
- Resource policies: `PutResourcePolicy`, `GetResourcePolicy`, `DeleteResourcePolicy`, `ListResourcePolicies`, `ValidateResourcePolicy`.

A secret's `OwningService` and `PrimaryRegion` are never set.

## Errors

A call that fails gets the JSON body `{"__type": ..., "Message": ...}` and the `x-amzn-errortype` header, with the status of Amazon's error.

- `ResourceNotFoundException`: no such secret or version, or a secret whose time is up.
- `ResourceExistsException`: a name already taken, or a token reused with another value.
- `InvalidRequestException`: a secret scheduled for deletion, or a refused part.
- `InvalidParameterException`: a value that is wrong for the secret, such as a bad name character or a tag key given twice.
- `ValidationException`: a missing parameter, or one of the wrong type or length.
- `AccessDeniedException`: the key's prefix does not cover the name.
- `InvalidNextTokenException`: a next token that is changed, or that was made for another list.
- `InvalidAction`: an operation name that does not exist.

A key outside its prefix learns nothing about a secret: the prefix is checked before the secret is looked up.
Lists show only the names the key may see.

## Limits

- A secret string or binary value: 65536 characters or bytes.
- Description: 2048 characters. Name: 512 characters. Tag key: 128. Tag value: 256.
- `ListSecrets` and `ListSecretVersionIds`: at most 100 per page.
- `BatchGetSecretValue`: 20 names, or 20 per page with filters.
- Filters: 10 per call, 10 values per filter.

## Not confirmed

These points are not stated on the Amazon pages that were read, or the pages disagree with what we need.
The choice made here is given after each.

- `ListSecrets` default `MaxResults`: this server uses 100.
- `ListSecrets` default `SortOrder`: this server uses ascending. The page says only that the default sort is by created date.
- Filter matching: the page does not say whether a filter matches a prefix or a part. This server matches a prefix, and `all` checks the name, the description, and the tag keys and values.
- `last-accessed-date` sorting: this server does not track access, so it sorts by created date.
- `ListSecretVersionIds` default `MaxResults` (100 here) and order (oldest first here).
- `BatchGetSecretValue` default `MaxResults` (20 here) and order of names (by name here).
- The error body field `Message`: the SDK reads it, but the exact Amazon field was not checked on a page.
- Which code Amazon sends for a bad type or length (`ValidationException` here) and for bad JSON (`SerializationException` here).
- Maximum number of tags per secret: none is stated, and this server sets no limit.
- When Amazon removes a deprecated version: this server applies the 100 and 24-hour rule at each put, and hides the version from reads at once.
- Reuse of a force-deleted name: this server allows it once the row is removed by the background loop.
- Moving a label that is on another version: this server refuses it unless `RemoveFromVersionId` names that version. Amazon's rule was not confirmed.
- `AWSPENDING` and other labels: only the label names are seen; their meaning during rotation was not checked, and rotation is refused.
- `TagResource` and `UntagResource` answer `{}`; Amazon's answer is an empty body.
- The `X-Amz-Security-Token` header: the server requires it to be signed like any `x-amz-` header, but it does not check it against a session, and Amazon's rule was not read.
- `GetRandomPassword`: the default length (32) and the default punctuation set come from the Amazon page. `RequireEachIncludedType` defaults to true, as the page says.

## Checking it

`tests/live/cloud_secrets_aws.py` runs the boto3 client against a running server and prints each check that passes.
It makes and deletes its own secrets.
Passed with the official client (boto3 1.45.11) on 2027-01-02: 15 of 15 checks, against our server on localhost.

```
AWS_SECRETS_URL=http://127.0.0.1:8200 AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... \
  uv run --with boto3 python tests/live/cloud_secrets_aws.py
```

The unit tests are in `tests/cloud/test_secrets_aws.py`.
