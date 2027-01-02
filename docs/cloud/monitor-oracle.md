# Monitor: Oracle Cloud Logging, Log search and Monitoring

This is the Oracle part of the monitor, in `api/app/cloud/monitor/oracle*.py`.
It answers the JSON calls of Oracle's Logging ingestion, Log search, Logging management and Monitoring.
Nothing here calls a real cloud.
Tested with a fake. The live check passed with the official client (oci 2.195.1) on 2027-01-02: log group, log, log search, metric write and summary, and an alarm on one of our topics.
Every fact the facts file lists as not found is marked "Not confirmed" below.

## Files

- `oracle.py`: the part's name, the path prefixes, the error shapes, retention and the publisher.
- `oracle_routes.py`: the route table, one line per method and path, and the dispatch.
- `oracle_base.py`: stored items, log lookups, times, durations, and the pages of a list.
- `oracle_ingest.py`: PutLogs, which writes the entries of a batch to a log.
- `oracle_search.py`: SearchLogs, which runs a query over the logs of its streams.
- `oracle_lql.py`: the Logging query language, read into a tree.
- `oracle_lql_eval.py`: the filters and the operators of a query, run over the rows.
- `oracle_logs.py`: log groups, logs, saved searches, unified agent configurations, work requests and services.
- `oracle_metrics.py`: PostMetricData, ListMetrics and SummarizeMetricsData.
- `oracle_mql.py`: the Monitoring query language (MQL), read into a tree.
- `oracle_mql_eval.py`: a metric query run over the stored points, with its predicate and its joins.
- `oracle_alarms.py`: alarms, their rules, their evaluation, their status and history, and the publisher to our topics.
- `oracle_suppress.py`: alarm suppressions, and the suppression actions of an alarm.

## Calls answered

Signing: every call is checked by the HTTP signature of Oracle's SDK (`auth.oracle_caller`).
The key id is read as `tenancy/user/fingerprint`, and the tenancy is the first part.
Not confirmed: the key id format and the default signer of the official SDK.

Logging ingestion (`/20200831`):

- `POST /logs/{logId}/actions/push` (PutLogs) writes the entries of one or more batches.
  An entry's data is cut to 10,000 characters, as Oracle truncates it.
  The batch's source, type and subject are kept as fields of each entry.
  A disabled log takes no entries (refused).

Log search (`/20190909`):

- `POST /search` (SearchLogs) runs a Logging query over a time range.
  A stream is `"<compartment>[/<log group>[/<log>]]"`, by OCID or display name.
  The answer has `results`, `summary` and, when asked, `fields`.
  Paging uses `opc-next-page`, and the page is a slice of the whole answer.

Logging management (`/20200531`):

- Log groups: create, list, get, update (PUT), delete, and change compartment.
  Delete refuses a group that still has logs.
- Logs: create, list, get, update (PUT), delete, and change log group.
  Retention is 30-day steps up to 180.
- Saved searches and unified agent configurations: create, list, get, update (PUT), delete, and change compartment.
- Work requests: the list is empty, and the item reads answer "missing", because no work request is made.
- `GET /v2/registry/services` lists the source services of the logs in a compartment, by name only.

Monitoring (`/20180401`):

- `POST /metrics` (PostMetricData) writes metric streams.
  `batchAtomicity` ATOMIC writes all or none; NON_ATOMIC writes the valid ones and lists the rest.
  A datapoint must be less than two hours old and less than ten minutes ahead.
- `POST /metrics/actions/listMetrics` lists metrics by compartment, name, namespace and dimensions.
- `POST /metrics/actions/summarizeMetricsData` runs an MQL query over a time range, at a resolution.
- Alarms: create, list, status list, get, update (PUT), delete, and change compartment.
  Also history, and retrieve dimension states.
- Alarm suppressions: create, list, get, and delete.
  Also remove suppression and summarize an alarm's suppression history.

## Query languages

Logging (`oracle_lql.py`) has `search`, `where` (also bare), `top N by`, `sort by ... asc|desc`, `dedup`, `select`, `extend ... as`, `count`, and `summarize` with count, sum, avg, min and max, and `by`.
Functions built: `rounddown`, `length`, `lower`, `upper` and `tostring`.
A double-quoted name is a field name where a field is expected.
A double-quoted text after a comparison is a pattern, and `*` matches any run of characters.
A single-quoted text with `*` is also a pattern.
Comments are `--` and `/* */`.
Parameters (`$name`) are refused.
Not confirmed: the full list of Oracle's functions, and the default order of results (this server gives the oldest first).

