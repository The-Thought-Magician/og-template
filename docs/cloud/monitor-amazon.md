# Amazon: CloudWatch Logs, CloudWatch metrics and alarms

The server answers the calls of the official AWS SDK for Python (boto3) for CloudWatch Logs and CloudWatch.
It is our own monitor: nothing is sent to a real AWS account.
The base is in `monitor.md`.

## Pointing a client at the server

```python
import boto3

logs = boto3.client(
    "logs",
    endpoint_url="https://our.host",
    aws_access_key_id=KEY,
    aws_secret_access_key=SECRET,
    region_name="us-east-1",
)
metrics = boto3.client("cloudwatch", endpoint_url="https://our.host", ...)
```

The key must be one of ours, made with `--monitor PREFIX`.
Names a key may use must start with its prefix.
Lists show only the names the key may use.

## What is served

- CloudWatch Logs (`Logs_20140328.<Operation>`, JSON 1.1): the 118 operation names listed in the facts file's section 8, each with a handler.
- CloudWatch (`GraniteServiceVersion20100801.<Operation>`, JSON 1.0): the 59 names listed in its section 10, each with a handler.
- The facts file's headings say 119 and 60 operations; the lists hold 118 and 59. Not confirmed which is right.
- Each answer is the model's shape, with the error names the model gives.

## Served for real

- Log groups, streams, and `PutLogEvents` with the limits of the model (14 days old, 2 hours ahead, 24 hours of span, 1 MB batch).
- `GetLogEvents` and `FilterLogEvents`, with page tokens.
- Filter patterns: plain words, quoted phrases, `?` for OR, `-` for exclusion, JSON selectors with `{ $.a = "x" && ... }`, and space-delimited `[a, b = 5, ...]`.
- Retention, deletion protection, tags, and metric filters (a matching event writes a point of its metric at once).
- `StartQuery` runs a Logs Insights subset (below) at once; `GetQueryResults` pages the rows.
- `StartLiveTail` stays open: it sends a sessionStart, then a sessionUpdate every second (at most 500 shown, newest first kept), and a SessionTimeoutException after 3 hours (see Not confirmed).
- `PutMetricData`, `GetMetricStatistics`, `GetMetricData` (single metrics only), `ListMetrics`.
- Metric alarms: one statistic over the last periods, against a threshold, with `DatapointsToAlarm`, `TreatMissingData`, and the `M of N` rule.
- Composite alarms, with a rule of `ALARM("x")`, `OK("x")`, `INSUFFICIENT_DATA("x")`, `TRUE`, `FALSE`, `NOT`, `AND`, `OR`, and parentheses.
- Alarm history, `SetAlarmState`, `Enable` and `DisableAlarmActions`.
- Dashboards, insight rules, mute rules, query definitions, lookup tables, policies, tags: stored and read back. Nothing acts on them.

## Actions of an alarm

- An action is an SNS topic ARN, and goes to our own SNS topic through `topics/amazon_publish.py`.
- Each state has its own list (ALARM, OK, INSUFFICIENT_DATA), as in AWS.
- Actions are off when `DisableAlarmActions` is called.
- Any other action (EC2, Auto Scaling, Systems Manager, a URL) is refused when the alarm is made, with `InvalidParameterValueException`.

## Logs Insights subset

- Commands: `fields`, `display`, `filter`, `stats`, `sort`, `limit`.
- Filters: `=`, `!=`, `<`, `<=`, `>`, `>=`, `like "text"`, `like /regex/` (on `@message`, with the regex limits), `not`, `and`, `or`, parentheses.
- Fields: `@message`, `@timestamp`, `@logStream`, `@log`, `@ingestionTime`, the entry's fields, and the paths of its JSON body.
- Aggregates: `count`, `sum`, `avg`, `min`, `max`, `count_distinct`, with `by`.
- Refused as not built: `parse`, `dedup`, `bin`, `pattern`, and the other commands. SQL and PPL queries are refused.

## Refused, and why

