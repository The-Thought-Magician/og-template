# Monitor: Google Cloud Logging and Cloud Monitoring

This is the Google part of the monitor, in `api/app/cloud/monitor/google*.py`.
It answers the JSON calls of Cloud Logging v2 and Cloud Monitoring v3, and the same calls over gRPC.
Nothing here calls a real cloud.
Tested with a fake, not live.

## Files

- `google.py`: routing by path, the reply and refusal shapes, and the gRPC names.
- `google_routes.py`: the route table, one line per method and path.
- `google_names.py`: resource names, RFC 3339 times, page tokens, page sizes and flags.
- `google_filter.py`: the filter language (restrictions, AND, OR, NOT, `-`, parentheses, `=~` and `!~`).
- `google_entries.py`: entries (write, list, tail), logs (list, delete).
- `google_config.py`: sinks, exclusions, log-based metrics, buckets, views, links, log scopes, saved queries, settings, CMEK settings, locations, uptime checks, monitored resource types.
- `google_series.py`: time series (create, create for a service, list with an aligner and a reducer).
- `google_query.py`: the Monitoring Query Language, as a subset.
- `google_alerts.py`: alert policies and notification channels.
- `google_alarms.py`: the alarm rules for alert policies, the channel actions, and the publisher to our Pub/Sub topics.
- `google_grpc.py`: the services, and the map from a gRPC method to a REST call.
- `google_tables_logging.py`: the gRPC message and enum tables of Cloud Logging.
- `google_tables_monitor.py`: the gRPC message and enum tables of Cloud Monitoring.

## Calls answered

Cloud Logging, REST:

- `POST /v2/entries:write`, `POST /v2/entries:list`, `POST /v2/entries:tail`.
- `POST /v2/entries:copy` is refused with UNIMPLEMENTED, because it needs Cloud Storage.
- `GET /v2/{parent}/logs`, `DELETE /v2/projects/P/logs/ID`.
- Sinks, exclusions, and log-based metrics: create, list, get, update (PUT), patch, delete.
- `GET /v2/monitoredResourceDescriptors` answers the `global` type only.
- Buckets under `projects/P/locations/L/buckets`: create, createAsync, list, get, patch, updateAsync, delete, undelete.
- Views and links under a bucket, and log scopes and saved queries under a location: create, list, get, patch, delete.
- `settings` and `cmekSettings` of a parent: get and patch.
- `GET /v2/projects/P/locations/L` answers the location.

Cloud Monitoring, REST:

- `POST /v3/{name}/timeSeries` and `POST /v3/{name}/timeSeries:createService` write points.
- `GET /v3/{name}/timeSeries` lists series with a filter, an interval, a view, an aligner and a reducer.
- `POST /v3/{name}/timeSeries:query` runs the MQL subset.
- Alert policies: create, list, get, patch, delete.
- Notification channels: create, list, get, patch, delete, `sendVerificationCode`, `verify`, `getVerificationCode`.
- Uptime check configs: create, list, get, patch, delete. Nothing runs them.
- `GET /v3/uptimeCheckIps` answers an empty list.

gRPC, in `google_grpc.py`:

- `google.monitoring.v3.MetricService`: `CreateTimeSeries`, `CreateServiceTimeSeries`, `ListTimeSeries`.
- `google.monitoring.v3`: the alert policy, notification channel, uptime check and query services, as the REST calls above.
- `google.logging.v2.LoggingServiceV2`: `WriteLogEntries`, `ListLogEntries`, and `TailLogEntries`.
- `TailLogEntries` is bidirectional, as in Google. Each request message gets the one response the JSON door gives, and the stream ends when the client ends its requests.
- Each gRPC call and each stream message is one call of the JSON door's code, with the same sign-in: the bearer token is checked for every message.
- `google.logging.v2.ConfigServiceV2`: sinks, exclusions, buckets, views, and the settings and CMEK settings of a parent.
- `google.logging.v2.MetricsServiceV2`: log-based metrics, create, get, list, update and delete.
- A gRPC call goes through the same route table as its REST call, so each operation is written once.
- A reply that carries an error object is raised as a gRPC status with the same code, so a partly written batch is not reported as done.
- The bearer token is read from the `authorization` metadata.

## Keys and names

- A key with `--monitor PREFIX` may use only the names that start with the prefix.
- The log name is `projects/P/logs/ID`, with the ID percent-encoded, so `app/web` is `app%2Fweb`.
- A log-based metric or a name with slashes is kept whole after its parent.
- The metric of a series is named `metricDescriptors/TYPE` when a key's prefix is checked.
- Every stored item is keyed by its parent and its full name.

## Filters

- The same grammar runs over log entries, series, sinks, exclusions and alert log matches.
- `severity` compares on the Google scale (DEBUG, INFO, NOTICE, WARNING, ERROR, CRITICAL, ALERT, EMERGENCY), not on the letters.
- A regular expression (`=~`, `!~`) runs in its own process with its time limit, through `patterns.Matcher`.
- A filter over 20000 characters, nested deeper than 20, or with a syntax error is refused.

