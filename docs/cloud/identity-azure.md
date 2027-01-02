# Entra identity (Microsoft Graph) on this server

Status: tested with a fake, and live with the official Graph client and msal (see Tests).

## What it does

The server answers the Microsoft Graph calls for applications, users, groups and service principals under `/v1.0/`.
The official Microsoft Graph client can create, read, list, change and delete each of them.
Groups have members and owners, with `$ref` adds and removes, bind lists in a PATCH, and `$count`.
Users, groups and service principals have `memberOf` and `transitiveMemberOf`.
Users, groups and service principals have `/delta`; a group's delta also reports its members and owners when asked with `$select=members` or `owners`.
A delta round can be limited to some objects with `$filter=id eq '...' or id eq '...'` (up to 50).
Users, groups and service principals have the membership checks `checkMemberGroups`, `checkMemberObjects` and `getMemberGroups`, also at `/directoryObjects/{id}`.
Deleted applications, groups, users and service principals are kept for 30 days and can be restored.
Applications have their redirect addresses (`web`, `spa` and `publicClient`) and their directory extensions (`extensionProperties`).
A client gets a token from our token address with its client id and secret, and sends it as a bearer token.

## What it does not do yet

- `checkMemberGroups`, `checkMemberObjects` and `getMemberGroups` do not list administrative units, and they do not count directory roles: roles are kept apart from groups here.
- `appManagementPolicies` and `GET /directory/deletedItems/{id}` (one deleted item by id) are refused with 501.
- Devices and organizational contacts are not objects on this server; their calls say so with a plain sentence.
- A signed-in person's token reaches `/me` only; every other Graph call with it is refused with 403 (who may do more is the owner's decision).
- `/me` reads and changes the person's own account: `GET /me`, `PATCH /me` (displayName only), `POST /me/changePassword`, `memberOf`, `transitiveMemberOf`, `getMemberGroups`, `checkMemberGroups` and `checkMemberObjects`.
- Other `/me` calls are refused with 501, and `/me` with an application's token is refused with 400 (Graph asks for a signed-in user).
- `$search` and `$skiptoken` are refused on every list.
- Only `eq` and `startswith` work in a list's `$filter`; a delta `$filter` takes only `id eq`.
- A restored group starts with no members (the memberships are not kept with it).
- A restored application does not restore its service principal, as Graph says.

## Members and owners

- A member is a user, a group or a service principal.
- An owner is a user or a service principal.
- A Microsoft 365 group (`groupTypes` with `Unified`) takes only users.
- A group can be a member of a security group only.
- A second add of the same object with the same role is refused with 400; the add is one insert, so two parallel adds cannot both succeed.
- An add takes a shared lock on the group and on the object until its transaction ends, so a delete of either waits and cannot leave a membership behind.

## Delta

- The first call lists every object, in pages of 100, and ends with a deltaLink.
- A later call with that deltaLink gives what changed, from the change log.
- A deleted object comes back as `{"id": ..., "@removed": {"reason": "deleted"}}`.
- With `$select=members` (or `owners`) on groups, an item has `members@delta` (or `owners@delta`): the members that exist are sent in full as `{"@odata.type": ..., "id": ...}`, and a removed one is sent as `{"id": ..., "@removed": {"reason": "deleted"}}`.
- A membership change alone gives an item with the group id and that list.
- Every create, change and delete takes one advisory lock until its transaction ends, so change numbers follow commit order.
  Writes of the directory are therefore one at a time; this is a choice for a small server.

## Deleted items and restore

- Deleting an application, group, user or service principal keeps its row for 30 days.
- `POST /applications/{id}/restore` and `POST /directory/deletedItems/{id}/restore` bring it back with the same id.
- A restore is refused with a plain sentence when another object has its unique value now (a user principal name).
- The background loop removes the deleted items after 30 days.

## Applications

- `web.redirectUris`, `spa.redirectUris` and `publicClient.redirectUris` are stored on create and update.
  A sign-in accepts only one of them, exactly.
  Any other property of those objects is refused, not ignored.
- `extensionProperties`: `POST` makes an extension named `extension_<client id without dashes>_<name>`; `GET` lists them; `DELETE` removes one.

## Settings

- `IDENTITY_AZURE_ENABLED` (off by default): when off, every call is refused with a 503 and a plain sentence.
- `IDENTITY_AZURE_TOKEN_SECONDS` (3600 by default, 60 to 86400): how long a token lives.

The token address is the same as the Key Vault one, `/{tenant}/oauth2/v2.0/token`.
It hands a Graph token out only when the scope is `https://graph.microsoft.com/.default`.
A Graph token has the Graph audience, so the vault refuses it and Graph refuses a vault token.

## Rules the server keeps

- A client secret is shown once, when `addPassword` makes it.
  Only its encrypted form is stored, with `CLOUD_SECRET`.
