# Monitor: our own logs, metrics and alarms

The monitor is part of `python -m app.cloud`, next to the queues, topics, secrets and Service Bus.
It answers the monitor calls of four clouds on one server, so a client of Amazon, Google, Azure or Oracle only changes its address and its keys.

Nothing here calls a real cloud.
The Amazon live check passed on 2027-01-02 (see [monitor-amazon.md](monitor-amazon.md)); the other clouds are tested with a fake, not live.

## What it answers

- Amazon: CloudWatch Logs, and CloudWatch metrics and alarms (JSON, header `X-Amz-Target`).
- Google: Cloud Logging v2 and Cloud Monitoring v3 (JSON on `/v2/entries:` and `/v3/`, and gRPC).
- Azure: Logs Ingestion, log queries (KQL), metrics, metric alerts and action groups (paths under `/providers/Microsoft.Insights/`).
- Oracle: Logging ingestion, log search, logging management, and Monitoring (paths `/20200831/`, `/20190909/`, `/20200531/`, `/20180401/`).

## The base

The base is in `api/app/cloud/monitor/`.

- `common.py`: `Problem` (a refusal with a kind), `Reply` (a reply that is not a plain 200), `Rule` (how long points are kept).
- `budget.py`: the limit on one read: rows, seconds and size.
- `logs.py`: log groups, streams, entries, pages, scans with a filter, and retention.
- `metrics.py`: metrics, points, statistics (Sum, Average, Minimum, Maximum, SampleCount, percentiles), and retention with coarser points.
- `alarms.py`: the evaluation step, the "M of N" rule with missing data, history, and actions.
- `patterns.py`: regular expressions from a client, checked before they run and run in their own process.
- `__init__.py`: routing, the reply and refusal shapes, the gRPC bridge, and the two background steps (`tick` for alarms, `expire` for retention).
- `amazon.py`, `google.py`, `azure.py`, `oracle.py`: one part each. These files are stubs until their part is written. Each stub answers "not built yet" in its cloud's error shape.

A part exports the names listed in the docstring of `api/app/cloud/monitor/__init__.py`.
A part names each `Problem` kind in its own words, in `NAMES`.

## GRPC

`api/app/cloud/grpc/` serves gRPC on `CLOUD_GRPC_PORT`.
The default is 0, which is off.
The server listens on 127.0.0.1.
With `CLOUD_TLS_CERT` and `CLOUD_TLS_KEY` set, it uses TLS.
Set one of the two without the other, and the server does not start.
A list read takes at most 1000 rows, and a key's prefix is applied in the query itself.

- `messages.py` builds message classes at start from compact tables of names, numbers and types. Well-known types (Timestamp, Duration, Struct, and the like) come from the protobuf package.
- `calls.py` turns a gRPC call into the same JSON object the JSON door gets, and calls the same answer. The reply object is turned back into the response message. A refusal becomes the gRPC status for its HTTP status.
- A part that serves gRPC exports `grpc_services(invoke)`. The base collects them with `grpc_handlers`.
- `rest.py` runs a gRPC call of a part whose tables map each method to a REST call (API Gateway, Certificate Manager, Cloud Run): one transaction, the part's own answer, and the same refusals.
- `operations.py` serves `google.longrunning.Operations` for all of them, once: a server takes one handler per service name. The first part whose REST door claims the operation's name answers it; WaitOperation is UNIMPLEMENTED.

Limits: a message is at most 4 MB, and 100 calls run at once.
The bearer token is read from the `authorization` metadata.

## Keys

`--monitor PREFIX` on the key-add command limits a key to the log groups, namespaces, metrics and alarms whose names start with the prefix.
Each part applies the prefix to its calls and its lists.
An empty prefix means every name.
No prefix means none.

## Limits

- One read reads at most 200,000 rows, runs at most 10 seconds, and keeps at most 32 MB (`budget.py`).
- A regular expression is at most 256 characters, nests groups at most 8 deep, and has at most 12 repeats.
- A regular expression may not have backreferences or lookarounds, and may not repeat a group that repeats or chooses.
- Each subject a regular expression reads is cut to 4096 characters.
- A regular expression runs in its own Python process. The process is killed by its PID when the read's time runs out.
- A page holds at most 10,000 entries or points.
- Alarm evaluation is 10 to 86,400 seconds apart, set by `period` in the alarm's settings.
- Each alarm is evaluated in its own transaction, so one bad alarm does not hold back the others.

## Alarm actions

- `topic`: one of our own topics, sent through the cloud's publisher. Only a cloud that has a publisher may use it.
- `push`: a web address, sent through `topics/push.py`. It must pass the same address rules as a topic push.
- `email`: an address. It is only allowed when `CLOUD_TOPIC_EMAIL=true`.

An action the server cannot send is refused when the alarm is made, with the cloud's error.
A change of state writes its history row and its actions in one transaction.
So an action is sent once, and only when the change is kept.

## Background steps

The background loop runs `tick` on every pass, which evaluates the alarms that are due.
It runs `expire` every few minutes, which removes entries and points kept past their retention, in batches of 1000.
A test turns the loop off and calls these steps directly.

## Not confirmed

- Not confirmed: whether the Python client of Cloud Logging, which uses gRPC by default, uses the same paths as the Monitoring client. The Google part decides this.
- Not confirmed: how Oracle's per-operation endpoint for PostMetricData is reached. The facts file says the SDK has no per-operation option, so a second client with another address is needed. The Oracle part decides this.
- Not confirmed: the HTTP status for each Amazon Logs error that the model does not give one. The stub uses 400.
- Not confirmed: the version floors of `grpcio` and `protobuf` in `api/pyproject.toml`. They were set without a check against the lock file, and `uv.lock` was not touched.
- Not confirmed: that a regular expression's process always starts fast enough on the target machine. The time limit is measured from the first call.

## Tests

- `api/tests/cloud/test_monitor_base.py`: refusals, budgets, patterns, metric and alarm arithmetic, gRPC tables and calls, routing, and replies. No database.
- `api/tests/cloud/test_monitor_base_db.py`: logs, metrics, retention, alarms, actions, and the HTTP door. Uses the database.
- Each part adds its own `test_monitor_<cloud>*.py`, `tests/live/cloud_monitor_<cloud>.py` and `docs/cloud/monitor-<cloud>.md`.

The live scripts call the official clients against a running server.
