"""Azure's monitor on the database: ingested rows and their log queries, a batch of queries, the
metadata, a custom metric push and its batch read, a metric alert and its evaluation, action groups,
test notifications and their status. The handlers are called directly, with a key that may use every
name. No cloud is called, and the background loop is not started."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import config
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request
from app.cloud.monitor import (
    azure_alarms,
    azure_alerts,
    azure_groups,
    azure_ingest,
    azure_metrics,
    azure_query,
)
from app.cloud.monitor.alarms import State
from app.cloud.monitor.azure_common import arm_key
from app.cloud.monitor.common import Problem, Reply
from app.cloud.server import create_app
from tests.reset import empty_tables

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
JSON = {"content-type": "application/json"}
SUB = "s1"
GROUP = "g1"
VM = f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Compute/virtualMachines/vm1"
VERSION = {"api-version": ["2023-01-01"]}


class EveryName(Caller):
    """A key that may use every name, as a key made with an empty name prefix may."""

    def __init__(self) -> None:
        super().__init__("every", None, None, "azure", monitor_prefix="")


@pytest.fixture
async def sessions(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Sessions]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
    yield app.state.sessions


def call_of(
    session: AsyncSession,
    settings: config.Settings,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
    method: str = "POST",
) -> Call:
    request = Request(
        method=method,
        raw_path="/test",
        query="",
        headers=headers or {},
        body=body,
        request_id="test",
    )
    return Call(request, session, settings, NOW)


def dumps(value: Any) -> bytes:
    return json.dumps(value).encode("utf-8")


async def ingest(
    session: AsyncSession,
    settings: config.Settings,
    rows: list[dict[str, Any]],
    stream: str = "Custom-Jobs_CL",
) -> Reply:
    return await azure_ingest.upload(
        call_of(session, settings, dumps(rows), JSON),
        EveryName(),
        {"rule": "dcr-1", "stream": stream},
        VERSION,
    )


async def test_rows_are_ingested_and_read_back_by_a_query(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        reply = await ingest(
            session,
            cloud_settings,
            [
                {"TimeGenerated": "2027-01-01T11:30:00Z", "Level": "error", "Count": 2},
                {"Level": "info", "Count": 5},
            ],
        )
        assert reply.status == 204
    async with sessions.begin() as session:
        query = {
            "query": "Jobs_CL | where Level == 'error' | project TimeGenerated, Level | take 10",
            "timespan": "PT1H",
        }
        answer = await azure_query.workspace_query(
            call_of(session, cloud_settings, dumps(query), JSON),
            EveryName(),
            {"workspace": "dcr-1"},
            {},
        )
    assert isinstance(answer, dict)
    table = answer["tables"][0]
    assert table["name"] == "PrimaryResult"
    assert [column["name"] for column in table["columns"]] == ["TimeGenerated", "Level"]
    assert table["rows"] == [["2027-01-01T11:30:00Z", "error"]]


async def test_a_count_and_a_missing_table_are_answered(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        await ingest(session, cloud_settings, [{"Level": "error"}, {"Level": "info"}])
    async with sessions.begin() as session:
        answer = await azure_query.workspace_query(
            call_of(session, cloud_settings, dumps({"query": "Jobs_CL | count"}), JSON),
            EveryName(),
            {"workspace": "dcr-1"},
            {},
        )
        assert isinstance(answer, dict)
        assert answer["tables"][0]["rows"] == [[2]]
    async with sessions.begin() as session:
        with pytest.raises(Refused) as missing:
            await azure_query.workspace_query(
                call_of(session, cloud_settings, dumps({"query": "Nothing_CL"}), JSON),
                EveryName(),
                {"workspace": "dcr-1"},
                {},
            )
        assert missing.value.code == "BadArgumentError"


async def test_a_query_without_a_body_is_answered_with_no_body(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        reply = await azure_query.workspace_query(
            call_of(session, cloud_settings), EveryName(), {"workspace": "w"}, {}
        )
    assert isinstance(reply, Reply) and reply.status == 200 and reply.body is None


async def test_a_batch_keeps_the_good_answers_and_names_the_bad(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        await ingest(session, cloud_settings, [{"Level": "error"}])
    async with sessions.begin() as session:
        batch = {
            "requests": [
                {
                    "id": "1",
                    "method": "POST",
                    "path": "/query",
                    "workspace": "dcr-1",
                    "body": {"query": "Jobs_CL | count"},
                },
                {
                    "id": "2",
                    "method": "POST",
                    "path": "/nothing",
                    "workspace": "dcr-1",
                    "body": {"query": "Jobs_CL"},
                },
                {
                    "id": "3",
                    "method": "POST",
                    "path": "/query",
                    "workspace": "dcr-1",
                    "body": {"query": "Jobs_CL | extend X = 1"},
                },
            ]
        }
        answer = await azure_query.batch(
            call_of(session, cloud_settings, dumps(batch), JSON), EveryName(), {}, {}
        )
    statuses = [item["status"] for item in answer["responses"]]
    assert statuses == [200, 400, 400]
    assert answer["responses"][0]["body"]["tables"][0]["rows"] == [[1]]


async def test_the_metadata_lists_the_tables_and_their_columns(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        await ingest(session, cloud_settings, [{"Level": "error", "Count": 2}])
    async with sessions.begin() as session:
        answer = await azure_query.metadata(
            call_of(session, cloud_settings, method="GET"), EveryName(), {"workspace": "dcr-1"}, {}
        )
    assert isinstance(answer, dict)
    table = answer["tables"][0]
    assert table["name"] == "Jobs_CL"
    assert {column["name"] for column in table["columns"]} == {"TimeGenerated", "Level", "Count"}


async def test_a_push_is_read_back_as_a_batch(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    push = {
        "time": "2027-01-01T11:59:00Z",
        "data": {
            "baseData": {
                "metric": "Percentage CPU",
                "namespace": "Microsoft.Compute/virtualMachines",
                "dimNames": ["Host"],
                "series": [{"dimValues": ["web"], "min": 10, "max": 90, "sum": 150, "count": 2}],
            }
        },
    }
    async with sessions.begin() as session:
        reply = await azure_metrics.push(
            call_of(session, cloud_settings, dumps(push), JSON),
            EveryName(),
            {"resource": VM[1:]},
            {},
        )
        assert reply.status == 200
    async with sessions.begin() as session:
        read = {"resourceids": [VM]}
        answer = await azure_metrics.batch_read(
            call_of(session, cloud_settings, dumps(read), JSON),
            EveryName(),
            {"sub": SUB},
            {
                "metricnamespace": ["Microsoft.Compute/virtualMachines"],
                "metricnames": ["Percentage CPU"],
                "starttime": ["2027-01-01T11:00:00Z"],
                "endtime": ["2027-01-01T12:00:00Z"],
                "interval": ["PT1H"],
                "aggregation": ["Average,Maximum"],
            },
        )
    metric = answer["values"][0]["value"][0]
    assert metric["unit"] == "Unspecified"
    data = metric["timeseries"][0]["data"]
    assert len(data) == 1 and data[0]["average"] == 75.0 and data[0]["maximum"] == 90.0


async def test_a_metric_alert_follows_the_pushed_values(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    rule = {
        "properties": {
            "severity": 2,
            "enabled": True,
            "scopes": [VM],
            "evaluationFrequency": "PT1M",
            "windowSize": "PT5M",
            "criteria": {
                "odata.type": "Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria",
                "allOf": [
                    {
                        "criterionType": "StaticThresholdCriterion",
                        "name": "cpu",
                        "metricName": "Percentage CPU",
                        "metricNamespace": "Microsoft.Compute/virtualMachines",
                        "operator": "GreaterThan",
                        "threshold": 80,
                        "timeAggregation": "Average",
                        "dimensions": [{"name": "Host", "operator": "Include", "values": ["*"]}],
                    }
                ],
            },
        }
    }
    names = {"sub": SUB, "rg": GROUP, "name": "cpu-high"}
    async with sessions.begin() as session:
        made = await azure_alerts.put(
            call_of(session, cloud_settings, dumps(rule), JSON), EveryName(), names, {}
        )
        assert made.status == 200
        assert made.body["properties"]["severity"] == 2
    await _push(sessions, cloud_settings, "2027-01-01T11:59:00Z", [10, 90, 150, 2])
    async with sessions.begin() as session:
        scope, key = arm_key(made.body["id"], "metricalerts")
        alarm = await azure_alarms.find_alarm(session, scope, key)
        assert alarm is not None
        judged = await azure_alarms.evaluate(session, alarm, NOW)
    assert judged.state is State.OK
    await _push(sessions, cloud_settings, "2027-01-01T11:58:00Z", [1, 200, 400, 2])
    async with sessions.begin() as session:
        scope, key = arm_key(made.body["id"], "metricalerts")
        alarm = await azure_alarms.find_alarm(session, scope, key)
        assert alarm is not None
        judged = await azure_alarms.evaluate(session, alarm, NOW)
    assert judged.state is State.ALARM
    async with sessions.begin() as session:
        status = await azure_alerts.status_list(
            call_of(session, cloud_settings, method="GET"), EveryName(), names, {}
        )
    assert status["value"][0]["properties"]["monitorCondition"] == "Resolved"


async def _push(
    sessions: Sessions, settings: config.Settings, when: str, values: list[int]
) -> None:
    body = {
        "time": when,
        "data": {
            "baseData": {
                "metric": "Percentage CPU",
                "namespace": "Microsoft.Compute/virtualMachines",
                "dimNames": ["Host"],
                "series": [
                    {
                        "dimValues": ["web"],
                        "min": values[0],
                        "max": values[1],
                        "sum": values[2],
                        "count": values[3],
                    }
                ],
            }
        },
    }
    async with sessions.begin() as session:
        await azure_metrics.push(
            call_of(session, settings, dumps(body), JSON), EveryName(), {"resource": VM[1:]}, {}
        )


GROUP_BODY: dict[str, Any] = {
    "location": "Global",
    "properties": {
        "groupShortName": "ops",
        "enabled": True,
        "webhookReceivers": [{"name": "hook", "serviceUri": "https://hooks.example.com/alert"}],
        "smsReceivers": [{"name": "text", "countryCode": "1", "phoneNumber": "5550100"}],
    },
}


async def test_an_action_group_is_made_read_changed_listed_and_deleted(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    names = {"sub": SUB, "rg": GROUP, "name": "ops"}
    async with sessions.begin() as session:
        made = await azure_groups.put(
            call_of(session, cloud_settings, dumps(GROUP_BODY), JSON), EveryName(), names, {}
        )
        assert made.status == 201
    async with sessions.begin() as session:
        again = await azure_groups.put(
            call_of(session, cloud_settings, dumps(GROUP_BODY), JSON), EveryName(), names, {}
        )
        assert again.status == 200
    async with sessions.begin() as session:
        got = await azure_groups.get(
            call_of(session, cloud_settings, method="GET"), EveryName(), names, {}
        )
        assert got["properties"]["groupShortName"] == "ops"
        off = await azure_groups.patch(
            call_of(session, cloud_settings, dumps({"enabled": False}), JSON),
            EveryName(),
            names,
            {},
        )
        assert off["properties"]["enabled"] is False
        listed = await azure_groups.list_in_group(
            call_of(session, cloud_settings, method="GET"), EveryName(), names, {}
        )
        assert len(listed["value"]) == 1
    async with sessions.begin() as session:
        with pytest.raises(Problem):
            await azure_groups.subscribe(
                call_of(session, cloud_settings, dumps({"receiverName": "nobody"}), JSON),
                EveryName(),
                names,
                {},
            )
        done = await azure_groups.subscribe(
            call_of(session, cloud_settings, dumps({"receiverName": "hook"}), JSON),
            EveryName(),
            names,
            {},
        )
        assert done.status == 200
    async with sessions.begin() as session:
        await azure_groups.delete(
            call_of(session, cloud_settings, method="DELETE"), EveryName(), names, {}
        )
    async with sessions.begin() as session:
        with pytest.raises(Problem) as gone:
            await azure_groups.get(
                call_of(session, cloud_settings, method="GET"), EveryName(), names, {}
            )
        assert gone.value.kind == "missing"


async def test_a_test_notification_is_queued_and_its_status_is_read(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    names = {"sub": SUB, "rg": GROUP, "name": "ops"}
    async with sessions.begin() as session:
        await azure_groups.put(
            call_of(session, cloud_settings, dumps(GROUP_BODY), JSON), EveryName(), names, {}
        )
    async with sessions.begin() as session:
        sent = await azure_groups.create_notifications(
            call_of(session, cloud_settings, dumps({"alertType": "budget"}), JSON),
            EveryName(),
            names,
            {},
        )
    assert sent.status == 202
    notice = str(sent.headers["Location"]).rsplit("/", 1)[-1]
    async with sessions.begin() as session:
        status = await azure_groups.notification_status(
            call_of(session, cloud_settings, method="GET"),
            EveryName(),
            {**names, "notificationId": notice},
            {},
        )
    assert status["state"] == "Queued"
    details = {item["receiver"]: item["status"] for item in status["actionDetails"]}
    assert details["https://hooks.example.com/alert"] == "Queued"
    assert details["text"].startswith("Not sent")


async def test_a_metric_alert_with_a_receiver_this_server_cannot_send_to_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    names = {"sub": SUB, "rg": GROUP, "name": "ops"}
    async with sessions.begin() as session:
        await azure_groups.put(
            call_of(session, cloud_settings, dumps(GROUP_BODY), JSON), EveryName(), names, {}
        )
    group_id = (
        f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Insights/actionGroups/ops"
    )
    rule = {
        "properties": {
            "severity": 1,
            "enabled": True,
            "scopes": [VM],
            "evaluationFrequency": "PT1M",
            "windowSize": "PT5M",
            "actions": [{"actionGroupId": group_id}],
            "criteria": {
                "odata.type": "Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria",
                "allOf": [
                    {
                        "criterionType": "StaticThresholdCriterion",
                        "name": "cpu",
                        "metricName": "Percentage CPU",
                        "metricNamespace": "Microsoft.Compute/virtualMachines",
                        "operator": "GreaterThan",
                        "threshold": 80,
                        "timeAggregation": "Average",
                    }
                ],
            },
        }
    }
    async with sessions.begin() as session:
        with pytest.raises(Problem) as refused:
            await azure_alerts.put(
                call_of(session, cloud_settings, dumps(rule), JSON),
                EveryName(),
                {**names, "name": "cpu"},
                {},
            )
    assert refused.value.kind == "invalid"


async def test_a_metric_alert_is_changed_and_deleted(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    names = {"sub": SUB, "rg": GROUP, "name": "cpu-low"}
    rule = {
        "properties": {
            "severity": 3,
            "enabled": True,
            "scopes": [VM],
            "evaluationFrequency": "PT1M",
            "windowSize": "PT5M",
            "criteria": {
                "odata.type": "Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria",
                "allOf": [
                    {
                        "criterionType": "StaticThresholdCriterion",
                        "name": "cpu",
                        "metricName": "Percentage CPU",
                        "metricNamespace": "Microsoft.Compute/virtualMachines",
                        "operator": "LessThan",
                        "threshold": 5,
                        "timeAggregation": "Minimum",
                    }
                ],
            },
        }
    }
    async with sessions.begin() as session:
        await azure_alerts.put(
            call_of(session, cloud_settings, dumps(rule), JSON), EveryName(), names, {}
        )
    async with sessions.begin() as session:
        changed = await azure_alerts.patch(
            call_of(session, cloud_settings, dumps({"properties": {"enabled": False}}), JSON),
            EveryName(),
            names,
            {},
        )
        assert changed.status == 200 and changed.body["properties"]["enabled"] is False
    async with sessions.begin() as session:
        listed = await azure_alerts.list_in_subscription(
            call_of(session, cloud_settings, method="GET"), EveryName(), {"sub": SUB}, {}
        )
        assert len(listed["value"]) == 1
    async with sessions.begin() as session:
        await azure_alerts.delete(
            call_of(session, cloud_settings, method="DELETE"), EveryName(), names, {}
        )
    async with sessions.begin() as session:
        with pytest.raises(Problem) as gone:
            await azure_alerts.get(
                call_of(session, cloud_settings, method="GET"), EveryName(), names, {}
            )
        assert gone.value.kind == "missing"
