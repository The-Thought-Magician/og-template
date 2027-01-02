"""Tests for the faults found by reading the monitor's code again: the publishers of the alarms
take the server's settings, the wildcard ARN key, and the pages of the Google lists. No database
and no cloud: the sessions are fakes, and the cloud's send is replaced by a recorder."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.grpc import messages
from app.cloud.monitor import (
    amazon_alarms,
    google_alarms,
    google_query,
    google_series,
    oracle_alarms,
)
from app.cloud.monitor.amazon_base import key_of
from app.cloud.monitor.common import Problem
from app.cloud.monitor.google_names import page_tag, seal, take_page
from app.cloud.topics import amazon_publish, google_pubsub, oracle_push, signing
from app.config import Settings

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
SERVER = cast(
    Settings, SimpleNamespace(cloud_push_local=False, cloud_topic_email=False, marker="server")
)


class _Rows:
    def __init__(self, items: list[Any]) -> None:
        self.items = items

    def scalar_one_or_none(self) -> Any:
        return self.items[0] if self.items else None

    def scalars(self) -> "_Rows":
        return self

    def all(self) -> list[Any]:
        return self.items

    def __iter__(self) -> Any:
        return iter(self.items)


class _Session:
    """Answers each execute in turn with the next list of rows."""

    def __init__(self, *answers: list[Any]) -> None:
        self.answers = list(answers)

    async def execute(self, statement: Any) -> _Rows:
        return _Rows(self.answers.pop(0) if self.answers else [])


async def test_amazon_publisher_uses_the_servers_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    async def publish(ask: Any) -> dict[str, Any]:
        seen.append(ask.settings)
        return {}

    monkeypatch.setattr(amazon_publish, "publish", publish)
    await amazon_alarms.publish(_session(), "arn:aws:sns:r:a:t", b"{}", NOW, SERVER)
    assert seen == [SERVER]


async def test_google_publisher_uses_the_servers_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    topic = SimpleNamespace(id=1)

    async def fan_out(
        call: Any, project: str, row: Any, item: Any, message_id: Any, subs: Any
    ) -> None:
        seen.append(call.settings)

    monkeypatch.setattr(google_pubsub, "fan_out", fan_out)
    session = _session([topic], [])
    await google_alarms.publish(session, "projects/p/topics/t", b"{}", NOW, SERVER)
    assert seen == [SERVER]


async def test_oracle_publisher_uses_the_servers_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    topic = SimpleNamespace(id=1)
    sub = SimpleNamespace(id=2)

    async def private_key(session: Any, settings: Any, name: str) -> str:
        return "key"

    async def notification(
        session: Any, settings: Any, now: Any, sub: Any, topic: Any, **kwargs: Any
    ) -> None:
        seen.append(settings)

    monkeypatch.setattr(signing, "private_key", private_key)
    monkeypatch.setattr(oracle_push, "notification", notification)
    session = _session([topic], [sub])
    await oracle_alarms.publish(session, "ocid1.topic.oc1..x", b"{}", NOW, SERVER)
    assert seen == [SERVER]


def test_key_of_gives_a_star_for_an_arn_that_ends_in_a_star() -> None:
    assert key_of("arn:aws:logs:us-east-1:123456789012:log-group:*") == "*"
    assert key_of("arn:aws:logs:us-east-1:123456789012:log-group:/app:*") == "*"
    assert key_of("arn:aws:logs:us-east-1:123456789012:log-group:/app") == "/app"
    assert key_of("orders") == "orders"
    assert key_of("app-orders", prefix="app-") == "orders"


def test_a_page_token_is_good_only_for_the_same_request() -> None:
    items = list(range(5))
    tag = page_tag({"filter": "a"})
    first, token = take_page(items, 2, None, tag)
    assert first == [0, 1] and token is not None
    second, token = take_page(items, 2, token, tag)
    assert second == [2, 3] and token is not None
    last, token = take_page(items, 2, token, tag)
    assert last == [4] and token is None
    _, other = take_page(items, 2, None, tag)
    with pytest.raises(Problem):
        take_page(items, 2, other, page_tag({"filter": "b"}))
    with pytest.raises(Problem):
        take_page(items, 2, seal({"at": 1, "for": "0" * 16}), tag)


class _Caller:
    def may_use_monitor(self, name: str) -> bool:
        return True


def _session(*answers: list[Any]) -> AsyncSession:
    return cast(AsyncSession, _Session(*answers))


def _caller() -> Caller:
    return cast(Caller, _Caller())


async def test_mql_query_returns_one_page_of_series_and_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    labels = {"resource.type": "gce_instance"}
    metric_rows = [SimpleNamespace(id=number, labels=labels) for number in range(3)]

    async def points(session: Any, ids: Any, **kwargs: Any) -> list[Any]:
        return []

    def series(data: Any, period: int, start: Any, end: Any) -> list[None]:
        return [None] * 2

    monkeypatch.setattr(google_query.metrics, "points", points)
    monkeypatch.setattr(google_query.metrics, "series", series)
    text = (
        "fetch gce_instance :: compute.googleapis.com/instance/cpu/utilization "
        "| within 2h | every 60s"
    )
    session = _session(metric_rows)
    first = await google_query.run(session, _caller(), "projects/p", text, NOW, size=2)
    assert len(first["timeSeriesData"]) == 2
    assert "nextPageToken" in first
    session = _session(metric_rows)
    second = await google_query.run(
        session, _caller(), "projects/p", text, NOW, size=2, token=first["nextPageToken"]
    )
    assert len(second["timeSeriesData"]) == 1
    assert "nextPageToken" not in second


async def test_series_list_returns_one_page_of_series_and_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metric_rows = [SimpleNamespace(id=number, unit="1", labels={}) for number in range(3)]

    async def keeps(tree: Any, metric: Any, budget: Any) -> bool:
        return True

    async def series_points(
        session: Any, metric: Any, start: Any, end: Any, budget: Any
    ) -> list[Any]:
        return []

    def timeseries(
        rows: Any, period: int, by: Any, reducer: str, view: str, start: Any, end: Any
    ) -> list[dict]:
        return [{"n": number} for number in range(3)]

    monkeypatch.setattr(google_series, "_keeps", keeps)
    monkeypatch.setattr(google_series, "_series_points", series_points)
    monkeypatch.setattr(google_series, "_timeseries", timeseries)
    query = {
        "filter": ['metric.type = "custom.googleapis.com/x"'],
        "interval.startTime": ["2026-12-31T00:00:00Z"],
        "interval.endTime": ["2027-01-01T00:00:00Z"],
        "pageSize": ["2"],
    }
    first = await google_series.list_series(
        _session(metric_rows), _caller(), "projects/p", query, NOW
    )
    assert first["timeSeries"] == [{"n": 0}, {"n": 1}]
    second = await google_series.list_series(
        _session(metric_rows),
        _caller(),
        "projects/p",
        {**query, "pageToken": [first["nextPageToken"]]},
        NOW,
    )
    assert second["timeSeries"] == [{"n": 2}]
    assert "nextPageToken" not in second


def test_enums_of_two_messages_may_share_value_names() -> None:
    tables = {"Left": [("kind", 1, "enum Left_Kind")], "Right": [("kind", 1, "enum Right_Kind")]}
    enums = {"Left_Kind": [("NONE", 0), ("ONE", 1)], "Right_Kind": [("NONE", 0), ("TWO", 2)]}
    classes = messages.build("test.review", "test/review.proto", tables, enums)
    assert "Kind" in classes["Left"].DESCRIPTOR.enum_types_by_name
    assert "Kind" in classes["Right"].DESCRIPTOR.enum_types_by_name
    right: Any = classes["Right"](kind=2)
    assert right.kind == 2
