"""Amazon's monitor on the database: log events and a filter over them, a metric written and read
back as statistics, and one metric alarm evaluated by its step. The handlers are called directly,
with a key that may use every name. No cloud is called, and the background loop is not started."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import config
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request
from app.cloud.monitor import amazon_alarms, amazon_live, amazon_logs, amazon_metrics
from app.cloud.monitor.alarms import State
from app.cloud.monitor.amazon_base import Ctx
from app.cloud.server import create_app
from tests.reset import empty_tables

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
REGION = "test-region-1"


class EveryName(Caller):
    """A key that may use every name, as a key made with an empty monitor prefix may."""

    def __init__(self) -> None:
        super().__init__("every", None, None, "amazon", monitor_prefix="")


@pytest.fixture
async def sessions(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Sessions]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
    yield app.state.sessions


def ctx_of(session: AsyncSession, settings: config.Settings, service: str = "logs") -> Ctx:
    request = Request(
        method="POST", raw_path="/", query="", headers={}, body=b"{}", request_id="test"
    )
    call = Call(request, session, settings, NOW)
    return Ctx(call, EveryName(), service, REGION)


async def test_events_are_written_and_filtered(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    moment = int(NOW.timestamp() * 1000)
    async with sessions.begin() as session:
        ctx = ctx_of(session, cloud_settings)
        await amazon_logs.create_group(ctx, {"logGroupName": "app"})
        await amazon_logs.create_stream(ctx, {"logGroupName": "app", "logStreamName": "s1"})
        await amazon_logs.put_events(
            ctx,
            {
                "logGroupName": "app",
                "logStreamName": "s1",
                "logEvents": [
                    {"timestamp": moment, "message": '{"status": 500}'},
                    {"timestamp": moment + 1, "message": '{"status": 200}'},
                ],
            },
        )
        found = await amazon_logs.filter_events(
            ctx, {"logGroupName": "app", "filterPattern": "{ $.status = 500 }"}
        )
        assert [event["message"] for event in found["events"]] == ['{"status": 500}']


async def test_a_metric_is_written_and_read_as_statistics(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        ctx = ctx_of(session, cloud_settings, "monitoring")
        await amazon_metrics.put_metric_data(
            ctx,
            {
                "Namespace": "App",
                "MetricData": [
                    {
                        "MetricName": "Errors",
                        "Value": 2.0,
                        "Timestamp": (NOW - timedelta(seconds=30)).timestamp(),
                    }
                ],
            },
        )
        out = await amazon_metrics.get_metric_statistics(
            ctx,
            {
                "Namespace": "App",
                "MetricName": "Errors",
                "StartTime": (NOW - timedelta(minutes=10)).timestamp(),
                "EndTime": NOW.timestamp(),
                "Period": 60,
                "Statistics": ["Sum"],
            },
        )
        assert sum(point["Sum"] for point in out["Datapoints"]) == 2.0


async def test_a_metric_alarm_goes_to_alarm_on_its_step(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        ctx = ctx_of(session, cloud_settings, "monitoring")
        await amazon_metrics.put_metric_data(
            ctx,
            {
                "Namespace": "App",
                "MetricData": [
                    {
                        "MetricName": "Errors",
                        "Value": 5.0,
                        "Timestamp": (NOW - timedelta(seconds=30)).timestamp(),
                    }
                ],
            },
        )
        await amazon_alarms.put_metric_alarm(
            ctx,
            {
                "AlarmName": "too-many",
                "MetricName": "Errors",
                "Namespace": "App",
                "Statistic": "Sum",
                "Period": 60,
                "EvaluationPeriods": 1,
                "Threshold": 1.0,
                "ComparisonOperator": "GreaterThanThreshold",
            },
        )
        alarm = await amazon_alarms._find_row(session, "too-many", REGION)
        assert alarm is not None
        judgement = await amazon_alarms.evaluate(session, alarm, NOW)
        assert judgement.state == State.ALARM


async def test_a_live_tail_is_refused_where_the_server_gave_no_session_factory(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        ctx = ctx_of(session, cloud_settings)
        await amazon_logs.create_group(ctx, {"logGroupName": "app"})
        with pytest.raises(Refused) as refused:
            await amazon_live.start_live_tail(ctx, {"logGroupIdentifiers": ["app"]})
    assert refused.value.code == "InternalFailure"
