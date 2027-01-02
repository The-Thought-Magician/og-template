"""Azure's monitor calls through the HTTP door on the database: each operation and each refusal that
the direct-call tests do not reach, with the token each API takes. Keys are made in the test, with a
prefix that covers every name and one that covers only "ok-" names. No cloud is called, and the
background loop is not started."""

import gzip
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app import config
from app.cloud import auth, tokens
from app.cloud import keys as cloud_keys
from app.cloud.server import create_app
from tests.reset import empty_tables

INGEST = "https://monitor.azure.com"
LOGS = "https://api.loganalytics.io"
METRICS = "https://metrics.monitor.azure.com"
PUSH = "https://monitoring.azure.com/"
ARM = "https://management.azure.com/"
SUB = "sub1"
GROUP = "rg1"
RULE = "dcr-abc"
RESOURCE = (
    f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Compute/virtualMachines/vm1"
)
ALERTS = f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Insights/metricAlerts"
ALL_ALERTS = f"/subscriptions/{SUB}/providers/Microsoft.Insights/metricAlerts"
GROUPS = f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Insights/actionGroups"
ALL_GROUPS = f"/subscriptions/{SUB}/providers/Microsoft.Insights/actionGroups"
INGEST_VERSION = {"api-version": "2023-01-01"}


@dataclass
class Door:
    http: httpx.AsyncClient
    settings: config.Settings
    client: str  # a key that may use every name
    scoped: str  # a key that may use only names starting with "ok-"

    def token(self, aud: str, key: str | None = None) -> dict[str, str]:
        """A bearer header with a token of ours for one API's audience."""
        claims = {"key": key or self.client, "aud": aud}
        value = tokens.issue(auth.server_secret(self.settings), "azure", claims, datetime.now(UTC))
        return {"authorization": f"Bearer {value}"}


def _client_of(lines: str) -> str:
    return dict(line.split("=", 1) for line in lines.splitlines())["AZURE_CLIENT_ID"]


@pytest.fixture
async def door(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Door]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
        client = _client_of(await cloud_keys.make_azure(session, cloud_settings, None, ""))
        scoped = _client_of(await cloud_keys.make_azure(session, cloud_settings, None, "ok-"))
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Door(http, cloud_settings, client, scoped)


async def send(
    door: Door,
    method: str,
    path: str,
    aud: str,
    *,
    body: Any = None,
    content: bytes | None = None,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    key: str | None = None,
) -> httpx.Response:
    """One call with the token for its API; a JSON body is sent as JSON, and `content` as it is."""
    request_headers = {**door.token(aud, key), **(headers or {})}
    return await door.http.request(
        method, path, params=params, json=body, content=content, headers=request_headers
    )


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def rows(now: datetime) -> list[dict[str, Any]]:
    when = stamp(now - timedelta(minutes=1))
    return [
        {"TimeGenerated": when, "Job": "a", "Count": 2},
        {"TimeGenerated": when, "Job": "b", "Count": 1},
    ]


async def ingest(
    door: Door, values: Any, *, rule: str = RULE, key: str | None = None
) -> httpx.Response:
    return await send(
        door,
        "POST",
        f"/dataCollectionRules/{rule}/streams/Custom-Jobs_CL",
        INGEST,
        content=json.dumps(values).encode("utf-8"),
        headers={"content-type": "application/json"},
        params=INGEST_VERSION,
        key=key,
    )


async def query(door: Door, text_value: str, *, workspace: str = RULE) -> httpx.Response:
    return await send(
        door, "POST", f"/v1/workspaces/{workspace}/query", LOGS, body={"query": text_value}
    )


def alert_body(**overrides: Any) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "severity": 2,
        "enabled": True,
        "scopes": [RESOURCE],
        "evaluationFrequency": "PT1M",
        "windowSize": "PT5M",
        "criteria": {
            "odata.type": "Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria",
            "allOf": [
                {
                    "criterionType": "StaticThresholdCriterion",
                    "name": "cpu",
                    "metricName": "Percentage CPU",
                    "metricNamespace": "Azure.VM",
                    "operator": "GreaterThan",
                    "threshold": 80,
                    "timeAggregation": "Average",
                }
            ],
        },
    }
    properties.update(overrides)
    return {"location": "global", "properties": properties}


def group_body(**receivers: Any) -> dict[str, Any]:
    return {
        "location": "Global",
        "properties": {"groupShortName": "ops", "enabled": True, **receivers},
    }


# Logs Ingestion.


