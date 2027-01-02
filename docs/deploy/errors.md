# Error tracking

Our own error tracking keeps the errors of the app and of other apps in our own database.
It speaks Sentry's protocol, so the official Sentry SDKs send to it by changing only the DSN.
It is off until `ERRORS_ENABLED=true`.
Tested with a fake, not live.

## What it keeps

- Projects: one for each app that sends errors, each with its own key in the DSN. A project can be revoked.
- Groups: events that look alike. The group key is the SDK's own fingerprint when it sends one, else the exception type and the last frame in the app's own code.
- Events: the newest events of each group, with the message, the exception, up to 10 frames and the tags.
- Releases: each release version seen in a project, so the screen can list them.
- Crashes of the app itself: a 500 error is kept as an event in the oldest project that is not revoked.

Text is cleaned with the same rules as the logs (`api/app/redact.py`): keys, tokens, addresses with queries and emails are removed.
Tags whose names look private, such as `api_key`, show as `[secret]`.
Frames keep the file, module, function, line and whether the code is the app's own.
Local variables and absolute paths are not kept.

## What it does not keep

Sessions, transactions, performance data, attachments, profiles, logs, metrics, check-ins and replays are accepted and dropped.
The SDK gets a success answer for them, so it does not retry.
This is on purpose: only errors are kept.

## Turn it on

Set these in the environment of the API server:

| Setting | Default | Meaning |
| --- | --- | --- |
| `ERRORS_ENABLED` | `false` | Turns the ingest and the screens on. |
| `ERRORS_OWNER_EMAIL` | empty | The one confirmed account that may read the screens. Everyone else gets 404. |
| `ERRORS_PUBLIC_URL` | empty | The address SDKs reach this server at, such as `https://errors.example.com`. Used to show each project's DSN. |
| `ERRORS_MAX_BODY_BYTES` | 1000000 | The largest request body as it is sent. A larger one gets 413. |
| `ERRORS_MAX_INFLATED_BYTES` | 10000000 | The largest body after it is unpacked. A larger one gets 413. |
| `ERRORS_EVENTS_A_MINUTE` | 600 | Events a project may send in a minute, in each server process. More gets 429. |
| `ERRORS_KEEP_PER_GROUP` | 20 | The newest events kept for each group. |
| `ERRORS_RETENTION_DAYS` | 90 | Events older than this are removed by the worker. |
| `ERRORS_FORWARD_DSN` | empty | Also send every accepted envelope to this Sentry DSN. See "Sentry as a platform". |

Then make a project on the errors screen, at `/errors`, and copy its DSN.
The DSN has the form `https://<key>@<ERRORS_PUBLIC_URL host>/<project number>`.
The project number is a short whole number, such as `7`.

## Send an error from Python

```python
import sentry_sdk

sentry_sdk.init(dsn="https://<key>@errors.example.com/<project number>", release="myapp@1.0.0")
```

Only the DSN changes.
The same code works against hosted Sentry, and against our server.

## The addresses

- `POST /api/<project number>/envelope/` takes an envelope, the SDK's usual format.
- `POST /api/<project number>/store/` takes one event as JSON, the older format.
- The key comes from the `X-Sentry-Auth` header, the `sentry_key` query, or the `dsn` of the envelope header.
  When more than one is sent, they must be the same key.
- The body may be sent with `Content-Encoding: gzip` or `deflate`.
  Other encodings get 415.
- An envelope with a bad line gets 400 and a plain sentence.
- A success answer is `{"id": "<event id>"}` for the first event.

The owner's screens use `/api/errors/...`, which is signed in and owner-only.

## Sentry as a platform

There are two ways to use Sentry with this app.

1. Hosted Sentry (sentry.io): make a project there and use its DSN in the SDK, as in the example above.
   Nothing else is needed.
2. Ours and Sentry's together: keep our store and also send each accepted envelope to a Sentry DSN.
   Set `ERRORS_FORWARD_DSN` to that DSN.
   The envelope is sent as it was unpacked, with the key of that DSN.
   A slow or broken Sentry does not stop our answer to the SDK: the send runs as a task, and a failure is logged.

Self-hosted Sentry is not written here.
Its own installer runs more than 20 services, and a compose file written by hand could not be checked without running it.
Use hosted Sentry, or a self-hosted Sentry that the owner installs with Sentry's own installer, and point `ERRORS_FORWARD_DSN` at it.

## Worker

The worker calls `forget_old` in `app/errors/read.py` about once an hour.
It removes events older than `ERRORS_RETENTION_DAYS`, then groups left with no events.

## Not confirmed

These points are not yet checked against a real run or against Sentry's own documents.

- Sentry's docs fetched for this page cover the envelope grammar, the two addresses, and the `dsn` header. They do not name the `X-Sentry-Auth` header or the `sentry_key` query by name; those are from the SDK's usual use and must be checked with the official SDK run.
- The success body of the store address, and its status code, are our choice and not confirmed from Sentry's docs.
- Whether the Python SDK sends gzip for large bodies is not confirmed; the server accepts it either way.
- The full list of item types is not read from Sentry's item page; `event`, `error` and `default` are the ones kept.
- The official `sentry-sdk` has not been run against this server, because it is not a project dependency.
  `api/tests/live/errors_sentry.py` does that, with `sentry-sdk` installed for that check only.
