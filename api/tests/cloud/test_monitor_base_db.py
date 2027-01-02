"""The base of the monitor on the database: log groups and retention, metrics and their points,
alarms with their history and actions, and the HTTP door with a part that is not built yet. No
cloud is called, and the background loop is not started; each step is called by the test."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import config
from app.cloud import keys, monitor
from app.cloud.call import Refused
from app.cloud.monitor import alarms, logs, metrics
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem, Rule
from app.cloud.server import create_app
from app.models import CloudAlarm, CloudAlarmHistory, CloudPoint
from tests.reset import empty_tables

from .network_google_support import self_signed

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
MINUTE = timedelta(seconds=60)


@pytest.fixture
async def sessions(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Sessions]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
    yield app.state.sessions


async def _keep_errors(rows: list[Any]) -> list[bool]:
    return ["error" in row.body for row in rows]


async def test_a_group_is_made_once(sessions: Sessions) -> None:
    async with sessions.begin() as session:
        _, first = await logs.ensure_group(session, "amazon", "", "app")
        _, second = await logs.ensure_group(session, "amazon", "", "app")
    assert (first, second) == (True, False)


async def test_entries_are_written_and_a_filter_keeps_some(sessions: Sessions) -> None:
    async with sessions.begin() as session:
        group, _ = await logs.ensure_group(session, "amazon", "", "app")
        events = [
            logs.Event(NOW, "error one"),
            logs.Event(NOW + MINUTE, "fine", stream="b"),
            logs.Event(NOW + 2 * MINUTE, "error two"),
        ]
        await logs.write(session, group, events, now=NOW, max_event=1000, max_batch=10_000)
    async with sessions.begin() as session:
        group = await logs.find_group(session, "amazon", "", "app")
        assert group is not None
        kept, after = await logs.scan(session, group, _keep_errors, Budget(), limit=10)
    assert [row.body for row in kept] == ["error one", "error two"]
    assert after is None


async def test_a_scan_stops_at_its_limit_and_goes_on_from_the_cursor(sessions: Sessions) -> None:
    async with sessions.begin() as session:
        group, _ = await logs.ensure_group(session, "amazon", "", "app")
        events = [logs.Event(NOW + index * MINUTE, "error") for index in range(3)]
        await logs.write(session, group, events, now=NOW, max_event=1000, max_batch=10_000)
    async with sessions.begin() as session:
        group = await logs.find_group(session, "amazon", "", "app")
        assert group is not None
        first, cursor = await logs.scan(session, group, _keep_errors, Budget(), limit=2)
        second, after = await logs.scan(
            session, group, _keep_errors, Budget(), limit=2, after=cursor
        )
    assert len(first) == 2
    assert cursor is not None
    assert len(second) == 1
    assert after is None


async def test_an_event_over_the_size_limit_is_refused(sessions: Sessions) -> None:
    async with sessions.begin() as session:
        group, _ = await logs.ensure_group(session, "amazon", "", "app")
        with pytest.raises(Problem) as refused:
            await logs.write(
                session,
                group,
                [logs.Event(NOW, "x" * 2000)],
                now=NOW,
                max_event=1000,
                max_batch=10_000,
            )
    assert refused.value.kind == "too_large"


async def test_entries_older_than_the_retention_are_removed(sessions: Sessions) -> None:
    async with sessions.begin() as session:
        group, _ = await logs.ensure_group(session, "amazon", "", "app", retention_days=1)
        events = [logs.Event(NOW - timedelta(days=2), "old"), logs.Event(NOW, "new")]
        await logs.write(session, group, events, now=NOW, max_event=1000, max_batch=10_000)
    async with sessions.begin() as session:
        removed = await logs.remove_expired(session, NOW)
    assert removed == 1


async def test_points_are_read_and_a_read_over_the_rows_is_refused(sessions: Sessions) -> None:
    series = metrics.Series("amazon", "", "ns", "cpu", {"host": "a"})
    async with sessions.begin() as session:
        metric = await metrics.ensure_metric(session, series)
        points = [metrics.single(NOW + index * MINUTE, float(index)) for index in range(3)]
        await metrics.write_points(session, metric, points, max_points=10)
        metric_id = metric.id
    async with sessions.begin() as session:
        data = await metrics.points(
            session, [metric_id], start=NOW, end=NOW + 3 * MINUTE, budget=Budget()
        )
        assert len(data) == 3
        with pytest.raises(Problem) as refused:
            await metrics.points(
                session, [metric_id], start=NOW, end=NOW + 3 * MINUTE, budget=Budget(rows=2)
            )
    assert refused.value.kind == "too_much"


async def test_too_many_points_in_one_call_are_refused(sessions: Sessions) -> None:
    series = metrics.Series("amazon", "", "ns", "mem")
    async with sessions.begin() as session:
        metric = await metrics.ensure_metric(session, series)
        points = [metrics.single(NOW, 1.0), metrics.single(NOW, 2.0)]
        with pytest.raises(Problem) as refused:
            await metrics.write_points(session, metric, points, max_points=1)
    assert refused.value.kind == "limit"


async def test_old_fine_points_are_merged_into_a_coarser_period(sessions: Sessions) -> None:
    series = metrics.Series("amazon", "", "ns", "disk")
    old = NOW - timedelta(days=20)
    async with sessions.begin() as session:
        metric = await metrics.ensure_metric(session, series)
        await metrics.write_points(
            session,
            metric,
            [
                metrics.PointIn(old, 1, 1.0, 1.0, 1.0, (1.0,), 60),
                metrics.PointIn(old, 1, 2.0, 2.0, 2.0, (2.0,), 60),
            ],
            max_points=10,
        )
    rules = [
        Rule("amazon", 300, timedelta(days=63), coarsen_to=300, coarsen_after=timedelta(days=15))
    ]
    async with sessions.begin() as session:
        await metrics.apply_retention(session, NOW, rules)
    async with sessions.begin() as session:
        rows = (await session.execute(select(CloudPoint))).scalars().all()
    assert len(rows) == 1
    assert rows[0].period == 300
    assert rows[0].count == 2
    assert rows[0].total == pytest.approx(3.0)


async def test_an_alarm_sends_its_change_once(
    sessions: Sessions, cloud_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[bytes] = []

    async def evaluator(session: Any, alarm: Any, now: datetime) -> alarms.Judgement:
        return alarms.Judgement(alarms.State.ALARM, "2 of 2 datapoints breach; 2 are needed.")

    async def publish(session: Any, name: str, body: bytes, now: datetime, settings: Any) -> None:
        sent.append(body)

    monkeypatch.setitem(alarms.EVALUATORS, "test", evaluator)
    monkeypatch.setitem(alarms.PUBLISHERS, "test", publish)
    async with sessions.begin() as session:
        await alarms.make(
            session,
            "test",
            "s",
            "cpu",
            settings_json={"period": 60},
            actions=[alarms.Action("topic", "orders")],
            server=cloud_settings,
            now=NOW,
        )
    next_at = await alarms.evaluate_due(sessions, cloud_settings, NOW)
    assert next_at == NOW + MINUTE
    assert len(sent) == 1
    assert b'"state": "ALARM"' in sent[0]
    await alarms.evaluate_due(sessions, cloud_settings, NOW + MINUTE)
    assert len(sent) == 1
    async with sessions.begin() as session:
        history = (await session.execute(select(CloudAlarmHistory))).scalars().all()
    assert [(row.from_state, row.to_state) for row in history] == [("INSUFFICIENT_DATA", "ALARM")]


async def test_an_action_the_server_cannot_send_is_refused_when_the_alarm_is_made(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        with pytest.raises(Problem) as refused:
            await alarms.make(
                session,
                "amazon",
                "",
                "mail",
                settings_json={},
                actions=[alarms.Action("email", "owner@example.com")],
                server=cloud_settings,
                now=NOW,
            )
    assert refused.value.kind == "invalid"


async def test_a_failing_evaluation_moves_the_next_look_on(
    sessions: Sessions, cloud_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(session: Any, alarm: Any, now: datetime) -> alarms.Judgement:
        raise RuntimeError("boom")

    monkeypatch.setitem(alarms.EVALUATORS, "broken", broken)
    async with sessions.begin() as session:
        alarm = await alarms.make(
            session,
            "broken",
            "",
            "bad",
            settings_json={"period": 60},
            actions=[],
            server=cloud_settings,
            now=NOW,
        )
        alarm_id = alarm.id
    await alarms.evaluate_due(sessions, cloud_settings, NOW)
    async with sessions.begin() as session:
        stored = await session.get(CloudAlarm, alarm_id)
    assert stored is not None
    assert stored.evaluate_at == NOW + MINUTE
    assert stored.state == "INSUFFICIENT_DATA"


async def test_the_background_steps_run_on_an_empty_database(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    assert await monitor.tick(sessions, cloud_settings, NOW) is None
    await monitor.expire(sessions, NOW)


async def _logging_bearer(sessions: Sessions, cloud_settings: config.Settings) -> dict[str, str]:
    """A signed token of a Google key made here, for a call to the Logging API."""
    async with sessions.begin() as session:
        file = json.loads(
            await keys.make_google(session, cloud_settings, None, monitor="projects/")
        )
    token = self_signed(file, "https://logging.googleapis.com/", datetime.now(UTC))
    return {"authorization": f"Bearer {token}"}


async def test_the_json_door_answers_an_unbuilt_call_in_its_own_shape(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    app = create_app(cloud_settings)
    headers = await _logging_bearer(sessions, cloud_settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v2/entries:copy", headers=headers, json={})
    assert response.status_code == 501
    assert response.json()["error"]["status"] == "UNIMPLEMENTED"


async def test_call_json_passes_a_part_refusal_through(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    headers = await _logging_bearer(sessions, cloud_settings)
    with pytest.raises(Refused) as refused:
        await monitor.call_json(
            "/v2/entries:copy",
            headers,
            {},
            request_id="r",
            sessions=sessions,
            settings=cloud_settings,
        )
    assert (refused.value.code, refused.value.status) == ("UNIMPLEMENTED", 501)


async def test_a_publisher_gets_the_servers_settings(
    sessions: Sessions, cloud_settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[config.Settings] = []

    async def evaluator(session: Any, alarm: Any, now: datetime) -> alarms.Judgement:
        return alarms.Judgement(alarms.State.ALARM, "2 of 2 datapoints breach; 2 are needed.")

    async def publish(session: Any, name: str, body: bytes, now: datetime, settings: Any) -> None:
        seen.append(settings)

    monkeypatch.setitem(alarms.EVALUATORS, "test", evaluator)
    monkeypatch.setitem(alarms.PUBLISHERS, "test", publish)
    async with sessions.begin() as session:
        await alarms.make(
            session,
            "test",
            "s",
            "cpu",
            settings_json={"period": 60},
            actions=[alarms.Action("topic", "orders")],
            server=cloud_settings,
            now=NOW,
        )
    await alarms.evaluate_due(sessions, cloud_settings, NOW)
    assert seen == [cloud_settings]


async def test_history_gives_the_newest_rows_under_the_limit(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        alarm = await alarms.make(
            session,
            "test",
            "s",
            "cpu",
            settings_json={"period": 60},
            actions=[],
            server=cloud_settings,
            now=NOW,
        )
        for hours in range(5):
            session.add(
                CloudAlarmHistory(
                    alarm_id=alarm.id,
                    at=NOW + timedelta(hours=hours),
                    from_state="OK",
                    to_state="ALARM",
                )
            )
    async with sessions.begin() as session:
        alarm = (await session.execute(select(CloudAlarm))).scalar_one()
        rows = await alarms.history(session, alarm, start=None, end=None, limit=2)
    assert [row.at for row in rows] == [NOW + timedelta(hours=3), NOW + timedelta(hours=4)]
