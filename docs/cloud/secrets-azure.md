# Azure Key Vault secrets on this server

This page is about the Azure part of the secrets service in `python -m app.cloud`.
The base page is [secrets.md](secrets.md).

## What it does

The server answers the Key Vault secret calls of Azure's data plane, at the address the client is given.
An app that uses the official `azure-keyvault-secrets` client changes only the vault address and the credentials.
Azure calls reach the server at `/secrets` and `/deletedsecrets`.
Sign-in reaches it at `/{tenant}/oauth2/v2.0/token` and `/{tenant}/oauth2/v2.0/.well-known/openid-configuration`.

Azure secrets are kept apart from the secrets of the other clouds.
A secret made through Azure's calls is not seen through Amazon's or Google's.

## Setup

1. Make a client for the app with `key add --cloud azure --secrets PREFIX`.
   An empty prefix lets the client use every name.
   The command prints the tenant id, the client id and the client secret once.
2. Put them in the app's environment, with `AZURE_AUTHORITY_HOST` set to the server's address.
3. Set `CLOUD_PUBLIC_URL` to the address the app reaches.
   It is used in the ids, the challenge and the sign-in address.
4. Azure's client sends its token over https only.
   Set `CLOUD_TLS_CERT` and `CLOUD_TLS_KEY` (both or neither) to make the server listen with TLS.

## Calls

Every operation of the data plane is answered, for the api-versions `2026-04-01`, `2025-07-01`, `7.6`, `7.5`, `7.4`, `7.3`, `7.2`, `7.1` and `7.0`.

- Set, get (latest or by version id, also with a trailing slash), update the attributes and tags, delete, list, list versions.
- Backup and restore of a secret with all its versions.
- Deleted secrets: list, get, recover and purge.
- Paging with `maxresults` (1 to 25, 25 by default) and `nextLink`.
- Attributes `enabled`, `nbf` and `exp`, tags and `contentType`.

Deleting a secret keeps it for 90 days, and it can be recovered until then.
Its name stays taken until it is recovered or purged.
Each set adds a version.

## Rules

- A key sees and uses only the names that start with its prefix.
  Other names get `403 Forbidden`, and lists show only what the key may see.
- A name has letters, digits and dashes only, up to 127 characters.
- A value is up to 25 KB, and has no NUL character.
- Tags: up to 15, each name and value up to 512 characters.
- `contentType` is up to 255 characters.
- A disabled version cannot be read from its `nbf` on, and a version past its `exp` cannot be read.
  The same checks run at each read, so nothing is read past its time.
- A backup is refused while a version cannot be read, so that no value leaves the server past its time.
- The backup blob is made and opened by this server only, with a key derived from `CLOUD_SECRET`.
- Values, tags and tokens are never written to a log or an error.

## Not built, and how it is refused

The data plane has no parts that need another Azure service, so nothing is refused for that reason.
Access policies, RBAC roles, firewalls, managed identities and customer keys are not modelled.
Whether a key may use a name is the only permission check.
`outContentType` on a get is ignored, because it only applies to certificates.

## Not confirmed

These points were not confirmed from Microsoft's pages, and the choices below are ours.

- Error codes: `SecretNotFound` (404) for a missing, deleted or purged secret or version.
  `ObjectIsDeletedButRecoverable` (409) for a set or restore onto a deleted name.
  `Conflict` (409) for a restore onto a name in use, and for two changes at once.
  `BadParameter` and `BadArgument` (400), `Forbidden` (403), `NotFound` (404) for an unknown address.
- The name length limit of 127 characters.
- A read of an expired version is refused here.
  Microsoft's text says a get works outside the `nbf` and `exp` window; this server follows the owner's rule that nothing is read past its time.
- A disabled version's read is refused with `Forbidden`.
- The delete answer leaves out the value, which Microsoft's bundle type allows but does not require.
- The order of the versions list, which is oldest first here.
- The format of `nextLink` and of the `$skiptoken`, which is opaque here; a changed token is refused.
- The format of the backup blob, which is this server's own.
- No ETag, `If-Match` or idempotency token exists in the secrets data plane as far as the facts file found; none is checked.
- The client's TLS trust option for a self-signed certificate (`connection_verify`) and the identity library's `authority` argument were not checked against their sources.
- The live script `tests/live/cloud_secrets_azure.py` was written, not run.