async def test_rows_are_ingested_and_a_query_reads_them_over_http(door: Door) -> None:
    assert (await ingest(door, rows(datetime.now(UTC)))).status_code == 204
    found = await query(door, "Jobs_CL | where Count > 1 | project Job")
    assert found.status_code == 200
    assert found.json()["tables"][0]["rows"] == [["a"]]


async def test_a_gzip_ingest_is_read(door: Door) -> None:
    body = gzip.compress(json.dumps(rows(datetime.now(UTC))).encode("utf-8"))
    response = await send(
        door,
        "POST",
        f"/dataCollectionRules/{RULE}/streams/Custom-Jobs_CL",
        INGEST,
        content=body,
        headers={"content-type": "application/json", "content-encoding": "gzip"},
        params=INGEST_VERSION,
    )
    assert response.status_code == 204


async def test_an_ingest_with_another_api_version_is_refused(door: Door) -> None:
    response = await send(
        door,
        "POST",
        f"/dataCollectionRules/{RULE}/streams/Custom-Jobs_CL",
        INGEST,
        content=b"[]",
        headers={"content-type": "application/json"},
        params={"api-version": "2020-01-01"},
    )
    assert (response.status_code, response.json()["error"]["code"]) == (
        400,
        "InvalidRequestContent",
    )


async def test_an_ingest_row_with_a_reserved_column_is_refused(door: Door) -> None:
    response = await ingest(door, [{"TimeGenerated": stamp(datetime.now(UTC)), "id": 1}])
    assert (response.status_code, response.json()["error"]["code"]) == (
        400,
        "InvalidRequestContent",
    )


async def test_an_ingest_body_that_is_not_an_array_of_objects_is_refused(door: Door) -> None:
    response = await send(
        door,
        "POST",
        f"/dataCollectionRules/{RULE}/streams/Custom-Jobs_CL",
        INGEST,
        content=b"{}",
        headers={"content-type": "application/json"},
        params=INGEST_VERSION,
    )
    assert response.status_code == 400


async def test_an_ingest_larger_than_one_call_is_refused(door: Door) -> None:
    big = "x" * (60 * 1024)
    values = [{"TimeGenerated": stamp(datetime.now(UTC)), "Big": big} for _ in range(20)]
    response = await ingest(door, values)
    assert (response.status_code, response.json()["error"]["code"]) == (
        413,
        "RequestEntityTooLarge",
    )


async def test_an_ingest_without_a_bearer_token_is_refused(door: Door) -> None:
    response = await door.http.post(
        f"/dataCollectionRules/{RULE}/streams/Custom-Jobs_CL",
        params=INGEST_VERSION,
        headers={"content-type": "application/json"},
        content=b"[]",
    )
    assert (response.status_code, response.json()["error"]["code"]) == (401, "AuthenticationFailed")


async def test_a_malformed_token_is_refused_as_invalid(door: Door) -> None:
    response = await door.http.post(
        f"/dataCollectionRules/{RULE}/streams/Custom-Jobs_CL",
        params=INGEST_VERSION,
        headers={"content-type": "application/json", "authorization": "Bearer not-a-token"},
        content=b"[]",
    )
    assert (response.status_code, response.json()["error"]["code"]) == (
        403,
        "InvalidAuthenticationToken",
    )


async def test_a_token_for_another_api_is_refused(door: Door) -> None:
    response = await ingest(door, rows(datetime.now(UTC)))
    assert response.status_code == 204
    wrong = await send(
        door,
        "POST",
        f"/dataCollectionRules/{RULE}/streams/Custom-Jobs_CL",
        LOGS,
        content=b"[]",
        headers={"content-type": "application/json"},
        params=INGEST_VERSION,
    )
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (
        403,
        "InvalidAuthenticationTokenAudience",
    )


async def test_a_key_whose_prefix_does_not_cover_the_rule_is_refused(door: Door) -> None:
    response = await ingest(door, rows(datetime.now(UTC)), key=door.scoped)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "AuthorizationFailed")
    covered = await ingest(door, rows(datetime.now(UTC)), rule="ok-rule", key=door.scoped)
    assert covered.status_code == 204


# Log queries.


async def test_a_get_query_reads_the_rows(door: Door) -> None:
    assert (await ingest(door, rows(datetime.now(UTC)))).status_code == 204
    response = await door.http.get(
        f"/v1/workspaces/{RULE}/query",
        params={"query": "Jobs_CL | count"},
        headers=door.token(LOGS),
    )
    assert response.status_code == 200
    assert response.json()["tables"][0]["rows"] == [[2]]


async def test_a_query_over_a_workspace_with_no_data_has_no_content(door: Door) -> None:
    response = await query(door, "Jobs_CL | count", workspace="nothing-here")
    assert response.status_code == 204


