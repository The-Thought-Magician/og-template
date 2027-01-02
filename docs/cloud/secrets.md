# Secrets service for the four clouds

Our own server answers the secrets calls of Amazon Secrets Manager, Google Secret Manager, Azure Key Vault and Oracle Vault.
It runs with the queue and schedule server, `python -m app.cloud`, on one port.
An app that uses the cloud's official Python client switches to it by changing only the address and the keys.
Nothing here calls a real cloud.

Each cloud has its own secrets.
A secret made through Amazon's calls is not seen through Google's.

The service for each cloud is described in its own page:

- [Amazon Secrets Manager](secrets-aws.md)
- [Google Secret Manager](secrets-google.md)
- [Azure Key Vault](secrets-azure.md)
- [Oracle Vault](secrets-oracle.md)

## Setup

Set these in the environment of the server.

- `CLOUD_SECRET`: a long random text that encrypts the keys and the values.
  Without it the server does not start.
- `CLOUD_PORT`: the port, 8200 by default.
- `CLOUD_REGION`: the region the Amazon calls are signed for.
- `CLOUD_PUBLIC_URL`: the address the clients reach the server at, such as `https://cloud.example.com`.
  Key files, challenges and ids show it.
  By default it is the local address, `http://127.0.0.1:8200`.
- `CLOUD_TLS_CERT` and `CLOUD_TLS_KEY`: a certificate and its key, for https.
  Give both or neither.
  Azure's client sends tokens over https only, so Azure needs these.

## Keys

A key is made once and its secret is shown once.

```bash
python -m app.cloud key add --cloud amazon --secrets app-
python -m app.cloud key add --cloud google --secrets app-
python -m app.cloud key add --cloud azure --secrets app-
python -m app.cloud key add --cloud oracle --secrets app-
python -m app.cloud key list
python -m app.cloud key remove <key id>
```

- Amazon: an access key id and secret, as before.
- Google: a service account key file whose `token_uri` is our `/google/token`.
  Only the public key is kept.
- Azure: a tenant id, a client id and a client secret.
  The secret is kept encrypted, so the server can check it.
- Oracle: the config values and a private key.
  Only the public key is kept.
  Save the private key to a file and point the config's `key_file` at it.

`--secrets PREFIX` limits a key to secrets whose names start with that prefix.
`--secrets ''` allows every name.
Without it the key can use no secrets.
Keys made before this change are Amazon keys that can use no secrets.

Removing a key stops its tokens at once.

## Tokens

Google and Azure access tokens are signed by the server.
Each lasts one hour, names its cloud and its key, and is refused by the other cloud.
The signing key is derived from `CLOUD_SECRET` for tokens alone.

## Limits

- gRPC is not served.
  Google's client works with `transport="rest"`, and the official client's default is gRPC, so pass `transport="rest"`.
- The parts that need another cloud service are refused with that cloud's own error and a plain sentence.
  Examples are customer managed keys, rotation functions, topics, replicas in other regions, and access policies.
  Nothing of that kind is accepted and then ignored.
- A secret that is scheduled for deletion cannot be read, even before the background loop removes it.
  The same holds for a secret past its time, except in Azure, where the expiry time is only information.
- A Google key that is limited to a prefix can still learn that a backup name is taken by another prefix.
- Two changes to one secret at once do not both succeed, because each change locks the secret's row.

## Check it

Each `api/tests/live/cloud_secrets_*.py` runs the cloud's official Python client against this server; its first lines name the settings.
On 2027-01-02 `cloud_secrets_azure.py` passed with azure-keyvault-secrets and azure-identity (not pinned), 10 checks.
All four passed on 2027-01-01: Amazon 15 checks, Google 41, Azure 11 and Oracle 12.
None was run against a real cloud.

## Not confirmed

- The error body of the Amazon JSON calls (`__type` and `Message`) is as the Secrets Manager client reads it, but the fetched pages did not show it.
- All Azure keys of one server have the same tenant id, made from `CLOUD_SECRET`, because the client checks the tenant before it signs in.
  The real Key Vault 401 error code `Unauthorized` is not confirmed.
- The Oracle fingerprint is the MD5 of the public key in DER, as the key file is made; the client checks only its format.
- The environment name of the Amazon endpoint for this service is not confirmed.
