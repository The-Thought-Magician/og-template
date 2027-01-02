# Google Identity Platform and its token service

Our own server answers the calls of Google Identity Platform, so that the official Python client
(firebase-admin) and the web SDK's REST calls work when only the address and the key change.
Status: tested with a fake, not live.

## What it does
- Sign-up, sign-in with an email and password, sign-in with a custom token of a service account, and sign-in with an email link.
- Looking up, changing and deleting one's own account with its ID token.
- Codes for resetting a password, verifying an email and changing an email, sent by mail when mail is on.
- The token service: a refresh token gives a new ID token.
- ID tokens signed with the server's own RSA key. The certificate is at Google's x509 address, and the JWK is at `/robot/v1/metadata/jwk/securetoken@system.gserviceaccount.com`, our own address.
- Admin calls of a project: create, look up, list, update, delete, batch create and batch delete, links of codes with no mail.
- Project setup (`initializeAuth`), its configuration, and the password policy.
- Second factors by authenticator app (time-based codes, RFC 6238). Each code works once.
- Lockout after wrong tries (5 in 15 minutes by default).
- Passwords with the app's own hash (`pwdlib`, in `app/auth.py`).

## Off by default
Every call is refused with `OPERATION_NOT_ALLOWED` until `IDENTITY_GOOGLE_ENABLED=true`.

## Settings
Each setting is read from the environment (or `.env`), and each default is off or safe.
- `IDENTITY_GOOGLE_ENABLED` (false): turns the whole part on.
- `IDENTITY_GOOGLE_EMAIL` (false): mails the codes through the app's mail sender. Off, a code call is refused and no code is kept.
- `IDENTITY_GOOGLE_LINK_BASE` (empty): where the links in the mail go. Empty means our own public address plus `/__/auth/action`.
- `IDENTITY_GOOGLE_LOCK_TRIES` (5): wrong tries in a row that lock an email.
- `IDENTITY_GOOGLE_LOCK_MINUTES` (15): how long the lock lasts, and the window of the tries.
- `IDENTITY_GOOGLE_CODE_MINUTES` (60): how long a code from a mail or an admin link works.
- An address may be sent at most five codes for one request type in an hour; more are refused with `TOO_MANY_ATTEMPTS_TRY_LATER`, the name Google's own service uses, not confirmed for every client.

## Keys and projects
- A Google key made with `--identity PREFIX` may use the projects whose names begin with the prefix. Without the option it may use none; an empty prefix covers every project.
- The app's client names its project by the API key in `?key=`. `initializeAuth` makes that key for the project, and its answer shows it once more with each call of `initializeAuth`.
- Project names may hold letters, digits, dots, dashes and underscores.

## Calls
- Client (key in `?key=`): `accounts:signUp`, `accounts:signInWithPassword`, `accounts:signInWithCustomToken`, `accounts:signInWithEmailLink`, `accounts:lookup`, `accounts:update`, `accounts:delete`, `accounts:sendOobCode`, `accounts:resetPassword`, `accounts:createAuthUri`, `v1/token`, `v2/passwordPolicy`, and the MFA calls under `v2/accounts/`.
- Admin (Bearer token, project in the path): `v1/projects/{p}/accounts` and its actions, `v2/projects/{p}/config` (get and patch), `v2/projects/{p}/identityPlatform:initializeAuth`.
- Legacy names under `/identitytoolkit/v3/relyingparty/`: `signupNewUser`, `verifyPassword`, `verifyCustomToken`, `emailLinkSignin`, `getAccountInfo`, `setAccountInfo`, `deleteAccount`, `resetPassword`, `createAuthUri`.
- `getOobConfirmationCode` is refused, not answered: it would hand a reset code to anyone with the public key.

## Refused, with the sentence the caller reads
- Sign-in with another company's account (OAuth, SAML, OIDC): not built.
- Phone numbers and SMS codes: not built. Authenticator apps are.
- Tenants, and the OAuth, SAML and default identity-provider configs: not built.
- Searching accounts by a filter (`accounts:query`): not built.
- reCAPTCHA settings, revoking provider tokens, the default identity-provider list, importing a set of accounts with password hashes, the cookie public keys, blocking functions: not built.
- Recovering an old email address (`RECOVER_EMAIL`): not built, since no record of the old address is kept.

## Choices of this server, not of Google
- A wrong password on an unknown email gives the same `INVALID_LOGIN_CREDENTIALS` as on a known one, and the same amount of hashing work.
- `accounts:createAuthUri` answers `registered: false` and no providers, whatever the email.
- The password rule is the length only: 6 to 4096 characters. The password policy call answers `enforcementState: OFF`.
- Codes are 43 characters long, kept only as a hash, and used once.
- A session that began before a password change, or a user's `validSince`, ends at its next refresh.
- ID tokens last one hour; refresh tokens do not expire but end with the account or with a later `validSince`.
- The pending credential between a password and its second factor lasts one hour.
- The API key is `AIza` and 35 more characters, the shape of a web key. It is our own.

## Not confirmed
- The exact fields of the refresh response beyond `access_token`, `expires_in` and `refresh_token`.
- The exact minimum password length of the cloud's own policy (we use 6).
- The error name for a refresh token that is not valid (we use `INVALID_REFRESH_TOKEN`).
- The `hashingAlgorithm` value of a TOTP enrollment (we send `HMAC_SHA1`).
- The fields of a sign-in's `mfaInfo` list beyond the enrollment id, display name and enrolment time.
- The exact lockout rule of the cloud; ours is set by the settings above.

## Not built here, and why
- gRPC: every Identity Platform client in scope speaks REST, so no gRPC tables are written.
- Tenants and federated providers: they need a record of each provider's keys, which is not part of this part.
- SMS factors: they need a phone provider.

## Tests
- `tests/cloud/test_identity_google_units.py`: addresses, values, the error body, the one-time TOTP codes (with the RFC 6238 vector), and the settings.
- `tests/cloud/test_identity_google_flow.py`: the calls over REST, with the cloud app in process, and a fake key.
- `tests/live/cloud_identity_google.py`: firebase-admin against a running server.

Tested with the official client: firebase-admin 7.8.0 on 2027-01-02, passed.