async def test_a_query_without_a_body_is_answered_with_no_body(door: Door) -> None:
    response = await send(door, "POST", f"/v1/workspaces/{RULE}/query", LOGS)
    assert (response.status_code, response.content) == (200, b"")


async def test_a_query_of_a_missing_table_is_refused_in_the_log_api_words(door: Door) -> None:
    assert (await ingest(door, rows(datetime.now(UTC)))).status_code == 204
    response = await query(door, "Missing_CL | count")
    assert (response.status_code, response.json()["error"]["code"]) == (400, "BadArgumentError")


async def test_a_query_that_is_too_long_or_too_deep_is_refused(door: Door) -> None:
    long_text = "Jobs_CL | where Job == '" + "x" * 17_000 + "'"
    deep = "Jobs_CL | where " + "(" * 100 + "1" + ")" * 100
    for value in (long_text, deep):
        response = await query(door, value)
        assert (response.status_code, response.json()["error"]["code"]) == (400, "BadArgumentError")


async def test_a_management_command_and_a_let_statement_are_refused(door: Door) -> None:
    for value in (".show tables", "let x = 1; Jobs_CL | count"):
        response = await query(door, value)
        assert (response.status_code, response.json()["error"]["code"]) == (400, "BadArgumentError")


async def test_an_operator_that_is_not_built_is_refused(door: Door) -> None:
    assert (await ingest(door, rows(datetime.now(UTC)))).status_code == 204
    response = await query(door, "Jobs_CL | join kind=inner Other_CL on Job")
    assert (response.status_code, response.json()["error"]["code"]) == (400, "BadArgumentError")


async def test_a_prefer_wait_outside_the_range_is_refused(door: Door) -> None:
    assert (await ingest(door, rows(datetime.now(UTC)))).status_code == 204
    response = await send(
        door,
        "POST",
        f"/v1/workspaces/{RULE}/query",
        LOGS,
        body={"query": "Jobs_CL | count"},
        headers={"prefer": "wait=0"},
    )
    assert (response.status_code, response.json()["error"]["code"]) == (400, "BadArgumentError")


async def test_a_resource_query_with_no_data_has_no_content(door: Door) -> None:
    response = await send(
        door, "POST", f"/v1{RESOURCE}/query", LOGS, body={"query": "Jobs_CL | count"}
    )
    assert response.status_code == 204


async def test_a_batch_answers_each_request_and_keeps_the_good_ones(door: Door) -> None:
    assert (await ingest(door, rows(datetime.now(UTC)))).status_code == 204
    body = {
        "requests": [
            {
                "id": "1",
                "method": "POST",
                "path": "/query",
                "workspace": RULE,
                "body": {"query": "Jobs_CL | count"},
            },
            {
                "id": "2",
                "method": "POST",
                "path": "/query",
                "workspace": RULE,
                "body": {"query": "Missing_CL"},
            },
        ]
    }
    response = await send(door, "POST", "/v1/$batch", LOGS, body=body)
    assert response.status_code == 200
    statuses = [(item["id"], item["status"]) for item in response.json()["responses"]]
    assert statuses == [("1", 200), ("2", 400)]


async def test_a_batch_with_too_many_requests_is_refused(door: Door) -> None:
    body = {
        "requests": [
            {"id": str(n), "path": "/query", "workspace": RULE, "body": {"query": "Jobs_CL"}}
            for n in range(101)
        ]
    }
    response = await send(door, "POST", "/v1/$batch", LOGS, body=body)
    assert response.status_code == 400


async def test_the_metadata_lists_the_tables_over_http(door: Door) -> None:
    assert (await ingest(door, rows(datetime.now(UTC)))).status_code == 204
    response = await door.http.get(f"/v1/workspaces/{RULE}/metadata", headers=door.token(LOGS))
    assert response.status_code == 200
    assert [table["name"] for table in response.json()["tables"]] == ["Jobs_CL"]


async def test_a_query_key_whose_prefix_does_not_cover_the_workspace_is_refused(door: Door) -> None:
    response = await send(
        door,
        "POST",
        f"/v1/workspaces/{RULE}/query",
        LOGS,
        body={"query": "Jobs_CL"},
        key=door.scoped,
    )
    assert (response.status_code, response.json()["error"]["code"]) == (403, "AuthorizationFailed")


# Metrics: custom push and batch read.


