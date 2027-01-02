# Azure Functions on this machine

Status: tested with a fake, not live.

## What it is
A server on this machine that answers the management calls of Azure Functions, so that Azure's own management client can create and manage function apps here by changing only the address and the key.
Only function apps are built: a Microsoft.Web site whose kind names `functionapp`.
App Service web apps, slots and App Service plans are refused.

## What it does not do
- It does not run function code.
  The HTTP trigger of an app (its host name and `/api/<name>`) is not an ARM call, so it is not answered here.
  The app settings and the files of a function are stored and returned, and no code reads them.
- Build pipelines (Azure Pipelines) are in [compute-azure-pipelines.md](compute-azure-pipelines.md).
  That part of the compute group is not built.
- It does not make long-running operations.
  A PUT completes inside the call and answers 200 or 201, with no polling headers.
- It does not page lists.
  A list answers every app or function in one page, with no `nextLink`.
- It does not give apps a host name.
  The answer has no `defaultHostName`, because this machine does not serve one.
- It does not record who made a change. The row times are the times of the call.

## Turning it on
Off by default. Every call is refused until the owner sets `CLOUD_AZURE_FUNCTIONS=true`.
A refused call answers 409 with the code `FeatureNotEnabled` and a sentence that says how to turn it on.
The secret that encrypts key values (`CLOUD_SECRET`) must also be set.
Without it, a call that needs to store or read a key is refused with 503.

| Setting | Default | What it does |
|---|---|---|
| `CLOUD_AZURE_FUNCTIONS` | `false` | Turns the calls on. |
| `CLOUD_AZURE_FUNCTIONS_MAX_APPS` | `50` | The most function apps on this machine, in all subscriptions. |
| `CLOUD_AZURE_FUNCTIONS_MAX_FUNCTIONS` | `200` | The most functions in one app. |
| `CLOUD_AZURE_FUNCTIONS_MAX_KEYS` | `50` | The most keys in one scope (the host, or one function). |

## Keys and names
- A key made with `--functions PREFIX` can use only function apps whose name starts with the prefix (case ignored).
  A key with no prefix can use no function app.
- Lists show only the apps the key may use.
- Names are checked before any database call.
  An app name is 2 to 60 letters, digits and hyphens, and does not start or end with a hyphen.
  A resource group is up to 90 letters, digits and `-._()`, and does not end with a dot.
  A function name is 1 to 128 letters, digits, hyphens and underscores.
  A key name is 1 to 128 of the same characters.
  A key value is 8 to 256 letters, digits and `_.~+/=-`.
  These rules are this server's own. They are not confirmed against Azure (see below).

## Calls
The path starts with `/subscriptions/{id}` and then `/resourceGroups/{group}/providers/Microsoft.Web/sites`.
The `api-version` query parameter must be `2025-05-01`, and is required.

| Call | What it does |
|---|---|
| GET `.../sites` (with or without the group) | Lists the function apps the key may use. |
| GET `.../sites/{app}` | Gets one. |
| PUT `.../sites/{app}` | Creates or changes one. Creation makes a master key and a default host key. |
| PATCH `.../sites/{app}` | Changes the tags, `httpsOnly` and the app settings. |
| DELETE `.../sites/{app}` | Deletes the app, its functions and its keys. |
| POST `.../sites/{app}/start`, `stop`, `restart` | Records the state (Running or Stopped). |
| POST `.../sites/{app}/config/appsettings/list` | Returns the app settings. |
| POST `.../sites/{app}/host/default/listkeys` | Returns the master key, the function keys and the system keys. |
| PUT and DELETE `.../sites/{app}/host/default/{keyType}/{key}` | Sets or deletes a host key. `keyType` is `functionKeys` or `systemKeys`. The master key cannot be changed. |
| POST `.../sites/{app}/host/default/sync` | Refused. Syncing needs the function runtime. |
| GET `.../sites/{app}/functions` | Lists the functions. |
| GET, PUT, DELETE `.../sites/{app}/functions/{fn}` | Gets, creates or changes, or deletes one function. Creation makes a default key. |
| POST `.../sites/{app}/functions/{fn}/listkeys` | Returns the keys of the function. |
| PUT and DELETE `.../sites/{app}/functions/{fn}/keys/{key}` | Sets or deletes a key of one function. |

Any other shape, including slots, is refused as an invalid address.
Any other method on a known shape is refused with 405.

## Body rules
- A site takes `location`, `kind`, `tags` and `properties`.
  `properties` takes `httpsOnly` and `siteConfig.appSettings`.
  Any other property is refused with a sentence that names it, and is not stored.
- A serverFarmId (an App Service plan) is not accepted.
- A function takes `properties` with `config`, `files`, `language` and `isDisabled`.
  `config` is at most 256 KB, and `files` is at most 64 files of 64 KB each.
- The body is JSON, at most 8 MB, and nested at most 12 levels deep.

## Errors
Errors use Azure's shape: `{"error": {"code": ..., "message": ...}}`, with the `x-ms-request-id` header.
The codes used here are named by this server:
`AuthenticationFailed` (401), `AuthorizationFailed` (403), `ResourceNotFound` (404), `MethodNotAllowed` (405),
`InvalidRequestContent` (400), `InvalidResourceName` (400), `InvalidUri` (400), `MissingApiVersionParameter` (400),
`InvalidApiVersionParameter` (400), `QuotaExceeded` (409), `FeatureNotEnabled` (409), `OperationNotSupported` (409),
`ServiceUnavailable` (503), `RequestEntityTooLarge` (413), `InternalServerError` (500).

## Secrets
Key values and app settings are stored encrypted with `CLOUD_SECRET`.
A database copy does not show them.
A key value is returned by the call that makes it and by the list calls, as Azure does.

## Tests
- `tests/cloud/test_compute_azure_functions_units.py`: routes, names, bodies, the off switch and the sign-in refusal. No database.
- `tests/cloud/test_compute_azure_functions.py`: the calls against the database, one transaction each, with a caller that may use every name. The sign-in is not in these tests.
- `tests/live/cloud_compute_azure_functions.py`: the official client, run by hand. It makes no call to Azure.
- The live script `tests/live/cloud_compute_azure_functions.py` passed on 2027-01-02 with azure-mgmt-web 11.1.0 (app, function, keys, settings, delete).

## Not confirmed
- The names of the error codes above are not Azure's list. Azure's own codes for each refusal are not confirmed.
- The sign-in: the audience is `https://management.azure.com/`, with or without the trailing slash. Not confirmed against a real token.
- The official client's method names (`web_apps.create_or_update` and so on) are taken from the spec's operation names by the client's naming rule. They are checked only by the live run.
- Whether the client needs the `credential_scopes` argument with that value, and how it takes a static token. Checked only by the live run.
- Whether a default key is made on function creation in Azure, and its name (`default`). Taken from Azure's documentation, not from the spec.
- The name of the master key (`_master`). Not confirmed.
- The name rules above. Taken from Azure's published limits, not from the spec, which states only a few patterns.
- The answer of a PUT to an existing app: Azure may answer 202 with polling headers for changes that take time. This server answers 200 at once.