- A secret counts only between its start and end times.
- Removing an application keeps it (and its secrets) as a deleted item, and removes its service principal.
- A token stops working when its application is gone.
- A user's password is kept only as the app's password hash, and it is never sent back.
- A user's `userPrincipalName` is kept in lower case and is unique in the tenant.
- A service principal is made for an application of this tenant, once.
- Removing a user, group or service principal removes its memberships.
- Every refusal has a Graph-style body: `error.code`, `error.message` and `error.innerError`.

## Deleted items

- `GET /directory/deletedItems/microsoft.graph.{application|group|user|servicePrincipal}` lists what was deleted in the last 30 days; the type is required in the address.
- The list takes `$top` (1 to 999, 100 by default) and `$orderby` (`deletedDateTime` or `displayName`, and `userPrincipalName` for users; `asc` or `desc`).
- Any other query option is refused with 400; with more than 999 items the list is refused too (there is no paging).
- Each item has the id, displayName, deletedDateTime, and userPrincipalName (users) or appId (applications and service principals) only.
- `DELETE /directory/deletedItems/{id}` removes a deleted item for good (204); it cannot be restored after that. An expired item counts as gone (404).
- Administrative units, devices and other kinds are not kept here; a list of them is refused with 400.

## Directory roles

- `GET /directoryRoleTemplates` and `GET /directoryRoleTemplates/{id}` list the built-in templates this server knows.
- `POST /directoryRoles` with `roleTemplateId` activates a role (201); a template can be activated once, and an unknown template is refused with 400.
- `GET /directoryRoles` and `GET /directoryRoles/{id}` (or `/directoryRoles/roleTemplateId={id}`) read a role; `GET .../members` lists its members.
- `POST /directoryRoles/{id}/members/$ref` adds a user or a service principal (204); a second add is refused with 400, and a group is refused with 400 because this server keeps no role-assignable groups.
- `DELETE /directoryRoles/{id}/members/{member-id}/$ref` removes a member (204, or 404 when not a member).
- The role lists take no query options; a query is refused with 400.
- Deleting a role is refused with 501 (not built).
- A deleted user or service principal loses its roles, and a restore does not bring them back.
- Roles are not in `memberOf` or `getMemberGroups`, and there is no delta for them.

## Sign-in of people

The server signs people in at the addresses Entra uses, for its own tenant:

- `/{tenant}/oauth2/v2.0/authorize`: a page for the email and password, then the second step, then consent, then a redirect back with a one-time code.
- `/{tenant}/oauth2/v2.0/token`: trades the code and its PKCE verifier for tokens, renews with a refresh token, and gives the tokens of a device code.
- `/{tenant}/oauth2/v2.0/devicecode` and `/{tenant}/oauth2/v2.0/devicelogin`: the device code flow; the device shows a code, and a person types it on the sign-in page.
- `/{tenant}/oauth2/v2.0/logout`: GET or POST; it goes to `post_logout_redirect_uri` only when an application registered that exact address, and otherwise shows a plain page.
- `/oidc/userinfo`: GET or POST with the access token; it returns `sub`, and `name` with the `profile` scope, and `email` with the `email` scope.
  This server's own address; Entra has this one on Graph's host.
- `/{tenant}/v2.0/.well-known/openid-configuration` and `/{tenant}/discovery/v2.0/keys`: the discovery document and the public key.

Rules the server keeps:

- Only the server's own tenant name is accepted; `common`, `organizations` and other ids are refused.
- A redirect goes only to an address the application registered, and it must match exactly.
- `response_mode` can be `query` (the default), `fragment` or `form_post`; the form_post page runs one script, whose hash is the only one its header allows.
- `prompt` takes `login`, `none`, `consent` or `select_account`; `none` is refused with `login_required`, since no session is kept.
- `domain_hint` is accepted only with this server's tenant name.
- PKCE with `S256` is required on every authorize request; `plain` is refused.
- The second step is on by default: a person enrolls an authenticator app at the first sign-in, and a mail code is also offered when mail is on.
  A wrong first code shows the same key again, so an entry already added keeps working.
- A mail code is not sent again within a minute of the last one.
- Wrong passwords and codes are counted; after `IDENTITY_AZURE_LOCK_TRIES` in one window, the person is locked for `IDENTITY_AZURE_LOCK_MINUTES`.
  A locked page appears only for a real account; this is a known difference from a service that hides accounts.
- An authorization code works once and lasts about a minute.
- A refresh token works once: each use gives a new one.
- A device code works once, and it is removed by the poll that takes the tokens.
- A person who declines on the sign-in page makes the next poll fail with `authorization_declined` once.
- A poll sooner than the interval gets `slow_down`, and the interval grows by five seconds.
- The ID and access tokens are RS256, signed with our own key, and the public key is at the keys address.
  The access token has a `scope` claim with every scope asked; the UserInfo address needs `openid` in it.
- A confidential client's secret is checked when the client sends it; when it does not, PKCE is what protects the code.
- A Graph scope gives a Graph token; any other scope that is not an OpenID one is refused with `invalid_scope`.
- Wrong passwords for unknown people get the same hashing time as real ones, and the same answer.
- Sign-in is off until `IDENTITY_AZURE_ENABLED=true`; then the sign-in addresses answer with a 503.
- The pages send no-store headers and refuse framing.

