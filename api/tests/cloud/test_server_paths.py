"""The paths of the server that the other tests do not reach: a queue's other waiters stay when one
leaves, a failing removal is logged while the others run, a change notice wakes the feed's
waiters, an unknown SQS or scheduler action is refused, and the scheduler reads its query."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Literal, cast
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from app.cloud import server
from app.cloud.topics import feeds as topic_feeds
from app.cloud.topics.waiting import feed_key
from app.config import Settings

from .conftest import Aws, refusal

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def test_a_queue_keeps_the_waiters_that_have_not_left() -> None:
    signals = server.Signals()
    with signals.watch("queue") as stays:
        with signals.watch("queue") as leaves:
            assert not leaves.is_set()
        # One waiter left; the other is still waiting on the same queue.
        assert signals.waiting["queue"] == {stays}
        signals.wake("queue")
        assert stays.is_set()
    assert "queue" not in signals.waiting


async def test_a_failing_removal_is_logged_and_the_others_still_run(
    cloud: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ran: list[datetime] = []

    async def broken(session: object, now: datetime) -> None:
        raise RuntimeError("private")

    async def fine(session: object, now: datetime) -> None:
        ran.append(now)

    monkeypatch.setattr(server, "SWEEPS", (broken, fine))
    await server._sweep_all(cloud.state.sessions, NOW)
    assert ran == [NOW]
    assert "broken failed: RuntimeError" in caplog.text
    assert "private" not in caplog.text


async def test_a_feed_change_notice_wakes_the_waiters_of_that_feed(cloud: FastAPI) -> None:
    feed = feed_key(5)
    with cloud.state.signals.watch(feed) as woken:
        async with cloud.state.sessions.begin() as session:
            await session.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {"channel": topic_feeds.FEED_CHANNEL, "payload": "5"},
            )
        await asyncio.wait_for(woken.wait(), 10)


async def test_an_sqs_action_that_does_not_exist_is_refused(aws: Aws) -> None:
    status, root = await aws.query({"Action": "NoSuchAction"})
    assert status == 400
    assert root.findtext(".//Error/Code") == "InvalidAction"


async def test_a_scheduler_operation_that_does_not_exist_is_refused(aws: Aws) -> None:
    assert await refusal(aws.scheduler("PUT", "/schedule-groups")) == "ResourceNotFoundException"


async def test_the_scheduler_reads_the_group_name_from_its_query(aws: Aws) -> None:
    listed = await aws.scheduler("GET", "/schedules?groupName=default")
    assert listed["Schedules"] == []


async def test_a_browser_preflight_to_a_function_url_reaches_the_function_url_service(
    aws: Aws,
) -> None:
    # No function has this URL, so the service answers that, rather than the server's own 405.
    response = await aws.send("OPTIONS", "/lambda-url/fn", b"", {}, "lambda")
    assert response.status_code == 404
    assert response.headers["x-amzn-errortype"] == "ResourceNotFoundException"


async def test_a_failing_step_is_logged_and_due_again_in_a_second(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken() -> None:
        raise RuntimeError("private")

    async def nothing() -> None:
        return None

    before = datetime.now(UTC)
    due = await server._step("probe", broken())
    assert due is not None and due > before
    assert "probe failed: RuntimeError" in caplog.text
    assert "private" not in caplog.text
    assert await server._step("probe", nothing()) is None


async def test_a_sql_instance_that_cannot_be_settled_is_logged_and_the_server_still_starts(
    tables: None,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(*_: object) -> None:
        raise RuntimeError("private")

    monkeypatch.setattr(server.cloud_sql, "settle_starting", broken)
    app = server.create_app(cloud_settings)
    async with app.router.lifespan_context(app):
        pass
    assert "sql start failed: RuntimeError" in caplog.text


async def test_a_long_poll_of_an_empty_queue_answers_empty_when_its_wait_ends(aws: Aws) -> None:
    url = await aws.queue("polled")
    assert await aws.receive(url, WaitTimeSeconds=1) == []


async def test_a_long_poll_ends_when_the_next_hidden_message_is_due(aws: Aws) -> None:
    url = await aws.queue("delayed")
    await aws.sqs("SendMessage", QueueUrl=url, MessageBody="later", DelaySeconds=60)
    assert await aws.receive(url, WaitTimeSeconds=1) == []
    assert await aws.receive(url) == []


def test_the_server_refuses_to_start_without_its_secret(settings: Settings) -> None:
    with pytest.raises(ValueError, match="CLOUD_SECRET"):
        server.create_app(settings)


async def test_an_untag_reads_its_tag_keys_from_the_query(aws: Aws) -> None:
    # A name that is not an ARN is refused as invalid, after its query has been read.
    assert (
        await refusal(aws.scheduler("DELETE", "/tags/no-such-arn?TagKeys=a&TagKeys=b"))
        == "ValidationException"
    )


async def test_a_query_post_to_a_queue_address_needs_no_queue_url(aws: Aws) -> None:
    url = await aws.queue("legacy")
    status, root = await aws.query({"Action": "GetQueueUrl", "QueueName": "legacy"})
    assert status == 200
    assert root.findtext(".//QueueUrl") == url
    status, root = await aws.query(
        {"Action": "SendMessage", "MessageBody": "old"}, path=urlsplit(url).path
    )
    assert status == 200
    assert await aws.bodies(url) == ["old"]


class _CountingEvent(asyncio.Event):
    """An event that counts how often the loop waits on it."""

    def __init__(self) -> None:
        super().__init__()
        self.waits = 0

    async def wait(self) -> Literal[True]:
        self.waits += 1
        return await super().wait()


async def test_the_loop_waits_its_idle_time_and_ticks_the_network_once_in_its_interval(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks: list[object] = []

    async def tick(sessions: object, settings: Settings, state: object) -> None:
        ticks.append(state)

    monkeypatch.setattr(server, "IDLE", 0.01)
    monkeypatch.setattr(server, "NETWORK_EVERY", timedelta(hours=1))
    monkeypatch.setattr(server.cloud_network, "tick", tick)
    state = cast(server.cloud_network.Network, SimpleNamespace(dns=object()))
    signals = server.Signals()
    waited = _CountingEvent()
    signals.work = waited
    loop = asyncio.create_task(
        server.background(cloud.state.sessions, cloud_settings, signals, cloud.state.pushes, state)
    )
    for _ in range(400):
        if waited.waits >= 3:
            break
        await asyncio.sleep(0.05)
    signals.stop()
    await asyncio.wait_for(loop, 10)
    assert waited.waits >= 3
    # The network is ticked on the first round, and not again until its interval has passed.
    assert ticks == [state]


async def test_a_queue_deleted_while_a_long_poll_waits_ends_that_poll_empty(
    cloud: FastAPI, aws: Aws
) -> None:
    url = await aws.queue("vanishing")
    poll = asyncio.create_task(aws.receive(url, WaitTimeSeconds=5))
    await asyncio.sleep(0.2)
    await aws.sqs("DeleteQueue", QueueUrl=url)
    cloud.state.signals.wake_all()
    assert await asyncio.wait_for(poll, 10) == []


async def test_the_proxy_and_the_bus_are_closed_when_the_server_stops(
    tables: None, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[str] = []

    async def stop_proxy() -> None:
        closed.append("proxy")

    async def start_proxy(settings: Settings) -> Callable[[], Awaitable[None]]:
        return stop_proxy

    class FakeBus:
        def close(self) -> None:
            closed.append("bus")

        async def wait_closed(self) -> None:
            closed.append("bus waited")

    async def start_bus(*_: object) -> FakeBus:
        return FakeBus()

    monkeypatch.setattr(server.cloud_network, "start_proxy", start_proxy)
    monkeypatch.setattr(server.bus_listener, "start", start_bus)
    app = server.create_app(cloud_settings)
    async with app.router.lifespan_context(app):
        pass
    assert closed == ["proxy", "bus", "bus waited"]


async def test_a_claimant_that_gives_no_answer_passes_the_call_on_to_the_queues(
    tables: None, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    async def not_mine(request: object, request_id: str) -> None:
        asked.append(request_id)
        return None

    probe = server.Service("probe", lambda path, query, headers: path == "/probe-claim", not_mine)
    monkeypatch.setattr(server, "services", lambda *_: (probe,))
    app = server.create_app(cloud_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            response = await http.get("/probe-claim")
    assert len(asked) == 1
    # The queues refuse the unsigned call, which they do after the claimant has passed it on.
    assert response.status_code == 403