async def test_a_push_is_stored_and_read_back_as_a_batch_over_http(door: Door) -> None:
    now = datetime.now(UTC)
    body = {
        "time": stamp(now - timedelta(minutes=1)),
        "data": {
            "baseData": {
                "metric": "Percentage CPU",
                "namespace": "Azure.VM",
                "dimNames": ["host"],
                "series": [{"dimValues": ["a"], "min": 1, "max": 5, "sum": 9, "count": 3}],
            }
        },
    }
    pushed = await send(door, "POST", f"{RESOURCE}/metrics", PUSH, body=body)
    assert pushed.status_code == 200
    read = await send(
        door,
        "POST",
        f"/subscriptions/{SUB}/metrics:getBatch",
        METRICS,
        body={"resourceids": [RESOURCE]},
        params={
            "starttime": stamp(now - timedelta(minutes=10)),
            "endtime": stamp(now),
            "metricnamespace": "Azure.VM",
            "metricnames": "Percentage CPU",
            "aggregation": "Total",
        },
    )
    assert read.status_code == 200
    series = read.json()["values"][0]["value"][0]["timeseries"]
    assert series[0]["data"][0]["total"] == 9


async def test_a_push_outside_the_time_window_is_refused(door: Door) -> None:
    body = {
        "time": stamp(datetime.now(UTC) - timedelta(hours=1)),
        "data": {
            "baseData": {
                "metric": "m",
                "namespace": "n",
                "series": [{"dimValues": [], "min": 1, "max": 1, "sum": 1, "count": 1}],
            }
        },
    }
    response = await send(door, "POST", f"{RESOURCE}/metrics", PUSH, body=body)
    assert (response.status_code, response.json()["error"]["code"]) == (
        400,
        "InvalidRequestContent",
    )


async def test_a_push_with_a_count_below_one_is_refused(door: Door) -> None:
    body = {
        "time": stamp(datetime.now(UTC)),
        "data": {
            "baseData": {
                "metric": "m",
                "namespace": "n",
                "series": [{"dimValues": [], "min": 1, "max": 1, "sum": 1, "count": 0}],
            }
        },
    }
    response = await send(door, "POST", f"{RESOURCE}/metrics", PUSH, body=body)
    assert response.status_code == 400


async def test_a_push_key_whose_prefix_does_not_cover_the_resource_is_refused(door: Door) -> None:
    body = {
        "time": stamp(datetime.now(UTC)),
        "data": {
            "baseData": {
                "metric": "m",
                "namespace": "n",
                "series": [{"dimValues": [], "min": 1, "max": 1, "sum": 1, "count": 1}],
            }
        },
    }
    response = await send(door, "POST", f"{RESOURCE}/metrics", PUSH, body=body, key=door.scoped)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "AuthorizationFailed")


async def test_a_batch_read_of_a_resource_in_another_subscription_is_refused(door: Door) -> None:
    response = await send(
        door,
        "POST",
        f"/subscriptions/{SUB}/metrics:getBatch",
        METRICS,
        body={
            "resourceids": [
                "/subscriptions/other/resourceGroups/g/providers/Microsoft.Compute/virtualMachines/v"
            ]
        },
        params={"metricnamespace": "n", "metricnames": "m"},
    )
    assert response.status_code == 400


async def test_a_batch_read_with_too_many_intervals_is_refused(door: Door) -> None:
    now = datetime.now(UTC)
    response = await send(
        door,
        "POST",
        f"/subscriptions/{SUB}/metrics:getBatch",
        METRICS,
        body={"resourceids": [RESOURCE]},
        params={
            "starttime": stamp(now - timedelta(days=30)),
            "endtime": stamp(now),
            "interval": "PT1S",
            "metricnamespace": "n",
            "metricnames": "m",
        },
    )
    assert response.status_code == 400


async def test_a_batch_read_without_a_namespace_is_refused(door: Door) -> None:
    response = await send(
        door,
        "POST",
        f"/subscriptions/{SUB}/metrics:getBatch",
        METRICS,
        body={"resourceids": [RESOURCE]},
        params={"metricnames": "m"},
    )
    assert response.status_code == 400


# Metric alerts.


async def test_a_metric_alert_is_made_read_listed_changed_and_deleted_over_http(door: Door) -> None:
    put = await send(door, "PUT", f"{ALERTS}/a1", ARM, body=alert_body())
    assert (put.status_code, put.json()["name"]) == (200, "a1")
    assert (await send(door, "GET", f"{ALERTS}/a1", ARM)).json()["properties"]["severity"] == 2
    listed = await send(door, "GET", ALL_ALERTS, ARM)
    assert len(listed.json()["value"]) == 1
    in_group = await send(door, "GET", ALERTS, ARM)
    assert len(in_group.json()["value"]) == 1
    patched = await send(door, "PATCH", f"{ALERTS}/a1", ARM, body={"properties": {"severity": 3}})
    assert patched.status_code == 200
    assert (await send(door, "GET", f"{ALERTS}/a1", ARM)).json()["properties"]["severity"] == 3
    statuses = await send(door, "GET", f"{ALERTS}/a1/status", ARM)
    assert statuses.json()["value"][0]["properties"]["monitorCondition"] == "Resolved"
    one = await send(door, "GET", f"{ALERTS}/a1/status/vm1", ARM)
    assert one.json()["name"] == "vm1"
    missing_status = await send(door, "GET", f"{ALERTS}/a1/status/nope", ARM)
    assert missing_status.status_code == 404
    assert (await send(door, "DELETE", f"{ALERTS}/a1", ARM)).status_code == 200
    gone = await send(door, "GET", f"{ALERTS}/a1", ARM)
    assert (gone.status_code, gone.json()["error"]["code"]) == (404, "ResourceNotFound")


