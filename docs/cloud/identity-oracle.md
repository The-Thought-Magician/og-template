# Oracle Cloud IAM calls on this server

This is the identity part of our own cloud for Oracle: users, groups, memberships, policies, credentials and MFA TOTP devices, on the cloud's own `/20160918` calls.
The cloud's official Python client (`oci.identity.IdentityClient`) works against it by changing only the address and the keys.
It was written from the official Oracle Python SDK source.

## Status

Tested with a fake. The live check passed with the official client (oci 2.195.1) on 2027-01-02.

## Switch it on

The service is off by default.
With it off, every call on `/20160918/` is refused with a 404 and the plain sentence "The identity service is not switched on for this server."

| Setting | Default | What it does |
|---|---|---|
| `CLOUD_IDENTITY_ORACLE_ENABLED` | `false` | Turns the calls on. |
| `CLOUD_IDENTITY_ORACLE_LOCK_FAILURES` | `10` | Wrong TOTP codes in a row before the device is locked. |
| `CLOUD_IDENTITY_ORACLE_LOCK_MINUTES` | `15` | How long a locked device stays locked. |
| `CLOUD_IDENTITY_ORACLE_AUTH_TOKEN_DAYS` | `180` | Days an auth token lasts. The cloud's own default is not confirmed. |
| `CLOUD_IDENTITY_ORACLE_POLICY_STATEMENTS_MAX` | `100` | Statements allowed in one policy. |
| `CLOUD_IDENTITY_ORACLE_POLICY_STATEMENT_CHARS` | `2000` | Characters allowed in one statement. |

The keys are made the same way as the other Oracle keys, with `--identity PREFIX`.
A key sees and changes only the names that start with its prefix, and a key without a prefix sees no names at all.

## What each call does

- Users: create, get, list (with `compartmentId`, `name`, `page` and `limit`), update, delete, state (blocked or not) and capabilities.
- Groups: create, get, list, update, delete.
- Memberships: add a user to a group, get, list, remove.
  A second add of the same pair is a 409.
- Policies: create, get, list, update, delete.
  Each statement is read into a small tree (verb, subject, verbs, location, condition) and refused if it does not have that shape.
  The statements are kept as written and are never run.
- API keys: upload an RSA public key of 2048 to 4096 bits, list, delete.
  An uploaded key is also a key of the keys table, so the cloud's signature check accepts calls signed with it.
  The key inherits the identity prefix of the key that uploaded it.
- Auth tokens: create (shown once), list (never shows the token), update the description, delete.
- Customer secret keys: create (the secret shown once), list, update the name, delete.
- SMTP, Swift and OAuth client credentials: create (the secret shown once), list, update the description, delete.
  An OAuth update with `isResetPassword` true makes a new secret and the old one stops working.
- Database credentials: create with the password the caller sends (it is hashed and never sent back), list, delete.
- Console password: create or reset (shown once), and get the information (never the password).
- MFA TOTP device: create (one per user), generate the seed (shown once), activate with six digits, list, get, delete.

## How the secrets are kept

- A console password and a database password are hashed with the app's own hasher (`app.auth.passwords`).
- A token, a secret and an OAuth password are random, and only their SHA-256 is kept.
- The MFA seed is sealed with the server's key and bound to its device row, so a copied row does not open.
- A code counts once: a time step that was accepted is not accepted again.

## Lockout

A wrong code adds one to the device's count, and the count is kept even though the call is refused, so a guesser cannot undo it by trying again.
At `CLOUD_IDENTITY_ORACLE_LOCK_FAILURES` wrong codes, the device is locked for `CLOUD_IDENTITY_ORACLE_LOCK_MINUTES`.
While locked, every activation is refused with 429, even with the right code.

## Answers that do not tell whether a row exists

A row that does not exist and a row the key may not see give the same answer: 404 `NotAuthorizedOrNotFound`.
A row of another tenancy is also that answer.

## Not built, and why

- Compartments: this server has only the tenancy.
  A policy or user in another compartment is refused with a plain sentence.
- The token service and the OCI Identity Domains: they are not in this list of calls, so there is no token endpoint and no JWKS address here.
- Mail codes: the cloud's IAM calls do not send mail codes, and the console password and the secrets are shown once by the call, as the cloud does.
  So this part sends no mail, and the mail sender is not used.
- Enforcement of policies: the statements are checked and kept, but no other call checks them yet.
- Enforcement of capabilities: they are stored and shown, but the calls do not refuse a user for lacking one, because how the cloud applies them is not confirmed.
- Blocked users are refused only on this service's own calls, through the key check in `oracle.py`.
  The secrets, queues and topics calls do not check the block yet.

## Limits and guesses marked as not confirmed

- The default page size is 100, and the cloud's own default is not confirmed.
- A locked device answers 429 with the code `TooManyRequests`, which is not confirmed as the cloud's code.
- A wrong code answers 400 with `InvalidParameter`, which is not confirmed as the cloud's code.
- A name outside the prefix answers 403 with `NotAuthorized`, which is not confirmed as the cloud's code.
- The SMTP and Swift answers show the user's name as `username`, which is not confirmed.
- The OAuth answer uses `password` and `name` for the secret and its name, which is not confirmed.
- The auth token lifetime default of 180 days is not confirmed.
- An uploaded key must be RSA of 2048 to 4096 bits, which is not confirmed as the cloud's own limit.
- The rest of the unknowns are listed in the spec under "Not confirmed".

## Checks

The unit checks are `api/tests/cloud/test_identity_oracle_pure.py` and `api/tests/cloud/test_identity_oracle_calls.py`.
The live check is `api/tests/live/cloud_identity_oracle.py`, run with the official client against a server that has the service switched on.
