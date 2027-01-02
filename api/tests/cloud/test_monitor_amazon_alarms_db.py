"""Amazon's CloudWatch alarms through the HTTP door, on the database: a metric alarm and a composite
alarm are put, put again, described with their filters and pages, described for a metric, and
deleted. The evaluation step moves an alarm by its data, a composite by the alarms it names, and an
alarm that ignores missing data keeps its state. The history is read by its time. No cloud is
called."""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update

from app.cloud.monitor import alarms, amazon, amazon_alarms
from app.cloud.monitor.alarms import State
from app.cloud.monitor.common import Problem
from app.config import Settings
from app.models import CloudAlarm, CloudAlarmHistory

from .amazon_monitor_support import add_monitor_keys, code_of, full_key, monitoring
from .conftest import Aws

SNS = "arn:aws:sns:us-east-1:000000000000:ops"


@pytest.fixture
async def mon(aws: Aws, cloud: FastAPI) -> Aws:
    await add_monitor_keys(cloud)
    return full_key(aws)


def alarm_body(name: str, **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "AlarmName": name,
        "MetricName": "Errors",
        "Namespace": "App",
        "Statistic": "Sum",
        "Period": 60,
        "EvaluationPeriods": 1,
        "Threshold": 1.0,
        "ComparisonOperator": "GreaterThanThreshold",
    }
    return body | changes


