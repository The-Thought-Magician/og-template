# Monitor: Azure Logs Ingestion, log queries, metrics, metric alerts and action groups

This is the Azure part of the monitor, in `api/app/cloud/monitor/azure*.py`.
It answers the REST calls of Logs Ingestion, the log query API, the metrics batch read, the custom metric push, metric alerts and action groups.
Every call is plain REST, so no gRPC is served for Azure.
Nothing here calls a real cloud.
Tested with a fake, and with the official clients (see the live script below).

## Files

- `azure.py`: routing by path, the reply and the refusal shapes, and the evaluation hook.
- `azure_routes.py`: the route table, one line per method and path, and the API each one signs in for.
- `azure_common.py`: the error names and statuses, the JSON body and query readers, ARM IDs and the list of items.
- `azure_auth.py`: the sign-in for each API's audience, and the monitor-prefix check.
- `azure_time.py`: ISO 8601 durations, times and timespans, and the stamps the answers carry.
- `azure_ingest.py`: Logs Ingestion (gzip, the size limits, the column names, the rows).
- `azure_kql.py`: the KQL parser for the subset this server runs.
- `azure_kql_eval.py`: the KQL evaluator (expressions, functions, the operators after the table).
- `azure_query.py`: the log query calls (workspace, resource, batch, metadata).
- `azure_metrics.py`: the custom metric push and the metrics batch read.
- `azure_alerts.py`: metric alert rules (checks, make, read, change, list, delete, status).
- `azure_groups.py`: action groups (checks, make, read, change, list, delete, test notifications, subscribe).
- `azure_alarms.py`: the evaluation of a rule, the dimension filters, and the actions of action groups.

## Calls answered

Logs Ingestion:

- `POST /dataCollectionRules/{rule}/streams/{stream}?api-version=2023-01-01`: writes the rows and answers 204.

Log queries:

- `POST` and `GET /v1/workspaces/{workspace}/query`: one query, with `query`, `timespan` and `workspaces`.
- `POST` and `GET /v1/subscriptions/.../query`: the same over a resource.
- `POST /v1/$batch`: up to 100 requests, each with its own status; a failed one does not undo the others.
- `GET` and `POST /v1/workspaces/{workspace}/metadata`: the tables of a workspace and their columns.

Metrics:

- `POST /subscriptions/{sub}/metrics:getBatch`: the batch read, with `starttime`, `endtime`, `interval` (an ISO duration or `FULL`), `metricnamespace`, `metricnames`, `aggregation`, `top`, `orderby`, `filter` and `rollupby`.
- `POST /{resource}/metrics`: the custom push of one resource, one point a minute.

ARM metric alerts (`Microsoft.Insights/metricAlerts`):

- `GET` by subscription and by resource group, `GET`, `PUT`, `PATCH` and `DELETE` of one rule.
- `GET` of the status of a rule, and of one status by name.

ARM action groups (`Microsoft.Insights/actionGroups`):

- `GET` by subscription and by resource group, `GET`, `PUT`, `PATCH` and `DELETE` of one group.
- `POST .../createNotifications`, `GET .../notificationStatus/{id}` and `POST .../subscribe`.

## What is refused, and why

- KQL: a `let` or `set` statement, a management command (it starts with `.`), and every operator not listed below are refused with `BadArgumentError`.
- KQL operators run: `where`, `project`, `take` and `limit`, `top ... by`, `sort by` and `order by`, and `count`.
- KQL functions run: `now`, `ago`, `datetime`, `tostring`, `toint`, `tolong`, `toreal`, `todouble`, `strlen`, `tolower`, `toupper`, `isnull`, `isnotnull`, `isempty`, `isnotempty`, `not`, `iff`, `iif` and `coalesce`.
- KQL text operators: `has`, `contains`, `startswith`, `endswith` (and `_cs` forms), `in`, `between`, and `matches regex`.
- A regular expression is checked and run by the monitor's safe pattern runner (`patterns.py`), with its length, depth and repeat limits.
- Metric alert criteria: a dynamic threshold, a web test, and a PromQL criterion are refused when the rule is made.
- Metric alert actions: an action group's SMS, voice, ITSM, runbook, logic app, function, ARM role, Event Hub and app push receivers are refused when the alert is made, because this server has no service for them.
- Webhooks go to our web push queue, and emails go to our email queue only when `CLOUD_TOPIC_EMAIL=true`.
- Test notifications to the other receiver kinds are listed with the status "Not sent".
- A receiver the push queue refuses (an address the server will not send to, or email when it is off) is listed with "Not sent" and its reason; the other receivers are still queued.
- A regular expression in a `sort by`, `order by` or `top` is refused when the query runs.
- The batch read: `rollupby` splits the series by the named dimensions, and `orderby` sorts them by the sum of the statistic, which is an approximation of Azure's order.