async def test_a_metric_alert_that_the_server_cannot_run_is_refused(door: Door) -> None:
    dynamic = alert_body()
    dynamic["properties"]["criteria"]["allOf"][0]["criterionType"] = "DynamicThresholdCriterion"
    refused = [
        dynamic,
        alert_body(severity=9),
        alert_body(evaluationFrequency="PT30S"),
        alert_body(scopes=["/not-a-resource"]),
        alert_body(criteria={"odata.type": "Microsoft.Azure.Monitor.PromQLCriteria", "allOf": []}),
    ]
    for body in refused:
        response = await send(door, "PUT", f"{ALERTS}/bad", ARM, body=body)
        assert (response.status_code, response.json()["error"]["code"]) == (
            400,
            "InvalidRequestContent",
        )


async def test_a_metric_alert_with_a_missing_action_group_is_refused(door: Door) -> None:
    body = alert_body(actions=[{"actionGroupId": f"{GROUPS}/nope"}])
    response = await send(door, "PUT", f"{ALERTS}/a1", ARM, body=body)
    assert response.status_code == 400


async def test_a_metric_alert_method_that_is_not_allowed_is_refused(door: Door) -> None:
    response = await send(door, "POST", f"{ALERTS}/a1", ARM, body={})
    assert (response.status_code, response.json()["error"]["code"]) == (405, "MethodNotAllowed")


async def test_a_metric_alert_that_is_not_there_is_not_found(door: Door) -> None:
    response = await send(door, "GET", f"{ALERTS}/none", ARM)
    assert (response.status_code, response.json()["error"]["code"]) == (404, "ResourceNotFound")


async def test_a_metric_alert_key_whose_prefix_does_not_cover_it_is_refused(door: Door) -> None:
    response = await send(door, "PUT", f"{ALERTS}/a1", ARM, body=alert_body(), key=door.scoped)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "AuthorizationFailed")


# Action groups.


async def test_an_action_group_is_made_read_changed_listed_patched_and_deleted_over_http(
    door: Door,
) -> None:
    body = group_body(
        webhookReceivers=[{"name": "hook", "serviceUri": "https://hooks.example.com/alert"}]
    )
    made = await send(door, "PUT", f"{GROUPS}/g1", ARM, body=body)
    assert made.status_code == 201
    assert (await send(door, "GET", f"{GROUPS}/g1", ARM)).json()["properties"][
        "groupShortName"
    ] == "ops"
    again = await send(door, "PUT", f"{GROUPS}/g1", ARM, body=body)
    assert again.status_code == 200
    assert len((await send(door, "GET", ALL_GROUPS, ARM)).json()["value"]) == 1
    assert len((await send(door, "GET", GROUPS, ARM)).json()["value"]) == 1
    patched = await send(door, "PATCH", f"{GROUPS}/g1", ARM, body={"enabled": False})
    assert patched.json()["properties"]["enabled"] is False
    assert (await send(door, "DELETE", f"{GROUPS}/g1", ARM)).status_code == 200
    gone = await send(door, "GET", f"{GROUPS}/g1", ARM)
    assert (gone.status_code, gone.json()["error"]["code"]) == (404, "ResourceNotFound")


async def test_an_action_group_with_a_bad_receiver_or_flag_is_refused(door: Door) -> None:
    bad_email = group_body(emailReceivers=[{"name": "mail"}])
    bad_runbook = group_body(
        automationRunbookReceivers=[
            {
                "automationAccountId": "a",
                "runbookName": "r",
                "webhookResourceId": "w",
                "isGlobalRunbook": "yes",
            }
        ]
    )
    for body in (bad_email, bad_runbook):
        response = await send(door, "PUT", f"{GROUPS}/g1", ARM, body=body)
        assert response.status_code == 400
    assert (await send(door, "PUT", f"{GROUPS}/g1", ARM, body=group_body())).status_code == 201
    response = await send(door, "PATCH", f"{GROUPS}/g1", ARM, body={"enabled": "no"})
    assert response.status_code == 400