## Monitoring query language

- The subset is `fetch RESOURCE :: METRIC`, then `filter` (labels joined by `&&`), `within` (up to 30 days), `every`, and `group_by [labels], REDUCER`.
- The reducers are mean, sum, min, max and count.
- Any other stage is refused with INVALID_ARGUMENT, in the words of the stage.
- PromQL is not run. A policy with a PromQL, MQL or SQL condition is refused when it is made.

## Alert policies

- A policy is kept as an alarm of the monitor, with its JSON in the alarm's settings, and the background step evaluates it every 60 seconds.
- A threshold condition compares each series' aligned value over its duration. The trigger count is "M of N" per series. A percent trigger counts the series.
- An absence condition alarms when a series has no point in its duration.
- A log-match condition alarms when an entry matches its filter in the last minute. A log-based policy needs `alertStrategy.notificationRateLimit`.
- The combiner OR alarms when one condition alarms. AND alarms when all do.
- A channel of type `pubsub` sends to one of our Pub/Sub topics. A channel of type `webhook_tokenauth` sends to its URL through `topics/push.py`. A channel of type `email` sends to its address only when `CLOUD_TOPIC_EMAIL` is on.
- Any other channel type is refused when the policy is made, with the reason.

## Limits

- A write takes at most 1000 entries, 256 KB an entry and 10 MB a request. Not confirmed: the facts give no size limit, so these are ours.
- A list takes a page of up to 1000 entries, and a page token is a position, not a secret.
- A tail is one message of the last buffer window, up to 1000 entries. A live stream is not kept open over this door.
- A stream over gRPC carries at most 1000 request messages. A longer stream is ended with `RESOURCE_EXHAUSTED`.
- A series list (`timeSeries.list`) and an MQL query (`timeSeries:query`) answer a page of `pageSize` series: the default is 50, and the most is 1000.
- A `nextPageToken` is a position in the results of one request. A token sent with any other filter, query or page size is refused as not for this list.
- A series write takes at most 200 series and 200 points, and one point per series per request.
- An exclusion limit is 10 for each parent.
- The budget of one read is the base's: rows, seconds and size.

## Not confirmed

- The logging tables in `google_tables_logging.py` were checked against Google's published `.proto` files at commit 376e6be375320fe2b5c3539e2de10752406fff4b.
- The monitoring tables in `google_tables_monitor.py` were not checked.
- Not served over gRPC: the deprecated `LogSink.outputVersionFormat` and `LogMetric.version`, `LogEntry.metadata`, and the label value type of a metric label (its enum values would clash with the metric value type in one package).
- `Distribution.BucketOptions` is read as three optional fields, not as a oneof.
- Some gRPC tables are partial. The fields a handler reads are in the tables, and the others are dropped.
- The enums of the gRPC tables are nested in their messages, as in the `.proto` files, so enums of different messages may share value names. The nesting is read from the names (`Outer_Inner`), and no run has yet shown that protobuf accepts the file.
- The list of log names is read over all logs of the scope, and more than 1000 of them are refused as too many.
- Google's metric retention is not in the facts, so points are kept until a rule is set. `RETENTION` is empty.
- Log bucket retention is stored but not applied to entries.
- Sinks write nowhere. Their writer identity is a placeholder at `local.invalid`.
- Verification codes are stored, but no code is sent to the channel, so a real `verify` needs the code from a test.
- The uptime checks and the checker addresses are stored, but no check runs.
- The operations of createAsync and updateAsync are answered as done at once, and are not kept for `operations.get`.
- Entries older than the retention, or more than 24 hours ahead, are listed as written.
- The alarm publisher to Pub/Sub topics takes the server's settings, as the base passes them. No run has yet shown this.
- The official Python logging client's paging, and the Monitoring client's default page size, were not read.

## Tests

- `tests/cloud/test_monitor_google_units.py`: names, times, page tokens, the filter, MQL, the route table and the gRPC tables, with no database.
- `tests/cloud/test_monitor_google_grpc_units.py`: every served gRPC method has a form, the forms, the error reply as a refusal, and the filter's refusals, with no database.
- `tests/cloud/test_monitor_google_entries_http_db.py`: write, list, tail, list logs and delete a log through the HTTP door, with their refusals, and the log-based metrics and the tail over gRPC, on the database.
- `tests/cloud/test_monitor_google_db.py`: entries, sinks, series, a threshold policy that alarms, and a refused channel, on the database.
- `tests/live/cloud_monitor_google.py`: the official Logging and Monitoring clients, against a running server.

Tested with the official clients: google-cloud-logging 3.17.3 and google-cloud-monitoring 2.32.0 on 2027-01-02, passed.