def answer(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def names(out: dict[str, Any], key: str = "MetricAlarms") -> list[str]:
    return [alarm["AlarmName"] for alarm in out[key]]


async def put_metric(client: Aws, name: str, **changes: Any) -> None:
    answer(await monitoring(client, "PutMetricAlarm", **alarm_body(name, **changes)))


async def put_composite(client: Aws, name: str, rule: str) -> None:
    answer(await monitoring(client, "PutCompositeAlarm", AlarmName=name, AlarmRule=rule))


async def set_state(client: Aws, name: str, state: str) -> None:
    answer(
        await monitoring(
            client,
            "SetAlarmState",
            AlarmName=name,
            StateValue=state,
            StateReason="test",
        )
    )


# Put, and put again.


async def test_a_treat_missing_data_value_that_is_not_known_is_refused(mon: Aws) -> None:
    response = await monitoring(mon, "PutMetricAlarm", **alarm_body("x", TreatMissingData="maybe"))
    assert response.status_code == 400
    assert code_of(response) == "InvalidParameterValueException"


async def test_a_metric_alarm_cannot_take_the_name_of_a_composite(mon: Aws) -> None:
    await put_metric(mon, "page-a")
    await put_composite(mon, "c1", 'ALARM("page-a")')
    response = await monitoring(mon, "PutMetricAlarm", **alarm_body("c1"))
    assert response.status_code == 409
    assert code_of(response) == "ResourceConflict"


async def test_putting_an_alarm_again_replaces_its_definition(mon: Aws) -> None:
    await put_metric(mon, "again", AlarmActions=[SNS])
    await put_metric(mon, "again", Threshold=9.0)
    shown = answer(await monitoring(mon, "DescribeAlarms", AlarmNames=["again"]))
    assert shown["MetricAlarms"][0]["Threshold"] == 9.0
    assert shown["MetricAlarms"][0]["AlarmActions"] == []


# Describe.


async def test_describe_alarms_filters_by_name_type_state_action_and_parent(mon: Aws) -> None:
    await put_metric(mon, "app-a", AlarmActions=[SNS])
    await put_metric(mon, "app-b")
    await put_composite(mon, "app-c", 'ALARM("app-a")')
    await put_metric(mon, "ops-x")
    metric = answer(await monitoring(mon, "DescribeAlarms", AlarmNamePrefix="app-"))
    assert names(metric) == ["app-a", "app-b"]
    assert names(metric, "CompositeAlarms") == []
    composite = answer(
        await monitoring(
            mon, "DescribeAlarms", AlarmNamePrefix="app-", AlarmTypes=["CompositeAlarm"]
        )
    )
    assert names(composite, "CompositeAlarms") == ["app-c"]
    assert names(composite) == []
    topic = answer(
        await monitoring(mon, "DescribeAlarms", AlarmNamePrefix="app-", ActionPrefix="arn:aws:sns")
    )
    assert names(topic) == ["app-a"]
    await set_state(mon, "app-b", "ALARM")
    raised = answer(await monitoring(mon, "DescribeAlarms", StateValue="ALARM"))
    assert names(raised) == ["app-b"]
    children = answer(await monitoring(mon, "DescribeAlarms", ChildrenOfAlarmName="app-c"))
    assert names(children) == ["app-a"]
    no_children = answer(await monitoring(mon, "DescribeAlarms", ChildrenOfAlarmName="app-a"))
    assert names(no_children) == []
    parents = answer(
        await monitoring(
            mon,
            "DescribeAlarms",
            ParentsOfAlarmName="app-a",
            AlarmTypes=["CompositeAlarm"],
        )
    )
    assert names(parents, "CompositeAlarms") == ["app-c"]


async def test_describe_alarms_pages_by_name(mon: Aws) -> None:
    for name in ("p1", "p2", "p3"):
        await put_metric(mon, name)
    first = answer(await monitoring(mon, "DescribeAlarms", AlarmNamePrefix="p", MaxRecords=2))
    assert names(first) == ["p1", "p2"]
    assert first["NextToken"] == "p2"
    second = answer(
        await monitoring(
            mon, "DescribeAlarms", AlarmNamePrefix="p", MaxRecords=2, NextToken=first["NextToken"]
        )
    )
    assert names(second) == ["p3"]
    assert "NextToken" not in second


async def test_a_key_with_no_monitor_prefix_sees_no_alarms(mon: Aws, aws: Aws) -> None:
    await put_metric(mon, "hidden")
    none = Aws(aws.http, "test-none", "test-none-secret")
    assert names(answer(await monitoring(none, "DescribeAlarms"))) == []


async def test_describe_alarms_for_a_metric_matches_each_part_of_it(mon: Aws) -> None:
    await put_metric(mon, "m1", Unit="Count")
    await put_composite(mon, "c1", 'ALARM("m1")')
    metric = {"MetricName": "Errors", "Namespace": "App"}
    same = answer(
        await monitoring(
            mon,
            "DescribeAlarmsForMetric",
            **metric,
            Statistic="Sum",
            Period=60,
            Unit="Count",
        )
    )
    assert names(same) == ["m1"]
    other_statistic = answer(
        await monitoring(mon, "DescribeAlarmsForMetric", **metric, Statistic="Average")
    )
    assert names(other_statistic) == []
    other_extended = answer(
        await monitoring(mon, "DescribeAlarmsForMetric", **metric, ExtendedStatistic="p99")
    )
    assert names(other_extended) == []
    other_period = answer(await monitoring(mon, "DescribeAlarmsForMetric", **metric, Period=300))
    assert names(other_period) == []
    other_unit = answer(await monitoring(mon, "DescribeAlarmsForMetric", **metric, Unit="Seconds"))
    assert names(other_unit) == []


async def test_deleting_an_alarm_that_is_not_there_changes_nothing(mon: Aws) -> None:
    await put_metric(mon, "d1")
    answer(await monitoring(mon, "DeleteAlarms", AlarmNames=["d1", "ghost"]))
    assert names(answer(await monitoring(mon, "DescribeAlarms"))) == []


async def test_the_history_is_read_by_its_time_and_its_order(mon: Aws) -> None:
    await put_metric(mon, "h1")
    await set_state(mon, "h1", "ALARM")
    await set_state(mon, "h1", "OK")
    now = datetime.now(UTC)
    newest = answer(await monitoring(mon, "DescribeAlarmHistory", AlarmName="h1"))
    items = newest["AlarmHistoryItems"]
    assert len(items) == 2
    oldest_first = answer(
        await monitoring(mon, "DescribeAlarmHistory", AlarmName="h1", ScanBy="TimestampAscending")
    )
    assert oldest_first["AlarmHistoryItems"][0]["Timestamp"] <= items[0]["Timestamp"]
    later = answer(
        await monitoring(
            mon,
            "DescribeAlarmHistory",
            AlarmName="h1",
            StartDate=(now + timedelta(hours=1)).timestamp(),
        )
    )
    assert later["AlarmHistoryItems"] == []
    earlier = answer(
        await monitoring(
            mon,
            "DescribeAlarmHistory",
            AlarmName="h1",
            EndDate=(now - timedelta(hours=1)).timestamp(),
        )
    )
    assert earlier["AlarmHistoryItems"] == []
    within = answer(
        await monitoring(
            mon,
            "DescribeAlarmHistory",
            AlarmName="h1",
            StartDate=(now - timedelta(hours=1)).timestamp(),
            EndDate=(now + timedelta(hours=1)).timestamp(),
        )
    )
    assert len(within["AlarmHistoryItems"]) == 2
    other_kind = answer(
        await monitoring(
            mon, "DescribeAlarmHistory", AlarmName="h1", HistoryItemType="ConfigurationUpdate"
        )
    )
    assert other_kind["AlarmHistoryItems"] == []


def test_an_alarm_with_its_actions_off_sends_none() -> None:
    settings: dict[str, Any] = {"actions_enabled": False, "actions_by_state": {"ALARM": [SNS]}}
    assert amazon_alarms._actions_for(settings, "ALARM") == []
    settings["actions_enabled"] = True
    assert [action.target for action in amazon_alarms._actions_for(settings, "ALARM")] == [SNS]
    assert amazon_alarms._actions_for(settings, "OK") == []


# The evaluation step.


async def judge(cloud: FastAPI, settings: Settings, name: str) -> Any:
    async with cloud.state.sessions.begin() as session:
        row = await amazon_alarms._find_row(session, name, settings.cloud_region)
        assert row is not None
        return await amazon.evaluate(session, row, datetime.now(UTC))


async def test_a_composite_alarm_follows_the_alarms_it_names(
    mon: Aws, cloud: FastAPI, cloud_settings: Settings
) -> None:
    await put_metric(mon, "page-a")
    await put_composite(mon, "c1", 'ALARM("page-a")')
    assert (await judge(cloud, cloud_settings, "c1")).state == State.INSUFFICIENT_DATA
    await set_state(mon, "page-a", "ALARM")
    assert (await judge(cloud, cloud_settings, "c1")).state == State.ALARM
    await set_state(mon, "page-a", "OK")
    assert (await judge(cloud, cloud_settings, "c1")).state == State.OK
    answer(await monitoring(mon, "DeleteAlarms", AlarmNames=["page-a"]))
    assert (await judge(cloud, cloud_settings, "c1")).state == State.INSUFFICIENT_DATA


async def test_an_alarm_that_ignores_missing_data_keeps_its_state_when_none_comes(
    mon: Aws, cloud: FastAPI, cloud_settings: Settings
) -> None:
    await put_metric(mon, "quiet", MetricName="Missing", TreatMissingData="ignore")
    assert (await judge(cloud, cloud_settings, "quiet")).state is None


async def test_a_topic_action_needs_a_topic_that_exists(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    """The publisher tells the base the topic is gone; the base keeps it in the alarm's history."""
    async with cloud.state.sessions.begin() as session:
        with pytest.raises(Problem) as gone:
            await amazon_alarms.publish(
                session,
                "arn:aws:sns:us-east-1:000000000000:ghost",
                b"{}",
                datetime.now(UTC),
                cloud_settings,
            )
    assert gone.value.message == "The topic does not exist."


async def test_an_alarm_whose_topic_was_deleted_still_changes_state_and_keeps_the_failed_action(
    mon: Aws, cloud: FastAPI, cloud_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """A topic that is gone (never made, or deleted: the publisher finds no topic) does not stop
    the change of state. The history row keeps the action with its failure, and a later look
    is quiet."""
    ghost = "arn:aws:sns:us-east-1:000000000000:ghost"
    await put_metric(mon, "page-a")
    answer(
        await monitoring(
            mon,
            "PutCompositeAlarm",
            AlarmName="c1",
            AlarmRule='ALARM("page-a")',
            AlarmActions=[ghost],
        )
    )
    await set_state(mon, "page-a", "ALARM")
    now = datetime.now(UTC)
    # page-a has no data, so its own look would set it back; only the composite looks now.
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(CloudAlarm)
            .where(CloudAlarm.name == "page-a")
            .values(evaluate_at=now + timedelta(hours=1))
        )
    await alarms.evaluate_due(cloud.state.sessions, cloud_settings, now)
    described = answer(
        await monitoring(mon, "DescribeAlarms", AlarmNames=["c1"], AlarmTypes=["CompositeAlarm"])
    )
    assert described["CompositeAlarms"][0]["StateValue"] == "ALARM"
    async with cloud.state.sessions() as session:
        rows = (
            await session.execute(
                select(CloudAlarmHistory.actions)
                .join(CloudAlarm, CloudAlarm.id == CloudAlarmHistory.alarm_id)
                .where(CloudAlarm.name == "c1")
            )
        ).all()
    assert [actions for (actions,) in rows] == [
        [{"kind": "topic", "target": ghost, "failed": "The topic does not exist."}]
    ]
    await alarms.evaluate_due(cloud.state.sessions, cloud_settings, now + timedelta(minutes=2))
    assert "alarm evaluation failed" not in caplog.text


async def test_a_null_treat_missing_data_is_refused(mon: Aws) -> None:
    response = await monitoring(mon, "PutMetricAlarm", **alarm_body("x", TreatMissingData=None))
    assert response.status_code == 400
    assert code_of(response) == "InvalidParameterValueException"
