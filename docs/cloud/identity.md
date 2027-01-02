# Identity calls of the new cloud services

This part answers the identity calls of four clouds on this machine, on the server's own port.
Each cloud's official client works against it by changing only the address and the keys.
The Amazon live check passed on 2027-01-02 (see [identity-amazon.md](identity-amazon.md)); the other clouds are tested with a fake, not live.

## What is answered

- Amazon Cognito: user pools, app clients, users, groups, sign-in with a password, software token
  (TOTP) codes, refresh tokens, sign-out, identity pools and their identities.
  See `identity-amazon.md`.
- Google Identity Platform: accounts, sign-in with email and password, TOTP second factors, codes
  by mail, lockout, and the token service.
  See `identity-google.md`.
- Microsoft Entra: applications, their client secrets, and the client-credentials token endpoint
  for Graph.
  Graph users, groups and service principals are refused until the Graph OpenAPI is read.
  See `identity-azure.md`.
- Oracle IAM: users, groups, memberships, policies, API keys, auth tokens, passwords and MFA.
  See `identity-oracle.md`.

## How a call is routed

The server asks `claims` in `app/cloud/identity/__init__.py` before the secrets and queue calls.
The order is Amazon, Google, Entra, Oracle.
Each address test is exact, so a call lands in one cloud only.

## Settings

Each value is off or safe by default.

| Name | Default | Meaning |
| --- | --- | --- |
| `IDENTITY_ENABLED` | false | Off refuses every identity call of the four clouds, in each cloud's own error shape, before anything is read or counted. |
| `IDENTITY_AMAZON_EMAIL` | false | Codes go by mail through the app's sender; off refuses such calls. |
| `IDENTITY_GOOGLE_ENABLED` | false | Off refuses every Identity Platform call. |
| `IDENTITY_GOOGLE_EMAIL` | false | Codes by mail for Identity Platform. |
| `IDENTITY_AZURE_ENABLED` | false | Off refuses every Entra identity call. |
| `IDENTITY_AZURE_TOKEN_SECONDS` | 3600 | Life of an Entra access token, 60 to 86400. |
| `CLOUD_IDENTITY_ORACLE_ENABLED` | false | Off refuses every Oracle IAM call. |

The other limits (lock tries and minutes, refresh days, pool limits, policy size) are in each
part's settings file and docs.

## Keys

Every option of `key add` is in [keys.md](keys.md).
A key made with `--identity PREFIX` sees only the identity names that start with the prefix.
Without it, the key sees no identity names.

## Tables and migration

All identity tables are in migration `a3d9e52cb7f4`, which revises `f2c8d41ba6e3`.
Oracle's tables are `cloud_oci_*`; Google's are `cloud_identity_*`.
Codes and sessions that ended more than a day ago are removed by the background loop.

## Switch

The identity calls are served only when `IDENTITY_ENABLED=true`.
With it off, each call is refused in its cloud's own error shape, and nothing is read or counted.

## Not confirmed

- Exact error names and shapes of the cloud services are marked in each part's docs.
- Graph users, groups and service principals are not built.
- Entra sign-in of people is not built.
- The error names of a switched-off call (Cognito `ServiceUnavailableException` 503, Identity Platform `UNAVAILABLE` 503, Entra `ServiceNotAvailable` 503, OCI `NotFound` 404) are this server's own choice, not the clouds' documented names.
