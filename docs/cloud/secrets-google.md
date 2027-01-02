# Google Secret Manager calls

Our server answers the Secret Manager calls of Google's REST API, version v1.
An app that uses `google-cloud-secret-manager` reaches it by setting the endpoint and the credentials.
The calls are the same as Google's for the secrets, versions, backups, operations and locations.
Nothing here calls Google.

For the shared setup, keys and limits, see [the secrets service](secrets.md).

## Connect the official client

gRPC is not served, so the client must use REST.
The endpoint must start with `http://` or `https://`, because the client adds `https://` to a bare address.

```python
from google.cloud.secretmanager_v1 import SecretManagerServiceClient
from google.oauth2 import service_account

credentials = service_account.Credentials.from_service_account_file("key.json")
client = SecretManagerServiceClient(
    client_options={"api_endpoint": "http://127.0.0.1:8200"},
    transport="rest",
    credentials=credentials,
)
```

The key file comes from `python -m app.cloud key add --cloud google --secrets app-`.
Its `token_uri` is our `/google/token`, so the client trades a signed grant for a token of ours, which lasts one hour.
Self-signed tokens, whose audience is `https://secretmanager.googleapis.com/`, are accepted too.

## Secrets

Each cloud has its own secrets, so a secret made here is not seen through Amazon's or Azure's calls.
Secrets are either global (`projects/{project}/secrets/{id}`) or regional (`projects/{project}/locations/{location}/secrets/{id}`).
The global and regional secrets with the same id are different secrets.

- Create, get, list, update (with an update mask), and delete a secret.
- Add a version, and get, list, access, enable, disable and destroy versions.
- `latest` and a version alias name a version when a call takes a version.
  The alias is set with `versionAliases` on an update.
- Labels and annotations are kept.
- `ttl` and `expireTime` end a secret: it cannot be read after that time, and the background loop removes it.
- `versionDestroyTtl` makes a destroy disable the version first, and the value goes when the time comes.
- Deleting a secret removes it and its versions at once.
  Its name can be used again straight away.
- Etags: a change with an etag that is not the current one is refused with `ABORTED` (409).
  Without an etag the change goes through.
- Pages: `pageSize` and `pageToken` work on every list.
  A page token from one list is refused by another list.
- `filter` takes a small part of Google's filter syntax: `field = value`, `!=`, `:` (contains, or `*` for set), `<`, `<=`, `>`, `>=`, with `AND`, `OR`, `NOT` or `-`, and parentheses.
  Times compare as times, and a word with no comparison is refused.
- A key sees only the secrets whose names start with its prefix.
  A call on another name is refused with `PERMISSION_DENIED` (403), and a list shows only the secrets it may see.

Payload data is at most 64 KiB.
A `dataCrc32c` that does not match the data is refused.
The data may be sent in standard or URL-safe base64, and it is sent back in standard base64.

## Backups, operations and locations

Backups are regional, so they live under a location.
A backup keeps a copy of the secret and its versions, encrypted under the backup's own ids.
Restoring a backup makes a new secret with the id and in the parent that the call gives.

- `create`, `get`, `list`, `update` (labels only), `delete` and `restore` a backup.
- A call that changes a backup answers with an operation that is already done.
  Read it with `operations.get` or `list`.
  Cancelling a done operation is refused with `FAILED_PRECONDITION` (400).
- The only location is the server's own region, `CLOUD_REGION`.
  Any other location answers `NOT_FOUND`.
- Locations are listed and read with `locations.list` and `locations.get`.

## Refused on purpose

These are refused with `UNIMPLEMENTED` (501) and a plain sentence.
The facts need a service this server does not have.

- Customer managed keys, in a replication or a restore.
- Replicas in chosen locations (`userManaged` replication).
- Rotation, and managed rotation with Cloud SQL (`rotateSecret`, `enableManagedRotation`).
- Pub/Sub topics, and the rotation field that sends to them.
- Resource Manager tags.
- Access policies (`getIamPolicy`, `setIamPolicy`, `testIamPermissions`).

## How it is kept

- A secret is a row in `cloud_secrets` with the cloud `google`.
  Its scope is `projects/{project}` for a global secret and `projects/{project}/locations/{location}` for a regional one.
- A version is a row in `cloud_secret_versions`, with its value encrypted to its secret and version.
  A destroyed version has no value.
- A backup is a row in `cloud_secrets` in the scope `.../backups`, and its versions are copied with their own encryption.
- An operation is a row in `cloud_secrets` in the scope `.../operations`.
  It holds the operation as it was answered, and the secret it concerns, so a key sees only its own operations.
- A delayed destroy keeps a time in the version's settings.
  The background loop clears the value when that time comes, and a read treats the version as destroyed after it.

## Not confirmed

These points are not in the facts file, or the facts file could not confirm them.
The choices made here are the simplest that the official client accepts.

- Not confirmed: the success status code per call (200 is used) and the error status per case, such as 409 for an etag mismatch, and 404 for a missing secret.
- Not confirmed: the etag text. Here it is a hex digest that changes with the resource.
- Not confirmed: the exact filter syntax. The subset above is what the server reads.
- Not confirmed: the label and annotation rules. The facts file gives a regex with `\p{Ll}` and `\p{Lo}`, which this server reads as letters, digits, `_` and `-`.
- Not confirmed: which base64 alphabet Google's client sends. Both are read, and standard is sent back.
- Not confirmed: whether a secret id must be unique per project or per location. Here a global and a regional secret may share an id.
- Not confirmed: whether `latest` skips disabled versions. Here it is the highest version number, as the facts say "most recently created".
- Not confirmed: whether enabling a version cancels its delayed destroy. Here it does.
- Not confirmed: what a disabled or destroyed version's access answers. Here it answers `FAILED_PRECONDITION` (400).
- Not confirmed: the page size the server uses when none is given. Here it is 1000 for secrets and versions, and 50 for backups.
- Not confirmed: the exact time text. Times are written in UTC with up to microseconds.
- Not confirmed: the `expireTime` rule from `ttl`. Here `expireTime` is now plus `ttl`, and an `expireTime` in the past is refused.
- Not confirmed: whether unknown query values are refused. Here they are ignored, and unknown fields in a JSON body are refused.
- Not confirmed: a backup's list default order. Here it is newest first.

## Checks

`tests/live/cloud_secrets_google.py` runs the official client against a running server.

Tested with the official client: google-cloud-secret-manager 2.34.0 on 2027-01-02, 41 checks passed.
It covers each method of the two client classes that this server answers, and prints what passed.
The refused calls are checked to be refused with their status.

```bash
GOOGLE_SECRETS_ENDPOINT=http://127.0.0.1:8200 GOOGLE_KEY_FILE=key.json \
  uv run --with google-cloud-secret-manager python tests/live/cloud_secrets_google.py
```

The unit and request tests are in `tests/cloud/test_secrets_google.py` and `tests/cloud/test_secrets_google_units.py`.
