# Amazon Cognito on this machine

This page says what the Cognito part does, what it refuses, and what is not confirmed.
The code is in `api/app/cloud/identity/` (files named `amazon*`, plus `tables_amazon.py` and `settings_amazon.py`).
The calls are the same as the cloud's: the official boto3 clients work when only the address and the keys change.

## What runs

- User pools: create, read, change, delete and list; app clients; groups; tags; the MFA settings of the pool.
- Users: sign-up with a code, confirm, admin create, read, list, enable and disable, set a password, change attributes, delete.
- Sign-in: password flows (`USER_PASSWORD_AUTH`, `ADMIN_USER_PASSWORD_AUTH`, `ADMIN_NO_SRP_AUTH`), refresh tokens, revoke, global sign-out.
- Challenges: a new password after an admin set one, a code from an authenticator app (TOTP), and setting up the authenticator.
- Tokens: access and ID tokens are RS256 JWTs signed with the pool's own key, which is published at `/<pool id>/.well-known/jwks.json`.
- Password reset by code, and verifying an email by code.
- Identity pools: create, read, change, delete and list; identities; `GetId`; `GetOpenIdToken`; `DescribeIdentity`; `ListIdentities`; `DeleteIdentities`; `UnlinkIdentity`; roles.
- Tags of pools and identity pools.

## Where a password lives

- A password is hashed with the app's own hasher (`app.auth.passwords`), so a hash the app made signs in here too.
- A wrong try is counted. Five in a row lock the user for 15 minutes; the locked user gets the same sentence as a wrong password.
- The count is written in its own transaction, so the refusal does not undo it.
- ChangePassword counts a wrong old password the same way and honours the same lock.
- A disabled user finishes no sign-in, even one begun before the disable.
- A new-password Session works only while the user still has to change the password.
- An authenticator already on is not replaced by AssociateSoftwareToken; the seed stays until a new one is checked.

## Codes

