# Azure Service Bus on our server

`python -m app.cloud` answers the Azure Service Bus calls of the AMQP 1.0 client on `CLOUD_BUS_PORT`, with the data in the app's Postgres.
An app that uses `azure-servicebus` switches to it by changing the connection string.
Live on 2027-01-02, passed: `tests/live/cloud_bus.py` with azure-servicebus (not pinned), over TLS.
The queue was made first through the bus's admin address, since the script does not make it.
Facts marked *(not confirmed)* come from the client's source, not from an Azure namespace.

## Set up

- Set `CLOUD_BUS_PORT` (0 is off) and `CLOUD_SECRET`.
- Set `CLOUD_TLS_CERT` and `CLOUD_TLS_KEY` for TLS, which the client expects for `sb://`.
- The bus listens on 127.0.0.1 only, so put a proxy in front of it.
- Make a key with `python -m app.cloud key add --cloud azure --queues orders-`.
  It prints the `AZURE_*` lines and `SERVICEBUS_CONNECTION_STRING`, once.
- The connection string's host is our public host, without a port.
- A client that must dial the bus port sets `custom_endpoint_address` to `sb://host:CLOUD_BUS_PORT` *(not confirmed)*.
- `tests/live/cloud_bus.py` runs the official client against a running bus.

## Sign-in

- A SAS token made from the key's name and secret, sent on `$cbs`, for one entity or for the namespace.
- An Entra token for `https://servicebus.azure.net`, from the same token address as the vault, with the scope `https://servicebus.azure.net/.default`.
- SASL PLAIN: the user is the key's name and the password is a SAS token.
  The Service Bus client does not use PLAIN *(not confirmed)*.
- A token for one audience is refused by the other services: the vault, storage and the bus.
- The key's name prefix decides which entities a connection may open.
  The same prefix applies to forwards, rules and dead letter targets.

## What is answered

- Queues and subscriptions: send, receive with peek lock, receive and delete, complete, abandon, defer, dead letter with a reason, lock renewal, peek, deferred messages by sequence number.
- Scheduled send and cancel, for queues, subscriptions and topics.
  On a topic the copies go to each subscription, and one sequence number covers them all.
- Sessions: accept one by id or the next free one, the session lock and its renewal, the session state, and the list of session ids.
- A next free session that is busy makes the link wait up to 60 seconds *(our choice, not read from Azure)*.
- Batches, duplicate detection, time to live and the maximum delivery count from the entity's settings.
- Expired messages go to the dead letter queue only when the entity sets `dead_letter_on_expiry`; otherwise they are dropped *(Azure's default, not confirmed here)*.
- Topics and subscriptions with SQL and correlation rules, auto forwarding and dead letter forwarding, with 4 hops at most.
- Transactions on one entity, through the coordinator link.
- The administration calls over HTTPS, with Atom XML, paging and ETags.
- Entity status: active, disabled, send disabled and receive disabled.
- Auto delete on idle: `delete_idle` in `app/cloud/bus/admin.py` deletes idle entities, but nothing runs it on a timer yet.
  An entity's idle time is measured from its last send, receive or call, at most once a minute.

## Limits

- A frame is at most 1 MB, and a link can have a bounded buffer.
- A connection has 256 links at most, and the server has 200 connections at most.
- The sign-in must finish within 10 seconds, or the connection is closed.
- An administration body is at most 1 MB.
- A forward loop stops after 4 hops, and the message stays where the last hop stopped *(not confirmed)*.

## Not answered

- Partitions, the `$Transfer` sub-queues, and any call not listed above.
  Those get a refusal or a 501.
