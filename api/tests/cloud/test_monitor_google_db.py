"""Google's monitor on the database: entries, sinks, time series, alert policies and channels, and
one threshold alarm evaluated by its step. The handlers are called directly, with a key that may
use every name. No cloud is called, and the background loop is not started."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import config
from app.cloud.auth import Caller
from app.cloud.call import Call, Request
from app.cloud.monitor import (
    alarms,
    google,
    google_alarms,
    google_alerts,
    google_config,
    google_entries,
    google_series,
)
from app.cloud.monitor.common import Problem
from app.cloud.server import create_app
from app.models import (
    CloudAlarm,
    CloudFeed,
    CloudFeedMessage,
    CloudLogEntry,
    CloudLogGroup,
    CloudMonitorItem,
    CloudTopic,
)
from tests.reset import empty_tables

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
PROJECT = "projects/P"
JOBS_FILTER = 'metric.type = "custom.googleapis.com/jobs"'


def every_name() -> Caller:
    """A key whose monitor prefix is empty, so it may use every name."""
    return Caller("every", None, None, "google", monitor_prefix="")


@pytest.fixture
async def sessions(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Sessions]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
    yield app.state.sessions


def call_of(
    session: AsyncSession,
    settings: config.Settings,
    now: datetime = NOW,
    sessions: Sessions | None = None,
) -> Call:
    request = Request(
        method="POST", raw_path="/v2/test", query="", headers={}, body=b"", request_id="test"
    )
    return Call(request, session, settings, now, sessions)


def series_body(value: float, at: str) -> dict[str, Any]:
    return {
        "name": PROJECT,
        "timeSeries": [
            {
                "metric": {"type": "custom.googleapis.com/jobs", "labels": {"queue": "a"}},
                "resource": {"type": "global", "labels": {"project_id": "P"}},
                "metricKind": "GAUGE",
                "valueType": "DOUBLE",
                "points": [{"interval": {"endTime": at}, "value": {"doubleValue": value}}],
            }
        ],
    }


async def test_entries_are_written_and_listed(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    caller = every_name()
    async with sessions.begin() as session:
        await google_entries.write(
            call_of(session, cloud_settings),
            caller,
            {
                "entries": [
                    {
                        "logName": "projects/P/logs/app",
                        "resource": {"type": "global"},
                        "textPayload": "disk error",
                        "severity": "ERROR",
                        "timestamp": "2027-01-01T11:00:00Z",
                    },
                    {
                        "logName": "projects/P/logs/app",
                        "resource": {"type": "global"},
                        "jsonPayload": {"level": "info"},
                        "timestamp": "2027-01-01T11:30:00Z",
                    },
                ]
            },
        )
    async with sessions.begin() as session:
        found = await google_entries.list_entries(
            call_of(session, cloud_settings),
            caller,
            {"resourceNames": [PROJECT], "filter": "severity>=ERROR"},
        )
    assert [item["textPayload"] for item in found["entries"]] == ["disk error"]
    assert found["entries"][0]["logName"] == "projects/P/logs/app"


async def test_a_sink_destination_is_checked(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    caller = every_name()
    async with sessions.begin() as session:
        made = await google_config.create(
            call_of(session, cloud_settings),
            caller,
            "sink",
            PROJECT,
            {"name": "audit", "destination": "storage.googleapis.com/bucket-a"},
            {},
        )
    assert made["name"] == "projects/P/sinks/audit"
    async with sessions.begin() as session:
        with pytest.raises(Problem):
            await google_config.create(
                call_of(session, cloud_settings),
                caller,
                "sink",
                PROJECT,
                {"name": "bad", "destination": "ftp://example"},
                {},
            )


async def test_a_series_is_written_and_read_back(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    caller = every_name()
    async with sessions.begin() as session:
        await google_series.create(
            call_of(session, cloud_settings),
            caller,
            PROJECT,
            series_body(5, "2027-01-01T11:59:30Z"),
        )
    async with sessions.begin() as session:
        result = await google_series.list_series(
            session,
            caller,
            PROJECT,
            {
                "filter": ['metric.type = "custom.googleapis.com/jobs"'],
                "interval.startTime": ["2027-01-01T11:00:00Z"],
                "interval.endTime": ["2027-01-01T12:00:00Z"],
                "view": ["FULL"],
            },
            NOW,
        )
    assert result["timeSeries"][0]["points"][0]["value"] == {"doubleValue": 5.0}


async def test_a_threshold_policy_alarms(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    caller = every_name()
    async with sessions.begin() as session:
        await google_series.create(
            call_of(session, cloud_settings),
            caller,
            PROJECT,
            series_body(5, "2027-01-01T11:59:30Z"),
        )
    policy = {
        "displayName": "Jobs",
        "conditions": [
            {
                "displayName": "above one",
                "conditionThreshold": {
                    "filter": 'metric.type = "custom.googleapis.com/jobs"',
                    "comparison": "COMPARISON_GT",
                    "thresholdValue": 1,
                    "duration": "60s",
                },
            }
        ],
    }
    async with sessions.begin() as session:
        made = await google_alerts.policy_create(
            call_of(session, cloud_settings), caller, PROJECT, policy
        )
    async with sessions.begin() as session:
        alarm = await google_alerts._alarm(session, made["name"])
        judged = await google_alarms.evaluate(session, alarm, NOW)
    assert judged.state == alarms.State.ALARM


async def test_an_unbuilt_channel_is_refused_when_the_policy_is_made(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    caller = every_name()
    async with sessions.begin() as session:
        channel = await google_alerts.channel_create(
            call_of(session, cloud_settings),
            caller,
            PROJECT,
            {"type": "slack", "labels": {"channel_name": "#alerts"}},
        )
    async with sessions.begin() as session:
        with pytest.raises(Problem):
            await google_alerts.policy_create(
                call_of(session, cloud_settings),
                caller,
                PROJECT,
                {
                    "conditions": [
                        {
                            "conditionAbsent": {
                                "filter": 'metric.type = "custom.googleapis.com/jobs"',
                                "duration": "60s",
                            }
                        }
                    ],
                    "notificationChannels": [channel["name"]],
                },
            )


# Alert policies judged at a time, each kind of condition and each combiner -----------------------


def queue_body(value: float, queue: str, at: str = "2027-01-01T11:59:30Z") -> dict[str, Any]:
    body = series_body(value, at)
    body["timeSeries"][0]["metric"]["labels"]["queue"] = queue
    return body


async def judge_policy(
    sessions: Sessions,
    cloud_settings: config.Settings,
    conditions: list[dict[str, Any]],
    now: datetime = NOW,
    **extra: Any,
) -> alarms.Judgement:
    policy = {"displayName": "Jobs", "conditions": conditions, **extra}
    async with sessions.begin() as session:
        made = await google_alerts.policy_create(
            call_of(session, cloud_settings), every_name(), PROJECT, policy
        )
    async with sessions.begin() as session:
        alarm = await google_alerts._alarm(session, made["name"])
        return await google.evaluate(session, alarm, now)


def threshold(**spec: Any) -> dict[str, Any]:
    base = {
        "filter": 'metric.type = "custom.googleapis.com/jobs"',
        "comparison": "COMPARISON_GT",
        "thresholdValue": 1,
        "duration": "60s",
    }
    return {"conditionThreshold": {**base, **spec}}


async def test_a_percent_trigger_alarms_when_enough_series_breach(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    for value, queue in ((5, "a"), (0, "b")):
        async with sessions.begin() as session:
            await google_series.create(
                call_of(session, cloud_settings),
                every_name(),
                PROJECT,
                queue_body(value, queue),
            )
    aggregated = [{"perSeriesAligner": "ALIGN_MAX"}]
    judged = await judge_policy(
        sessions, cloud_settings, [threshold(trigger={"percent": 50}, aggregations=aggregated)]
    )
    assert judged.state == alarms.State.ALARM
    assert judged.reason == "1 of 2 series breach; 1 are needed."


async def test_a_threshold_with_no_breaching_series_is_ok(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        await google_series.create(
            call_of(session, cloud_settings),
            every_name(),
            PROJECT,
            series_body(5, "2027-01-01T11:59:30Z"),
        )
    judged = await judge_policy(sessions, cloud_settings, [threshold(thresholdValue=10)])
    assert judged.state == alarms.State.OK
    assert judged.reason == "No series breaches in 1 periods."


async def test_a_threshold_with_no_series_is_judged_by_its_missing_data(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    unknown = {"filter": 'metric.type = "custom.googleapis.com/none"'}
    missing = await judge_policy(sessions, cloud_settings, [threshold(**unknown)])
    assert missing.state == alarms.State.INSUFFICIENT_DATA
    active = threshold(**unknown, evaluationMissingData="EVALUATION_MISSING_DATA_ACTIVE")
    assert (await judge_policy(sessions, cloud_settings, [active])).state == alarms.State.ALARM
    ignored = threshold(**unknown, evaluationMissingData="NO_OP")
    assert (await judge_policy(sessions, cloud_settings, [ignored])).state is None


async def test_several_conditions_are_combined_by_the_combiner(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        await google_series.create(
            call_of(session, cloud_settings),
            every_name(),
            PROJECT,
            series_body(5, "2027-01-01T11:59:30Z"),
        )
    unknown = {"filter": 'metric.type = "custom.googleapis.com/none"'}
    both = [threshold(), threshold(thresholdValue=2)]
    all_alarm = await judge_policy(sessions, cloud_settings, both, combiner="AND")
    assert all_alarm.state == alarms.State.ALARM
    mixed = [threshold(), threshold(thresholdValue=10)]
    one_ok = await judge_policy(sessions, cloud_settings, mixed, combiner="AND")
    assert one_ok.state == alarms.State.OK
    empty = [threshold(**unknown), threshold(**unknown)]
    none_known = await judge_policy(sessions, cloud_settings, empty, combiner="AND")
    assert none_known.state == alarms.State.INSUFFICIENT_DATA


async def test_an_absence_condition_alarms_when_a_series_has_no_point(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    absent = {"conditionAbsent": {"filter": JOBS_FILTER, "duration": "60s"}}
    async with sessions.begin() as session:
        await google_series.create(
            call_of(session, cloud_settings),
            every_name(),
            PROJECT,
            series_body(5, "2027-01-01T11:59:30Z"),
        )
    present = await judge_policy(sessions, cloud_settings, [absent])
    assert present.state == alarms.State.OK
    later = NOW + timedelta(hours=2)
    gone = await judge_policy(sessions, cloud_settings, [absent], now=later)
    assert gone.state == alarms.State.ALARM
    assert gone.reason == "A series has no point in the duration."
    unknown = {
        "conditionAbsent": {
            "filter": 'metric.type = "custom.googleapis.com/none"',
            "duration": "60s",
        }
    }
    none = await judge_policy(sessions, cloud_settings, [unknown])
    assert none.reason == "No series has a point in the duration."


async def test_a_log_condition_alarms_on_a_matching_entry_in_the_last_minute(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    matched = {"conditionMatchedLog": {"filter": 'textPayload:"boom"'}}
    strategy: dict[str, Any] = {"alertStrategy": {"notificationRateLimit": {"period": "300s"}}}
    before = await judge_policy(sessions, cloud_settings, [matched], **strategy)
    assert before.reason == "No log matches the filter."
    async with sessions.begin() as session:
        await google_entries.write(
            call_of(session, cloud_settings),
            every_name(),
            {
                "entries": [
                    {
                        "logName": "projects/P/logs/app",
                        "resource": {"type": "global"},
                        "textPayload": "boom",
                    }
                ]
            },
        )
    judged = await judge_policy(sessions, cloud_settings, [matched], **strategy)
    assert judged.state == alarms.State.ALARM
    later = await judge_policy(
        sessions, cloud_settings, [matched], now=NOW + timedelta(hours=1), **strategy
    )
    assert later.reason == "No log entry matches the filter in the last minute."


async def test_a_disabled_policy_is_ok_and_an_unknown_condition_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    off = await judge_policy(sessions, cloud_settings, [threshold()], enabled=False)
    assert (off.state, off.reason) == (alarms.State.OK, "The policy is disabled.")
    async with sessions.begin() as session:
        alarm = cast(
            CloudAlarm,
            SimpleNamespace(
                scope=PROJECT, settings={"policy": {"conditions": [{"conditionMql": {}}]}}
            ),
        )
        with pytest.raises(Problem):
            await google_alarms.evaluate(session, alarm, NOW)
        bad_comparison = {"conditionThreshold": {"filter": JOBS_FILTER, "comparison": "NOPE"}}
        alarm.settings = {"policy": {"conditions": [bad_comparison]}}
        with pytest.raises(Problem):
            await google_alarms.evaluate(session, alarm, NOW)


async def test_an_alarm_action_puts_its_message_in_the_subscriptions_of_its_topic(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        topic = CloudTopic(cloud="google", scope="P", name="alarms")
        session.add(topic)
        await session.flush()
        session.add(
            CloudFeed(
                cloud="google",
                scope="P",
                name="sub",
                topic_id=topic.id,
                settings={"active": NOW.timestamp()},
            )
        )
    async with sessions.begin() as session:
        await google_alarms.publish(session, "projects/P/topics/alarms", b"{}", NOW, cloud_settings)
    async with sessions.begin() as session:
        feed = await session.scalar(select(CloudFeed).where(CloudFeed.name == "sub"))
        assert feed is not None
        waiting = await session.scalar(
            select(func.count())
            .select_from(CloudFeedMessage)
            .where(CloudFeedMessage.feed_id == feed.id)
        )
        assert waiting == 1
    async with sessions.begin() as session:
        with pytest.raises(Problem):
            await google_alarms.publish(
                session, "projects/P/topics/none", b"{}", NOW, cloud_settings
            )


def test_a_notification_channel_is_an_action_of_its_kind() -> None:
    topic = {"type": "pubsub", "labels": {"channel_name": "projects/P/topics/t"}}
    assert google_alarms.channel_action(topic) == alarms.Action("topic", "projects/P/topics/t")
    push = {"type": "webhook_tokenauth", "labels": {"url": "https://example.invalid/hook"}}
    assert google_alarms.channel_action(push).kind == "push"
    mail = {"type": "email", "labels": {"email_address": "ops@example.invalid"}}
    assert google_alarms.channel_action(mail).kind == "email"
    with pytest.raises(Problem):
        google_alarms.channel_action({"type": "slack", "labels": {"channel_name": "#a"}})
    with pytest.raises(Problem):
        google_alarms.channel_action({"type": "pubsub", "labels": {}})


async def test_a_wrong_code_is_counted_and_a_code_with_its_tries_used_up_is_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    caller = every_name()
    async with sessions.begin() as session:
        made = await google_alerts.channel_create(
            call_of(session, cloud_settings),
            caller,
            PROJECT,
            {"type": "pubsub", "labels": {"channel_name": "t"}},
        )
    async with sessions.begin() as session:
        await google_alerts.send_code(call_of(session, cloud_settings), caller, made["name"])
    async with sessions.begin() as session:
        with pytest.raises(Problem):
            await google_alerts.verify(
                call_of(session, cloud_settings), caller, made["name"], {"code": "x"}
            )
    async with sessions.begin() as session:
        stored = await session.scalar(
            select(CloudMonitorItem).where(CloudMonitorItem.kind == google_alerts.CODE_KIND)
        )
        assert stored is not None
        stored.settings = {**stored.settings, "tries": 5}
    async with sessions.begin() as session:
        with pytest.raises(Problem):
            await google_alerts.verify(
                call_of(session, cloud_settings, sessions=sessions),
                caller,
                made["name"],
                {"code": "x"},
            )


async def test_a_wrong_code_count_for_a_code_already_gone_is_nothing(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        counted = await google_alerts._count_wrong(
            call_of(session, cloud_settings, sessions=sessions), 999_999
        )
    assert counted == 0


async def test_a_stored_entry_without_a_severity_has_none_in_its_view(
    cloud_settings: config.Settings,
) -> None:
    entry = CloudLogEntry(
        at=NOW, received_at=NOW, severity=None, insert_id=None, body="hello", fields={}
    )
    viewed = google_entries.view(CloudLogGroup(scope=PROJECT, name="app"), entry)
    assert "severity" not in viewed
    assert viewed["textPayload"] == "hello"


async def test_a_log_listing_pages_past_names_that_the_key_may_not_see(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        session.add_all(
            [CloudLogGroup(cloud="google", scope=PROJECT, name=f"log{i:03d}") for i in range(201)]
        )
    narrow = Caller("narrow", None, None, "google", monitor_prefix="projects/P/logs/zz")
    async with sessions.begin() as session:
        listed = await google_entries.list_logs(
            call_of(session, cloud_settings), narrow, PROJECT, {"pageSize": ["1"]}
        )
    assert listed["logNames"] == []
    assert "nextPageToken" in listed