- A code is six digits for sign-up, a forgotten password, and a changed email.
- A code lasts 15 minutes, and five wrong tries use it up.
- A code is kept only as an HMAC with a key from `CLOUD_SECRET`.
- A code is mailed only when `IDENTITY_AMAZON_EMAIL` is `true`, and then through the app's mail sender.
- When mail is off, a call that needs a code is refused with `CodeDeliveryFailureException` and a plain sentence; nothing is stored.
- One user may be sent at most five codes for one purpose in an hour; more are refused with `LimitExceededException`.
- In a pool with `PreventUserExistenceErrors` set to `ENABLED`, the forgot-password and resend calls give the same blank answer for every name, including a refused send.
- The per-key pool limit is checked under a transaction lock, so two makes cannot both pass it.
- Tags are capped at 50 per resource, and `DeleteIdentities` takes at most 60 ids (the cloud's own limits, not confirmed here against the live service).

## What is refused, and why

- Lambda triggers (`LambdaConfig`): they cannot run on this machine.
- SMS, and any phone number used for sign-in or codes: text messages are not sent from this machine.
- The SRP flow (`USER_SRP_AUTH`) and the challenge it uses: not built; use `USER_PASSWORD_AUTH`.
- Custom challenges, choice-based sign-in and passwordless sign-in: not built.
- Hosted sign-in pages, their domains, managed login branding, and the UI customisation: not on this machine.
- Outside identity providers (Google, SAML, OIDC) and developer logins: not on this machine.
- `GetCredentialsForIdentity`: this machine cannot issue AWS credentials.
- Advanced security checks, remembered devices, passkeys (WebAuthn), email codes for MFA, user import jobs, replicas, terms of use, customer keys, custom issuers, dynamic client registration, pool tiers, Pinpoint analytics, and Secrets Manager publishing.
- Any other operation of the service is refused with `OperationNotEnabledException` and the sentence "This Cognito call is not served on this machine."

The full list, with one sentence for each reason, is in `api/app/cloud/identity/amazon_refused.py`.

## Keys

- A key is made with `key add --cloud amazon --identity PREFIX`.
- `PREFIX` is the name prefix of the user pools and identity pools that key may use. `""` means every name; left out means none.
- An admin call (signed) sees only the pools its own key made, and only names under its prefix.
- Another key's pool is answered as missing, so one key cannot tell that another key's pool exists.
- The user calls (sign-up, sign-in, and the rest) are not signed, as in the cloud. They need the client id, and the token of the user.

## Settings

Set in the environment or `.env`. Each has an off or a safe default.

| Name | Default | Meaning |
| --- | --- | --- |
| `IDENTITY_AMAZON_EMAIL` | `false` | Send codes and the invitation by mail. |
| `IDENTITY_AMAZON_CODE_MINUTES` | `15` | How long a code lasts, in minutes. |
| `IDENTITY_AMAZON_LOCK_TRIES` | `5` | Wrong tries in a row before a lock. |
| `IDENTITY_AMAZON_LOCK_MINUTES` | `15` | How long a lock lasts, in minutes. |
| `IDENTITY_AMAZON_REFRESH_DAYS` | `30` | How long a refresh token lasts, in days. |
| `IDENTITY_AMAZON_POOL_LIMIT` | `20` | The most user pools, and the most identity pools, one key may make. |

Access and ID tokens last one hour. An OpenID token of an identity pool lasts ten minutes.

## How it answers

- A call is a JSON post to `/` with `X-Amz-Target`, as the cloud's clients send it.
- An answer is the output as JSON, with `x-amzn-requestid`.
- A refusal is `{"__type": <error name>, "message": <sentence>}` with `x-amzn-errortype`.
- The error names are the ones in the cloud's model; the sentences are ours.

## Tables

The tables are in `api/app/cloud/identity/tables_amazon.py`, all named `cloud_cognito_*`.
The secrets in them (a pool's signing key, a client secret, a TOTP seed) are encrypted with `CLOUD_SECRET`.
Refresh tokens and codes are kept only as digests.

## Tests

- `tests/cloud/test_identity_amazon_units.py` needs no database.
- `tests/cloud/test_identity_amazon_api.py` uses the cloud fixtures and the database.
- `tests/live/cloud_identity_amazon.py` runs the official boto3 clients; it is run against a server started for it. Passed with the official client (boto3 1.45.11) on 2027-01-02: 10 of 10 checks, against our server on localhost.

## Not confirmed

- The HTTP status of each Cognito error is not in the botocore model. This part uses 400, and 500 for an internal error.
- The format of a user pool's `Arn` is not in the model. This part uses `arn:aws:cognito-idp:<region>:<account>:userpool/<pool id>`.
- The client id (26 lower-case letters and digits) and the user pool id (`<region>_<9 letters or digits>`) follow what Cognito gives; the model gives only the patterns.
- The address of a key set is the form Cognito's documents show; the botocore client does not read it.
- Whether an identity pool publishes keys for its OpenID tokens is not confirmed. This part does not serve them.
- The audience of an OpenID token of an identity pool is the identity pool id in this part. This is not confirmed from the model.
- The error name for an unknown operation is not confirmed. This part uses `OperationNotEnabledException`.
- `DeleteIdentities` answers a missing or foreign identity with `AccessDenied`; the model gives that name, and the reason is not confirmed.
- A refresh token is an opaque random text in this part. Cognito's own refresh tokens are encrypted; the model gives only the type.
- With a username that is an email, Cognito keeps the user id as the username. This part keeps the name it was given, and signs in by the email as well.
- `SECRET_HASH` on a refresh through `InitiateAuth` is not checked in this part. The refresh token itself is the secret there. Not confirmed what Cognito requires.
- The password policy defaults (8 characters, upper, lower, number, symbol, 7 days for a temporary password) are Cognito's documented defaults; they are not in the model.
