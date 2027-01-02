"""Azure's metric alerts and action groups on the database, called directly: an alert whose rule is
off keeps its state; a scope with no data is left out of the judgement, and an alert with no data in
any scope keeps its state; a criterion with no namespace matches the metric in any namespace; an
alert whose alarm row is gone is made again by a put, and deleted without one; a group receiver that
is not an object is refused; an email that cannot be sent is recorded in its test notification; a
receiver that is off is left out of the actions; and a missing alert is refused. No cloud is called,
and the background loop is not started."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import config
from app.cloud.auth import Caller
from app.cloud.call import Call, Request
from app.cloud.monitor import azure, azure_alarms, azure_alerts, azure_groups, azure_metrics
from app.cloud.monitor.alarms import Judgement, State
from app.cloud.monitor.azure_common import arm_key
from app.cloud.monitor.common import Problem
from app.cloud.server import create_app
from tests.reset import empty_tables

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
JSON = {"content-type": "application/json"}
SUB = "s1"
GROUP = "g1"
VM = f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Compute/virtualMachines/vm1"
IDLE = (
    f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.Compute/virtualMachines/vm2"
)
NAMES = {"sub": SUB, "rg": GROUP, "name": "cpu-high"}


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


def rule_of(scopes: list[str], *, enabled: bool = True, namespace: bool = True) -> dict[str, Any]:
    criterion: dict[str, Any] = {
        "criterionType": "StaticThresholdCriterion",
        "name": "cpu",
        "metricName": "Percentage CPU",
        "metricNamespace": "Microsoft.Compute/virtualMachines",
        "operator": "GreaterThan",
        "threshold": 80,
        "timeAggregation": "Average",
        "dimensions": [{"name": "Host", "operator": "Include", "values": ["*"]}],
    }
    if not namespace:
        del criterion["metricNamespace"]
    return {
        "properties": {
            "severity": 2,
            "enabled": enabled,
            "scopes": scopes,
            "evaluationFrequency": "PT1M",
            "windowSize": "PT5M",
            "criteria": {
                "odata.type": "Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria",
                "allOf": [criterion],
            },
        }
    }


async def put_alert(sessions: Sessions, settings: config.Settings, rule: dict[str, Any]) -> str:
    async with sessions.begin() as session:
        made = await azure_alerts.put(
            call_of(session, settings, dumps(rule), JSON), EveryName(), NAMES, {}
        )
    assert made.status == 200
    alert_id: str = made.body["id"]
    return alert_id


async def push_web(sessions: Sessions, settings: config.Settings, values: list[int]) -> None:
    body = {
        "time": "2027-01-01T11:59:00Z",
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


async def judge(sessions: Sessions, alert_id: str) -> Judgement:
    scope, key = arm_key(alert_id, "metricalerts")
    async with sessions.begin() as session:
        alarm = await azure_alarms.find_alarm(session, scope, key)
        assert alarm is not None
        return await azure.evaluate(session, alarm, NOW)


async def test_an_alert_whose_rule_is_off_keeps_its_state(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    alert_id = await put_alert(sessions, cloud_settings, rule_of([VM], enabled=False))
    await push_web(sessions, cloud_settings, [1, 200, 400, 2])
    assert (await judge(sessions, alert_id)).state is None


async def test_a_scope_with_no_data_is_left_out_and_none_with_data_keeps_the_state(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    alert_id = await put_alert(sessions, cloud_settings, rule_of([VM, IDLE]))
    await push_web(sessions, cloud_settings, [1, 200, 400, 2])
    judged = await judge(sessions, alert_id)
    assert judged.state is State.ALARM
    assert judged.reason == "1 of 1 resources breach every criterion."
    idle_id = await put_alert(sessions, cloud_settings, rule_of([IDLE]))
    assert (await judge(sessions, idle_id)).state is None


async def test_a_criterion_without_a_namespace_matches_the_metric_in_any_namespace(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    alert_id = await put_alert(sessions, cloud_settings, rule_of([VM], namespace=False))
    await push_web(sessions, cloud_settings, [1, 200, 400, 2])
    assert (await judge(sessions, alert_id)).state is State.ALARM


async def test_a_put_makes_the_alarm_again_when_its_row_is_gone(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    alert_id = await put_alert(sessions, cloud_settings, rule_of([VM]))
    scope, key = arm_key(alert_id, "metricalerts")
    async with sessions.begin() as session:
        alarm = await azure_alarms.find_alarm(session, scope, key)
        assert alarm is not None
        await session.delete(alarm)
    async with sessions.begin() as session:
        assert await azure_alarms.find_alarm(session, scope, key) is None
    await put_alert(sessions, cloud_settings, rule_of([VM]))
    async with sessions.begin() as session:
        assert await azure_alarms.find_alarm(session, scope, key) is not None


async def test_a_delete_of_an_alert_without_its_alarm_row_removes_the_rule(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    alert_id = await put_alert(sessions, cloud_settings, rule_of([VM]))
    scope, key = arm_key(alert_id, "metricalerts")
    async with sessions.begin() as session:
        alarm = await azure_alarms.find_alarm(session, scope, key)
        assert alarm is not None
        await session.delete(alarm)
    async with sessions.begin() as session:
        await azure_alerts.delete(
            call_of(session, cloud_settings, method="DELETE"), EveryName(), NAMES, {}
        )
    async with sessions.begin() as session:
        with pytest.raises(Problem) as gone:
            await azure_alerts.get(
                call_of(session, cloud_settings, method="GET"), EveryName(), NAMES, {}
            )
    assert gone.value.kind == "missing"


async def test_an_alert_that_is_not_there_cannot_be_changed_deleted_or_read_its_status(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        call = call_of(session, cloud_settings, dumps({"properties": {}}), JSON, "PATCH")
        with pytest.raises(Problem) as patched:
            await azure_alerts.patch(call, EveryName(), NAMES, {})
        assert patched.value.kind == "missing"
    async with sessions.begin() as session:
        with pytest.raises(Problem) as deleted:
            await azure_alerts.delete(
                call_of(session, cloud_settings, method="DELETE"), EveryName(), NAMES, {}
            )
        assert deleted.value.kind == "missing"
    async with sessions.begin() as session:
        with pytest.raises(Problem) as statuses:
            await azure_alerts.status_list(
                call_of(session, cloud_settings, method="GET"), EveryName(), NAMES, {}
            )
        assert statuses.value.kind == "missing"


def test_a_receiver_that_is_off_is_left_out_of_the_actions() -> None:
    groups = [
        {
            "enabled": False,
            "webhookReceivers": [
                {"name": "off-group", "serviceUri": "https://hooks.example.com/a"}
            ],
        },
        {
            "enabled": True,
            "webhookReceivers": [
                {"name": "hook", "serviceUri": "https://hooks.example.com/b"},
                {
                    "name": "muted",
                    "serviceUri": "https://hooks.example.com/c",
                    "status": "Disabled",
                },
            ],
            "emailReceivers": [
                {"name": "mail", "emailAddress": "ops@example.com", "status": "Disabled"},
            ],
        },
    ]
    actions = azure_alarms.actions_of(groups)
    assert [(action.kind, action.target) for action in actions] == [
        ("push", "https://hooks.example.com/b")
    ]


async def test_a_group_receiver_must_be_an_object(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    body = {
        "location": "Global",
        "properties": {"groupShortName": "ops", "enabled": True, "webhookReceivers": ["x"]},
    }
    async with sessions.begin() as session:
        with pytest.raises(Problem) as refused:
            await azure_groups.put(
                call_of(session, cloud_settings, dumps(body), JSON),
                EveryName(),
                {"sub": SUB, "rg": GROUP, "name": "ops"},
                {},
            )
    assert refused.value.kind == "invalid"


async def test_a_test_notification_records_an_email_that_cannot_be_sent(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    names = {"sub": SUB, "rg": GROUP, "name": "ops"}
    body = {
        "location": "Global",
        "properties": {
            "groupShortName": "ops",
            "enabled": True,
            "emailReceivers": [
                {"name": "mail", "emailAddress": "ops@example.com", "useCommonAlertSchema": False}
            ],
        },
    }
    async with sessions.begin() as session:
        await azure_groups.put(
            call_of(session, cloud_settings, dumps(body), JSON), EveryName(), names, {}
        )
    async with sessions.begin() as session:
        sent = await azure_groups.create_notifications(
            call_of(session, cloud_settings, dumps({"alertType": "budget"}), JSON),
            EveryName(),
            names,
            {},
        )
    notice = str(sent.headers["Location"]).rsplit("/", 1)[-1]
    async with sessions.begin() as session:
        status = await azure_groups.notification_status(
            call_of(session, cloud_settings, method="GET"),
            EveryName(),
            {**names, "notificationId": notice},
            {},
        )
    details = {item["receiver"]: item["status"] for item in status["actionDetails"]}
    assert details["ops@example.com"].startswith("Not sent: ")


def test_a_sms_receiver_that_is_off_is_left_out_of_the_actions() -> None:
    groups = [{"enabled": True, "smsReceivers": [{"name": "text", "status": "Disabled"}]}]
    assert azure_alarms.actions_of(groups) == []


async def test_an_automation_runbook_receiver_takes_a_global_flag(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    names = {"sub": SUB, "rg": GROUP, "name": "runbook"}
    body = {
        "location": "Global",
        "properties": {
            "groupShortName": "rb",
            "enabled": True,
            "automationRunbookReceivers": [
                {
                    "automationAccountId": "acct",
                    "runbookName": "restart",
                    "webhookResourceId": "/subscriptions/s1/webhooks/w1",
                    "isGlobalRunbook": True,
                }
            ],
        },
    }
    async with sessions.begin() as session:
        made = await azure_groups.put(
            call_of(session, cloud_settings, dumps(body), JSON), EveryName(), names, {}
        )
    assert made.status == 201


async def test_a_push_without_base_data_is_refused_by_the_push_itself(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        with pytest.raises(Problem) as refused:
            await azure_metrics.push(
                call_of(
                    session,
                    cloud_settings,
                    dumps({"time": "2027-01-01T11:59:00Z", "data": {}}),
                    JSON,
                ),
                EveryName(),
                {"resource": VM[1:]},
                {},
            )
    assert refused.value.kind == "invalid"