async def test_an_action_group_that_is_not_there_is_not_found_on_every_call(door: Door) -> None:
    calls = [
        ("GET", f"{GROUPS}/none", None),
        ("PATCH", f"{GROUPS}/none", {"enabled": True}),
        ("DELETE", f"{GROUPS}/none", None),
        ("POST", f"{GROUPS}/none/createNotifications", {"alertType": "Test"}),
        ("POST", f"{GROUPS}/none/subscribe", {"receiverName": "x"}),
    ]
    for method, path, body in calls:
        response = await send(door, method, path, ARM, body=body)
        assert (response.status_code, response.json()["error"]["code"]) == (404, "ResourceNotFound")


async def test_a_test_notification_is_queued_and_its_status_is_read_over_http(door: Door) -> None:
    await send(
        door,
        "PUT",
        f"{GROUPS}/g1",
        ARM,
        body=group_body(
            webhookReceivers=[{"name": "hook", "serviceUri": "https://hooks.example.com/alert"}]
        ),
    )
    sent = await send(
        door, "POST", f"{GROUPS}/g1/createNotifications", ARM, body={"alertType": "Test"}
    )
    assert sent.status_code == 202
    notice = sent.headers["location"].rsplit("/", 1)[-1]
    status = await send(door, "GET", f"{GROUPS}/g1/notificationStatus/{notice}", ARM)
    assert status.status_code == 200
    assert status.json()["state"] == "Queued"
    assert status.json()["actionDetails"] == [
        {"receiver": "https://hooks.example.com/alert", "status": "Queued"}
    ]
    unknown = await send(door, "GET", f"{GROUPS}/g1/notificationStatus/none", ARM)
    assert unknown.status_code == 404


async def test_a_test_notification_records_a_receiver_it_cannot_send_to(door: Door) -> None:
    sms = {"name": "pager", "countryCode": "1", "phoneNumber": "5550100"}
    await send(door, "PUT", f"{GROUPS}/g1", ARM, body=group_body(smsReceivers=[sms]))
    sent = await send(
        door, "POST", f"{GROUPS}/g1/createNotifications", ARM, body={"alertType": "Test"}
    )
    assert sent.status_code == 202
    notice = sent.headers["location"].rsplit("/", 1)[-1]
    status = await send(door, "GET", f"{GROUPS}/g1/notificationStatus/{notice}", ARM)
    assert status.json()["actionDetails"][0]["status"].startswith("Not sent")


async def test_a_receiver_is_turned_on_by_its_name_over_http(door: Door) -> None:
    await send(
        door,
        "PUT",
        f"{GROUPS}/g1",
        ARM,
        body=group_body(
            webhookReceivers=[{"name": "hook", "serviceUri": "https://hooks.example.com/alert"}]
        ),
    )
    on = await send(door, "POST", f"{GROUPS}/g1/subscribe", ARM, body={"receiverName": "hook"})
    assert on.status_code == 200
    unknown = await send(
        door, "POST", f"{GROUPS}/g1/subscribe", ARM, body={"receiverName": "nobody"}
    )
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (400, "InvalidRequestContent")


async def test_an_action_group_key_whose_prefix_does_not_cover_it_is_refused(door: Door) -> None:
    response = await send(door, "PUT", f"{GROUPS}/g1", ARM, body=group_body(), key=door.scoped)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "AuthorizationFailed")


# Log queries: the body, the preferences, each batch item, and the workspaces a key may name.


async def test_a_query_body_is_checked_and_an_empty_post_is_answered_with_no_body(
    door: Door,
) -> None:
    for body in ({}, {"query": "Jobs_CL", "timespan": 5}, {"query": "Jobs_CL", "workspaces": "x"}):
        response = await send(door, "POST", f"/v1/workspaces/{RULE}/query", LOGS, body=body)
        assert response.status_code == 400
    empty = await send(door, "POST", f"/v1/workspaces/{RULE}/query", LOGS)
    assert (empty.status_code, empty.content) == (200, b"")


async def test_a_query_key_must_cover_each_extra_workspace(door: Door) -> None:
    response = await send(
        door,
        "POST",
        "/v1/workspaces/ok-ws/query",
        LOGS,
        body={"query": "T", "workspaces": ["other"]},
        key=door.scoped,
    )
    assert (response.status_code, response.json()["error"]["code"]) == (403, "AuthorizationFailed")