Monitoring (`oracle_mql.py`) is `Metric[interval]{dim = "v", dim =~ "a|b*"}.groupBy(dim).stat(args) predicate`.
The interval is 1m to 60m, 1h to 24h, or 1d, and is required.
Statistics: `absent`, `avg`, `count`, `first`, `increment`, `last`, `max`, `mean`, `min`, `percentile(p)` with p between 0 and 1, `rate`, and `sum`.
`absent(period)` is 1 when a period has no point in the period before it, from 1m to 3d.
Predicates: `> >= == =~ != < <=` with a number, `in (...)`, `not in (...)`, and `absent`.
`&&` and `||` join two complete queries, and `&&` binds tighter.
Refused: arithmetic between queries, parentheses, and dimension sets joined by `&&` or `||`.
Not confirmed: the meaning of `increment` and `rate` (this server takes the rises between values in a period), and the meaning of `=~` on a number (this server allows 1 percent).

## Alarms

An alarm has a BASE rule, and any overrides, each with a query, a severity and a pending duration.
An alarm query needs a predicate and a one-minute interval.
Each minute, each rule reads the last minutes of its pending duration, and it fires only when every one breaches.
Each series (each group) has its own state, kept with the rule.
The alarm's state is the worst of its rules.
Oracle's statuses are FIRING, OK and SUSPENDED.
This server maps its insufficient-data state to OK.
Not confirmed: that mapping.
Destinations are OCIDs of our Notifications topics.
A destination that is not one of our topics is refused when the alarm is made.
Each change of state goes to each active subscription of the topic, once.
A suppression keeps the state while it covers the time, and the status reads SUSPENDED.
Rule-level history is not kept, so those history types have no entries.

## Limits and choices

- Default and maximum list sizes: 100 and 1000 (Not confirmed).
- Search: a time range of 31 days at most, and a query of 8,192 characters (Not confirmed).
- PostMetricData: 50 metric streams a call, 1,000 datapoints a stream (Not confirmed).
- Dimensions per stream: 1 to 20; a name is printable ASCII without spaces, up to 256 characters; a value is 1 to 512 characters.
- Metric resolutions: a summary may reach 7 days back at 1m, 30 days at 5m, and 90 days beyond (from the facts file's table; the rule for the steps between is Not confirmed).
- Metric retention: 14 days (Not confirmed).
- A datapoint with a count is one average of that many samples: its sum is value times count (Not confirmed).
- Metadata of a metric is checked and not kept (Not confirmed that Oracle keeps none).
- Alarm queries: the interval is 1m (from the facts file).
- Paging: the page token is the position of the next row, as a number (Not confirmed: Oracle's token form).
- Success status codes: 200 for reads and writes, 204 for deletes (Not confirmed).
- Errors: `{"code", "message"}` with `opc-request-id`; the names and statuses are Oracle's own from its common error page: `InvalidParameter` 400 for invalid values, `NotAuthorizedOrNotFound` 404 for missing or unusable items, `IncorrectState` 409 for a name that exists (Not confirmed: Oracle may use another 409 name here), `NoEtagMatch` 412 for a conditional call (if-match is refused), `PayloadTooLarge` 413 for a body or entry too large, `LimitExceeded` 400 for a count over a limit, and `TooManyRequests` 429 for too much work.
- A search time range over 31 days is `InvalidParameter` 400; a search that reads too much is `TooManyRequests` 429.
- A wildcard in a query or filter is a plain text match, never a regular expression; a pattern is at most 256 characters, and a query at most 600 tokens (Not confirmed: Oracle's limits).
- A destination of an alarm is one of the key's own topics, and a destination named twice is sent once.
- Alarm history reads at most 1,000 rows a call, and dimension states are listed in pages.
- The publisher to our topics reads the server's settings from the environment, as the Google part does, so the signing key must be readable there (Not confirmed that this is the deployed setup).

## Not confirmed

- The success status codes of every operation.
- The default and maximum values of every list, and Oracle's page token.
- The body sizes of PutLogs and PostMetricData.
- The fields of the saved search, the agent configuration, the suppression, and the update details, which the facts file did not read.
- The shape of the dimension states and of the suppression history answers.
- The key id format and the default signer of the official SDK.
- The exact service of alarm destinations: this server uses our Notifications topics only.
