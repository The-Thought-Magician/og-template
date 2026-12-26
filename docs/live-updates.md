# Live updates

An open page learns that something changed and reads it again, without a reload.
They are off until `REALTIME_PROVIDER` is set, and then pages work as they did before.

## What is sent

Only a kind (`files`, `account` or `assistant`) and an id, to the signed in user's own private channel.
The page then reads the real data from the API, which checks the session as usual.

The event is sent after the database commit, with a 2 second limit.
A failure is logged and the request still succeeds.
The page reads once more each time it connects again, so it catches up on what it missed.

| Change | Page |
|---|---|
| A file is added or deleted | Files |
| A payment webhook changes the plan | Account |
| An approval, a notice, a reminder or the stop switch, also from `python -m app.assistant` | Assistant |

Notes, deleted reminders, a new chat and a daily use count are not announced.

## Run our own server

Our server is [Sockudo](https://github.com/sockudo/sockudo) 5.3.0 (MIT), which speaks the Pusher Channels protocol.

```sh
cp deploy/live/.env.example deploy/live/.env   # fill in the key and secret
docker compose -f deploy/live/compose.yaml up -d
```

Then in `api/.env`, with the same three values:

```sh
REALTIME_PROVIDER=pusher
PUSHER_APP_ID=1
PUSHER_KEY=...
PUSHER_SECRET=...
PUSHER_URL=http://127.0.0.1:6001
```

Restart the API and the assistant process.

The server listens on this machine only and is limited to 512 MB.
It used 110 to 155 MiB with 2,000 open connections.
The configuration allows 10,000 connections, which has not been tested under that limit.
For other machines, put a web server with HTTPS in front that passes WebSocket upgrades, and set `PUSHER_WS_URL` to its `wss://` address.
It keeps everything in memory, so a restart forgets cached events and presence members.
It is one server: several behind a load balancer would need Redis, which is not set up here.
After editing `compose.yaml`, run `up -d --force-recreate`.

For hosted Pusher, leave `PUSHER_URL` empty and set `PUSHER_CLUSTER`.
No call to hosted Pusher has been made yet.

## Where our server differs from Pusher

Two differences are left open.
The app is not affected by either.

1. A read request signed with `body_md5` of an empty body is refused with 401.
   The official Python SDK signs reads this way, so its `channel_info`, `channels_info` and `users_info` calls fail.
   Publishing with the SDK works, and our own `pusher.py` leaves `body_md5` out of reads.
   This is [issue 706](https://github.com/sockudo/sockudo/issues/706), with a fix waiting in [pull request 713](https://github.com/sockudo/sockudo/pull/713).
2. A wrong app key closes the connection without Pusher's error 4001.
   A client sees a dropped connection and keeps retrying, with growing waits.
   We found no setting for this, and the newest code on the main branch does the same.

A proxy could hide both.
It would have to hold the secret to sign requests again and carry every WebSocket, which adds more risk than these two gaps cost.
When a release includes the fix, change the digest in `compose.yaml` and run the check.

## Platforms

Set `REALTIME_PROVIDER` to the name in the first column.
The settings are at the top of each file in `api/app/platforms/realtime/`, and the names are in `api/.env.example`.
The browser half is the file of the same name in `web/lib/live/`.

| Name | Server half | Browser half | Tried against a real server |
|---|---|---|---|
| `pusher` | publish, sign, state, webhooks | WebSocket | Yes, ours. Not hosted Pusher |
| `centrifugo` | publish, state | WebSocket | Yes, 6.10.6 |
| `mercure` | publish | SSE read with `fetch` | Yes, 1.1.10 |
| `ably` | publish, state | EventSource | No, only its documented requests |
| `azure` | publish, state | WebSocket | No, only its documented requests |

No official package is used in the browser.
Each protocol needs a few dozen lines there.

For Centrifugo, allow the web address in `client.allowed_origins`, and switch presence on if you call `state`.
For Mercure, set `cors_origins` to the web address and `MERCURE_ISSUER` to an issuer the hub trusts.
For Azure, the hub is `app` unless `AZURE_WEBPUBSUB_HUB` says otherwise.
The `pusher` and `centrifugo` browser halves give up a silent connection after a timer.
The `azure`, `ably` and `mercure` halves have none, so a connection that dies without closing is noticed only when the browser closes it.

Not added:

- AWS AppSync Events: keeping a browser to one channel needs an authorizer of our own running in AWS.
- Pushpin: it needs a route on our side that holds each connection open through the proxy.
- Supabase Realtime: private channels need row level security policies written in their database.
- PubNub and Cloudflare: not looked at closely enough to say.

## Routes

`GET /api/realtime` returns what the browser needs for its own channel.
`POST /api/realtime/auth` takes `socket_id` and `channel_name`, signs the user's own channel and refuses every other one.
Both need a session and exist only when `REALTIME_PROVIDER` is set.
`GET /api/config` has a `realtime` field, true when it is set.

A connection that is already open stays open after sign out or a password reset, until the page closes it or the connection drops.
It can only receive kinds and ids.

Presence channels are in the interface and the check, but no page uses them.
There is no page where one user needs to see another.

## Check a server

`api/tests/live/realtime_check.py` checks a Pusher Channels server against Pusher's documented behaviour.
It reads the same `PUSHER_*` settings, so it can run against our server or hosted Pusher.
Its optional settings are listed at the top of the file.

```sh
cd api
REALTIME_CHECK_CONTAINER=og-live-sockudo-1 \
REALTIME_CHECK_RESTART="docker restart og-live-sockudo-1" \
uv run python -m tests.live.realtime_check
```

Run it only on an app with no real users: it restarts the server and opens 2,000 connections.
On hosted Pusher, plan limits on connections and messages apply.
Against our server the two differences above are the expected failures.
