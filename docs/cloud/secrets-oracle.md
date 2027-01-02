# Oracle Vault secrets

Our server answers the Oracle Vault secrets calls of the official OCI Python SDK.
It serves two APIs on the same address: the management API at `/20180608` (`oci.vault.VaultsClient`) and the retrieval API at `/20190301` (`oci.secrets.SecretsClient`).
Nothing here calls Oracle.

Read [the secrets service](secrets.md) first for setup, and for the keys that all four clouds share.

## What works

- All 13 management operations: create, get, list, update, schedule and cancel deletion of a secret, schedule and cancel deletion of one version, change compartment, get a version, and list versions.
- All 3 retrieval operations: get a bundle by id, get a bundle by name, and list bundle versions.
- Lists take filters (name, vault, lifecycle state), sorting and paging.
- Every change locks the secret.
  `if-match` with an old etag gets 412, so of two changes sent at once only the first one lands.
- Values are encrypted with the server's secret, and a copied row does not open.
- Generated values: a passphrase, an SSH key and random bytes, when the create or update asks for them.
- Rules: the expiry rule (a version interval, an absolute expiry, and blocking retrieval on expiry) and the reuse rule.
- Requests must be signed the way the SDK signs them: HTTP signature version 1, rsa-sha256, with the body hash checked against the body.

## Refused with Oracle's own error

These need a service this server does not have, so they get `501 MethodNotImplemented` and a plain sentence.

- `rotate_secret` and `cancel_secret_rotation`, and a `rotationConfig` on create or update: rotation needs a function or an Autonomous Database as its target.
- A `replicationConfig`: replicas in other regions.
- A `secretTemplate` in a generation context.

## Setup

Make a key with the server running:

```bash
python -m app.cloud key add --cloud oracle --secrets app-
```

The output is shown once.
Its first lines are the config values, with `endpoint` set to this server, and after them is the private key in PEM form.
Save the private key to a file.
Save the config lines to a config file and add a `key_file=` line that names that file.

Then point the SDK at the server:

```python
import oci

config = oci.config.from_file("oci-config.ini", "DEFAULT")
vaults = oci.vault.VaultsClient(config, service_endpoint="http://127.0.0.1:8200")
secrets = oci.secrets.SecretsClient(config, service_endpoint="http://127.0.0.1:8200")
```

The `region` line is required in the config even though the address is set by hand.

## Keys and prefixes

- `--secrets app-` lets the key use only secrets whose name starts with `app-`.
- `--secrets ""` lets the key use every secret.
- A key with no prefix can list nothing and change nothing.
- A list shows only the secrets the key may see.
- A call on a secret outside the prefix gets `403 NotAuthorized`.

## How the values are kept

- The value of each version is sealed with the server's secret, the secret number and the version number.
- The `keyId` and `vaultId` you send are kept as text.
  There is no key or vault service here, so they are not checked, and values are not encrypted with your key.
- Each secret's name is unique within its vault.
- A version scheduled for deletion is readable until its time.
  At that time the background loop clears its value, and it is no longer readable.
- A secret scheduled for deletion is removed by the loop at its time, with all its versions.
- A secret pending deletion cannot be changed, and its value is not given out.

## Limits

- Secret and version names: 255 characters, no NUL character (the length is not confirmed).
- Description: 512 characters (not confirmed).
- A value: 25 KB once decoded (unit not confirmed).
- Deletion time: 1 to 30 days from now, for a secret and for a version (the version window is not confirmed).
- Absolute expiry of a secret: 1 to 365 days from now.
- Version expiry interval: `P1D` to `P90D` (the format is not confirmed).
- A `limit` on a list: 1 to 1000, default 50 (not confirmed).
- A retry token is good for 24 hours.
- A passphrase: 1 to 256 characters, default 32, from letters, digits, `#`, `_` and `-` (not confirmed).
- Random bytes: 512 or 1024 bytes (not confirmed).
- An SSH key is a PKCS#8 PEM RSA key (the format is not confirmed).

## Not confirmed

- Success codes: every successful call gets `200` (the SDK accepts any 2xx, and the exact codes are not confirmed).
- The etag header: we send `etag` on secret replies.
- Errors for a secret pending deletion: changes get `409 Conflict`, and retrieval of its value gets `404`.
- Errors for expired content: `403 NotAllowed`.
- A version number that does not exist: `404`.
- `currentVersionNumber` in an update: a different number gets `409 Conflict`.
- A create without content and without a generator gets `400 InvalidParameter`.
- Paging tokens are sealed offsets, and their format is not confirmed.
- `LATEST` is the highest version number that can still be read.
  The meanings of `PREVIOUS` and `DEPRECATED` beyond their names are not confirmed, and `PREVIOUS` moves to the version that was current before.
- A retry token used after its secret was removed starts a new secret.
- Signature padding: the server checks RSA-SHA256 with PKCS#1 v1.5 padding.
  The cloud's docs do not confirm that padding, and the SDK's signer does not name it in the files we read.
- `Retry-After` on `429` or `503` is not sent.

## Live check

`tests/live/cloud_secrets_oracle.py` runs the SDK against an address and keys from the environment.
Its header says which variables to set.
It passed with the official client (oci 2.195.1) on 2027-01-02, all 12 checks.