Settings (all in `api/app/cloud/identity/settings_azure.py`):

- `IDENTITY_AZURE_EMAIL` (off): mail codes are sent through the app's mail sender.
- `IDENTITY_AZURE_SECOND_STEP` (on): a second step for every sign-in.
- `IDENTITY_AZURE_LOCK_TRIES` (5) and `IDENTITY_AZURE_LOCK_MINUTES` (15).
- `IDENTITY_AZURE_CODE_MINUTES` (10): how long a mail code works.
- `IDENTITY_AZURE_REFRESH_DAYS` (90): how long a refresh token works.

Not built in this part: silent sign-in (`prompt=none` is refused), session cookies (so each sign-in asks for the password), the front-channel logout to other applications, admin consent, conditional access, passwordless sign-in, and Graph calls other than `/me` with a person's token.

## Joins

The identity calls are served by `api/app/cloud/server.py` with the other identity calls, so this part needs no change to a shared file.
The tables are in the group's migration: `entra_users`, `entra_groups`, `entra_service_principals`, `entra_group_members`, `entra_changes` (with `member_id` and `role`), `entra_deleted_items`, `entra_extension_properties`, and the sign-in tables, where `entra_app_redirects` has a `kind` and `entra_device_codes` has `declined`.

## Tests

- `api/tests/cloud/test_identity_azure.py`: applications and the token address, against the test database.
- `api/tests/cloud/test_identity_azure_graph.py`: users, groups, members, owners, memberOf, service principals and delta, against the test database.
- `api/tests/cloud/test_identity_azure_round3.py`: the second pass (digits, redirect addresses, response modes, logout, UserInfo, decline, restore, extensions, member delta, membership checks).
- `api/tests/cloud/test_identity_azure_signin.py`: routes, scope rules, PKCE, redirects in pages and escaping, with no database.
- `api/tests/cloud/test_identity_azure_me_roles.py`: `/me` with a person's token, the password change and its lock, deleted items (typed lists, options, purge) and directory roles, through the dispatcher and the test database.
- `api/tests/live/cloud_identity_entra.py`: runs msal (Microsoft's client library) against a running server; msal is installed only for that run and is not a project dependency.
- `api/tests/live/cloud_identity_azure.py`: runs the official client against a running server, for applications, users, groups, members and the users delta.
  Set its environment variables first, as its docstring says.
- Live on 2027-01-02, passed: `cloud_identity_azure.py` with msgraph-sdk and azure-identity (not pinned), and `cloud_identity_entra.py` with msal (not pinned), 4 tests.

## Not confirmed

- The built-in role template ids other than User Administrator (`fe930be7-5e62-47db-91af-98c3a49a38b1`, read from the official page) and Global Administrator (`62e90394-69f5-4237-9190-012177145e10`, from memory; its description is left empty).
- The error code and status of a wrong current password (this server uses 400 `BadRequest`), and of a locked password change (403 `Authorization_RequestDenied`).
- The `/me` error for an application token (400 `BadRequest`) and for a person's token on another call (403).

These points come from the public Graph docs or from memory, and are not checked against the OpenAPI definition.

- The body of `addPassword` (the `passwordCredential` wrapper) and its status code.
- The `@removed` marker of a deleted object in delta, and its reason `deleted`; and the removed member form in `members@delta`.
- The `web`, `spa` and `publicClient` objects: their `redirectUris` property is named in the application resource's property list, but their own pages were not read.
- The length and the form of an extension name (this server takes letters and digits, up to 32).
- The `DELETE` of an extension property and its status (204 is used here).
- `prompt=none` error name `login_required` (the OpenID Connect name; Entra's page gives no name).
- The error `authorization_declined` for a declined device code (this server's name).
- The userinfo and logout addresses of this server (chosen to match Entra's paths).
- The restore of a group's memberships (none are kept) and of a user's group memberships.
- Sign-in, from the docs and the msal source read for round 2: the device code default of 15 minutes, the authorize and token parameters, and the error names.
- Sign-in, not in any source read: the discovery document's field list, the keys address `/{tenant}/discovery/v2.0/keys` (ours, chosen to match the usual Entra path), the device code `interval` of 5 seconds, and the `slow_down` step of 5 seconds (msal's defaults).
- Sign-in, ours: the refresh token life (90 days, the docs give none), the verification address `devicelogin`, the mail code length (6 digits), and the wording of the pages and the error descriptions.
- The hint of a secret (this server uses its last three characters).
- The default life of a new secret (this server uses 730 days).
- The error body's inner fields and the codes `InvalidAuthenticationToken` and `Request_ResourceNotFound`.
- The list shape (`value`, `@odata.context`, `@odata.nextLink`) and the largest `$top` (999).
- The allowed `signInAudience` values.
- The permission model: any valid token of any application may manage any application.
  This is a choice the owner must make; it is not in the source definition.
- The `$count` path for users (the groups rule is assumed).
- The default page of `/users` and `/groups` (this server uses 999 when `$top` is missing; members use 100).