async def test_the_preferences_add_statistics_and_a_render(door: Door) -> None:
    assert (await ingest(door, rows(datetime.now(UTC)))).status_code == 204
    response = await send(
        door,
        "POST",
        f"/v1/workspaces/{RULE}/query",
        LOGS,
        body={"query": "Jobs_CL | count"},
        headers={"prefer": "wait=5, include-statistics=true, include-render=true"},
    )
    assert response.status_code == 200
    assert "statistics" in response.json()
    assert response.json()["render"] == {"visualization": None}


async def test_a_regular_expression_in_a_query_keeps_the_rows_it_matches(door: Door) -> None:
    assert (await ingest(door, rows(datetime.now(UTC)))).status_code == 204
    response = await query(door, 'Jobs_CL | where Job matches regex "a" | count')
    assert response.status_code == 200
    assert response.json()["tables"][0]["rows"] == [[1]]


async def test_each_batch_item_is_checked_on_its_own(door: Door) -> None:
    assert (await ingest(door, rows(datetime.now(UTC)))).status_code == 204
    items: list[Any] = [
        {"id": "1", "method": "PUT", "path": "/query", "workspace": RULE, "body": {"query": "x"}},
        {"id": "2", "method": "POST", "path": "/query", "workspace": RULE, "body": "text"},
        {"id": "3", "method": "POST", "path": "/query", "body": {"query": "Jobs_CL"}},
        {"id": "4", "method": "POST", "path": "/elsewhere", "workspace": RULE, "body": {}},
        "not an object",
        {"id": "6", "method": "GET", "path": "/metadata", "workspace": RULE},
    ]
    response = await send(door, "POST", "/v1/$batch", LOGS, body={"requests": items})
    assert response.status_code == 200
    statuses = {item["id"]: item["status"] for item in response.json()["responses"]}
    assert statuses == {"1": 400, "2": 400, "3": 400, "4": 400, "": 400, "6": 200}


async def test_a_batch_item_on_a_resource_answers_as_the_direct_call_does(door: Door) -> None:
    body = {"query": "Jobs_CL | count"}
    direct = await send(door, "POST", f"/v1{RESOURCE}/query", LOGS, body=body)
    item = {"id": "r", "method": "POST", "path": f"{RESOURCE}/query", "body": body}
    batch = await send(door, "POST", "/v1/$batch", LOGS, body={"requests": [item]})
    assert batch.json()["responses"][0]["status"] == direct.status_code


# Metric pushes and reads: the base data, the filters, the order and the top.


async def test_a_push_needs_its_base_data_and_a_read_its_resources_and_top(door: Door) -> None:
    now = datetime.now(UTC)
    refused_push = await send(door, "POST", f"{RESOURCE}/metrics", PUSH, body={"data": {}})
    assert refused_push.status_code == 400
    body = {
        "time": stamp(now - timedelta(minutes=1)),
        "data": {
            "baseData": {
                "metric": "Percentage CPU",
                "namespace": "Azure.VM",
                "dimNames": ["host"],
                "series": [
                    {"dimValues": ["a"], "min": 1, "max": 5, "sum": 9, "count": 3},
                    {"dimValues": ["b"], "min": 1, "max": 9, "sum": 20, "count": 2},
                ],
            }
        },
    }
    assert (await send(door, "POST", f"{RESOURCE}/metrics", PUSH, body=body)).status_code == 200
    read = f"/subscriptions/{SUB}/metrics:getBatch"
    params = {
        "starttime": stamp(now - timedelta(minutes=10)),
        "endtime": stamp(now),
        "metricnamespace": "Azure.VM",
        "metricnames": "Percentage CPU",
        "aggregation": "Total",
    }
    nothing = await send(
        door,
        "POST",
        read,
        METRICS,
        body={"resourceids": [RESOURCE]},
        params=params | {"filter": "zone eq 'a'"},
    )
    assert nothing.json()["values"][0]["value"][0]["timeseries"] == []
    one = await send(
        door,
        "POST",
        read,
        METRICS,
        body={"resourceids": [RESOURCE]},
        params=params | {"filter": "host eq '*'", "orderby": "Total desc", "top": "1"},
    )
    assert len(one.json()["values"][0]["value"][0]["timeseries"]) == 1
    for bad in ({"top": "0"}, {"top": "x"}):
        refused_top = await send(
            door, "POST", read, METRICS, body={"resourceids": [RESOURCE]}, params=params | bad
        )
        assert refused_top.status_code == 400
    no_resources = await send(door, "POST", read, METRICS, body={"resourceids": []}, params=params)
    assert no_resources.status_code == 400


# Metric alerts, action groups, ingestion and tokens: each refusal of their shape.