Each call below needs another AWS service, so our server alone cannot answer it.
It gets `InvalidParameterException` (Logs) or `InvalidParameterValueException` (CloudWatch).

- Export to S3, import, delivery to S3, Firehose, Kinesis, or X-Ray, and their destinations.
- Subscription filters and destinations (Kinesis, Lambda, Firehose).
- KMS keys, and CloudWatch metric streams (they send to Firehose).
- OpenSearch integrations, and syslog configurations.
- S3 table integrations, and cross-account observability.
- Scheduled queries, and log alarms (they need a scheduler and a role).

The calls below are not built, and are refused:

- Anomaly detection (`*LogAnomalyDetector`, `ListAnomalies`, `UpdateAnomaly`, `*AnomalyDetector`).
- Insight rule reports, managed insight rules, and metric widget images.
- Metric math in alarms, and PromQL alarms.

## Limits

- Log events: 10,000 per batch, 1 MB per event, 1 MB per batch, 26 bytes counted for each event.
- A metric put: 1,000 metrics per call, 150 values per metric, 30 dimensions.
- A metric read: 1,440 datapoints per statistics call, 100,800 per `GetMetricData`.
- A query reads at most 200,000 rows, for at most 10 seconds, and keeps at most 32 MB.
- A filter pattern is at most 1,024 characters. A regex is at most 256 characters and runs in its own process.
- A log group has at most 100 metric filters.
- An alarm action list holds at most 5 ARNs per state.
- A `DescribeQueries` answer is the key's own queries: its log-group prefix and filters are in the database query, and at most 1,000 queries are read and at most 1,000 are answered.
- A list of alarms reads at most 1,000 alarms of the key, and `MaxRecords` is 1 to 100.

## Retention of points

- Periods under 60 seconds are kept 3 hours.
- 60-second points are kept 15 days.
- 300-second points are kept 63 days, and from 15 days are merged into 5-minute points.
- 3600-second points are kept 455 days, and from 63 days are merged into hourly points.

## Not confirmed

- Whether the official client always chooses JSON for CloudWatch, and never CBOR: botocore 1.45.11 picks JSON.
- The event-stream framing of `StartLiveTail` is from the model and botocore's parser. Not confirmed: the exception frame form (`:message-type` exception with `:exception-type`), and that the client reads a stream ended by an exception frame.
- Not confirmed: the live tail matches entries by their timestamp, not by ingestion time, and keeps the newest 5,000 rows read per second.
- The HTTP status of the 21 Logs exceptions the model does not annotate: we use 400, as the official StartLiveTail page does for its errors.
- The `stream-` host prefix of `StartLiveTail`: the server takes the call at the base host, as the other calls are.
- The buckets of a metric read start at `StartTime`, not at the period's boundary.
- `GetMetricData` answers one page, with no `NextToken`. Over the limit, its last points are cut and `StatusCode` is `PartialData`.
- `StartQuery` answers the whole query at once. The service runs it in the background.
- `ListAggregateLogGroupSummaries` groups only by log group class, not by data source.
- `DescribeFieldIndexes` and `DescribeConfigurationTemplates` always return an empty list.
- Alarm mute rules are stored, and are not applied to the alarms.
- Dashboards are stored, and are not drawn.
- The account in our ARNs is `000000000000`, a placeholder. The region is the server's region.
- An ARN that ends in `:*` names every item, so its key is `*`. The facts do not say this; it is our reading.
- `PutQueryDefinition` without a `queryDefinitionId` makes a new UUID and answers with it. The facts do not say this; it is our choice.

## Tests

- `tests/cloud/test_monitor_amazon_units.py` covers the filter patterns, the Insights parser, the operation tables, the frames, and the composite rule.
- `tests/cloud/test_monitor_amazon_db.py` covers events, metrics, and one alarm step, on the database.
- `tests/live/cloud_monitor_amazon.py` runs the official boto3 clients against a running server. It passed with the official client (boto3 1.45.11) on 2027-01-02: every call answered, against our server on localhost.
- The coverage goal is 100% lines and branches, and it is not measured.