## Limits

- One query reads at most 500,000 rows and about 100 MiB, within the `Prefer: wait` time (default 3 minutes, most 10 minutes).
- A batch has at most 100 requests.
- A query names at most 100 workspaces or resources.
- One ingestion call is at most 1 MB, compressed and uncompressed; one field is cut at 64 KB.
- A column name starts with a letter, has letters, digits and `_`, is at most 45 characters, and is not a reserved name; a row that breaks this is refused (not confirmed, see below).
- A batch read names at most 50 resources and 20 metrics.
- A batch read answers at most 10,000 intervals of each series, so a short interval over a long span is refused (not confirmed).
- A query is at most 16,384 characters, nested at most 64 levels, and a number or time span in it is at most 30 characters (not confirmed).
- A time is a year from 1900 to 9000, and a duration is at most twelve years (not confirmed).
- A metric alert rule names at most 100 resources, 20 criteria, 20 action groups and 10 dimensions per criterion (not confirmed).
- A push holds at most 1000 series, has at most 10 dimensions, and has a time within 20 minutes before and 5 minutes after now.
- An alert's evaluation frequency and window are 1 minute to 1 day, and the window is at least the frequency.
- A list of ARM items is cut at 1000, and there is no next link (not built).
- Rate limits (requests a minute per DCR, per subscription, per workspace) are not built.

## How the scopes work

- A workspace, a resource, or a DCR ID is a scope in this server, and its tables are the log groups with that scope.
- The DCR ID is the scope that ingestion writes to, and the workspace ID is the scope that queries read from.
- This server takes the two IDs to be the same when a client uses the DCR ID as the workspace ID (not confirmed: Azure does not say this in the facts).
- A stream's table is its name without `Custom-`, so `Custom-MyTable_CL` is the table `MyTable_CL`.
- A resource query reads the tables whose scope is the resource's own ID (not confirmed: the real resource-centric query works on the resource's workspace).
- A custom push stores one metric per resource, namespace, name and dimension set.
- An alert reads the metrics of its rule's resources, with the dimensions its criteria name.

## Not confirmed

- The query host: the SDK uses `api.loganalytics.io`, and the docs example uses `api.loganalytics.azure.com`; this server serves the path, so both hosts reach it.
- The query error names other than `BadArgumentError` (the syntax and table errors), and the inner error codes.
- The 204 answer when the scope has no data at all (the facts say it, the rule for a table with no rows is not given).
- The status and body of a custom push (the facts do not give them); this server answers 200 with no body.
- The default timespan of a batch read (five minutes here) and the default interval (one minute here).
- The missing-data rule of a metric alert: a window with no points keeps the state here.
- Whether a metric alert with several resources fires once or per resource: here it fires when any resource breaches.
- The status names of a metric alert (one per monitored resource here) and the states of a notification (here it stays "Queued", because the sending is not tracked).
- The retention of custom metrics: none is set here, so points are kept until a rule is added.
- The retention of log rows: 30 days by default here, the least the facts give.
- The 413 and 500 answers of ingestion, and the error names for an unknown API version.
- The answer of a PUT of a metric alert: the facts list 200 only, so a new rule is answered 200 too.
- The window size of a metric alert when it is left out: it is one evaluation period here (the facts do not give the default).
- The metric namespace of a static criterion: it is optional here, and a criterion without one matches any namespace.
- The status of a bearer token that is not ours or whose key is gone: 403 InvalidAuthenticationToken here, as the facts give for a malformed token.
- The number of intervals a batch read may answer: 10,000 here.
- The audience of the ARM and push tokens: `https://management.azure.com/` and `https://monitoring.azure.com/`, as the facts give them.

## Sign-in

- Each API checks the bearer token for its own audience: `https://monitor.azure.com` for ingestion, `https://api.loganalytics.io` for logs, `https://metrics.monitor.azure.com` for the batch read, `https://monitoring.azure.com/` for the push, and `https://management.azure.com/` for ARM.
- The token is one of our own tokens, and its key's monitor prefix is checked against each name.
- The token is read with `tokens.check` and `auth.server_secret`, and its key is read from the database, so no private helper of `auth.py` is used.
- `auth.py` issues the monitor audiences too, with their scopes.
- `AZURE_AUDIENCES` in `auth.py` lists the five monitor scopes, so a client can get a monitor token.
- The Key Vault check in `auth.py` still accepts only its own audience.

## Checks that need the machine

- The live script `tests/live/cloud_monitor_azure.py` passed on 2027-01-02 with azure-monitor-ingestion 1.1.0, azure-monitor-query 2.0.0 and azure-monitor-querymetrics 1.0.0.
  It has no alert step, so alerts are tested with a fake only.