async def test_an_alert_is_refused_for_too_many_dimensions_a_bad_namespace_or_too_many_actions(
    door: Door,
) -> None:
    too_many_dimensions = alert_body()
    too_many_dimensions["properties"]["criteria"]["allOf"][0]["dimensions"] = [
        {"name": f"d{index}", "operator": "Include", "values": ["x"]} for index in range(11)
    ]
    bad_namespace = alert_body()
    bad_namespace["properties"]["criteria"]["allOf"][0]["metricNamespace"] = 5
    too_many_actions = alert_body(
        actions=[{"actionGroupId": f"{GROUPS}/g{index}"} for index in range(21)]
    )
    for name, body in (
        ("dims", too_many_dimensions),
        ("space", bad_namespace),
        ("acts", too_many_actions),
    ):
        response = await send(door, "PUT", f"{ALERTS}/{name}", ARM, body=body)
        assert response.status_code == 400, name


async def test_an_alert_body_that_is_not_an_object_is_refused(door: Door) -> None:
    response = await send(
        door,
        "PUT",
        f"{ALERTS}/listed",
        ARM,
        content=b"[1]",
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 400


async def test_a_missing_alert_cannot_be_changed_deleted_or_read_its_status(door: Door) -> None:
    for method, suffix in (("PATCH", ""), ("DELETE", ""), ("GET", "/status")):
        response = await send(
            door,
            method,
            f"{ALERTS}/ghost{suffix}",
            ARM,
            body={"properties": {}} if method == "PATCH" else None,
        )
        assert response.status_code == 404, (method, suffix)


async def test_a_group_receiver_must_be_an_object_over_http(door: Door) -> None:
    body = group_body(webhookReceivers=["x"])
    response = await send(door, "PUT", f"{GROUPS}/ops", ARM, body=body)
    assert response.status_code == 400


async def test_an_ingest_stream_needs_a_name_after_the_custom_prefix(door: Door) -> None:
    response = await send(
        door,
        "POST",
        f"/dataCollectionRules/{RULE}/streams/Custom-",
        INGEST,
        content=b"[]",
        headers={"content-type": "application/json"},
        params=INGEST_VERSION,
    )
    assert response.status_code == 400


async def test_a_token_whose_key_is_gone_is_refused(door: Door) -> None:
    response = await send(
        door,
        "POST",
        f"/dataCollectionRules/{RULE}/streams/Custom-Jobs_CL",
        INGEST,
        content=b"[]",
        headers={"content-type": "application/json"},
        params=INGEST_VERSION,
        key="no-such-key",
    )
    assert response.status_code == 403


async def test_a_query_of_a_workspace_with_no_rows_is_answered_with_no_content(door: Door) -> None:
    direct = await query(door, "Jobs_CL | count")
    assert (direct.status_code, direct.content) == (204, b"")
    item = {
        "id": "e",
        "method": "POST",
        "path": "/query",
        "workspace": RULE,
        "body": {"query": "x"},
    }
    batch = await send(door, "POST", "/v1/$batch", LOGS, body={"requests": [item]})
    assert batch.json()["responses"][0]["status"] == 204


async def test_the_extra_workspaces_of_a_resource_and_a_batch_item_are_read(door: Door) -> None:
    # No rows are in the other workspace or the resource, so each answer is the empty one.
    body = {"query": "Jobs_CL | count", "workspaces": ["other"]}
    direct = await send(door, "POST", f"/v1{RESOURCE}/query", LOGS, body=body)
    assert direct.status_code == 204
    item = {"id": "w", "method": "POST", "path": "/query", "workspace": RULE, "body": body}
    batch = await send(door, "POST", "/v1/$batch", LOGS, body={"requests": [item]})
    assert batch.json()["responses"][0]["status"] == 204


async def test_an_empty_batch_of_rows_is_accepted_and_stores_nothing(door: Door) -> None:
    assert (await ingest(door, [])).status_code == 204
    found = await query(door, "Jobs_CL | count")
    assert found.status_code == 200
    assert found.json()["tables"][0]["rows"] == [[0]]


async def test_a_resource_query_with_no_body_is_answered_with_no_content(door: Door) -> None:
    response = await send(door, "POST", f"/v1{RESOURCE}/query", LOGS)
    assert (response.status_code, response.content) == (200, b"")


async def test_a_batch_item_on_a_resource_reads_its_extra_workspaces(door: Door) -> None:
    body = {"query": "Jobs_CL | count", "workspaces": ["other"]}
    item = {"id": "x", "method": "POST", "path": f"{RESOURCE}/query", "body": body}
    batch = await send(door, "POST", "/v1/$batch", LOGS, body={"requests": [item]})
    assert batch.json()["responses"][0]["status"] == 204
