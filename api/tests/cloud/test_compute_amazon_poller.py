"""The event source poller over the database and the queues: one batch of a mapping is read, the
function is called with no transaction open, and the answer settles the batch. The function runs in
a fake runtime; no container runs.

The key may use every function and queue name, so it is made with empty prefixes.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.auth import add_key
from app.cloud.compute import amazon_event_poller as poller
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.amazon_functions_run import Outcome, Runtime, set_runtime
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_amazon_lambda import CloudEventSourceMapping
from app.cloud.compute.tables_compute import CloudFunction
from app.config import Settings

from .amazon_functions_support import create_body, lambda_call
from .conftest import SECRET, Aws, arn

MAPPINGS = "/2015-03-31/event-source-mappings"


class Fake:
    """The runtime of the poller tests. Each call is kept; its answer is the next one set, or an
    empty success. A hook may run in the middle of a call."""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []
        self.answers: list[Outcome | Exception] = []
        self.during: Any = None

    async def invoke(self, target: Any, payload: bytes, timeout_s: int) -> Outcome:
        self.payloads.append(json.loads(payload))
        if self.during is not None:
            await self.during()
        item = self.answers.pop(0) if self.answers else Outcome(b"{}", None)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def mappings_on() -> Iterator[None]:
    use_settings(
        ComputeSettings.model_validate(
            {"functions_enabled": True, "functions_event_sources_enabled": True}
        )
    )
    yield None
    use_settings(None)


@pytest.fixture
def fake() -> Iterator[Fake]:
    runtime = Fake()
    set_runtime(cast(Runtime, runtime))
    yield runtime
    set_runtime(None)


@pytest.fixture
async def fn_client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, "", "", "poll-key", "poll-secret", function_prefix="")
    yield Aws(aws.http, "poll-key", "poll-secret")


async def mapping(client: Aws, aws: Aws, queue: str, filters: dict[str, Any] | None = None) -> str:
    """A function and a mapping of a queue to it, with no window to wait for. Returns its UUID."""
    made = await lambda_call(client, "POST", "/2015-03-31/functions", create_body("poll-fn"))
    assert made.status_code == 201
    await aws.queue(queue)
    body: dict[str, Any] = {
        "EventSourceArn": arn(queue),
        "FunctionName": "poll-fn",
        "MaximumBatchingWindowInSeconds": 0,
        "FunctionResponseTypes": ["ReportBatchItemFailures"],
    }
    if filters is not None:
        body["FilterCriteria"] = filters
    created = await lambda_call(client, "POST", MAPPINGS, json.dumps(body).encode())
    assert created.status_code == 202, created.text
    return str(created.json()["UUID"])


async def send(aws: Aws, queue: str, *bodies: str) -> list[str]:
    url = await aws.queue(queue)
    ids = []
    for text in bodies:
        sent = await aws.sqs("SendMessage", QueueUrl=url, MessageBody=text)
        ids.append(str(sent["MessageId"]))
    return ids


async def record(cloud: FastAPI, uid: str) -> dict[str, Any]:
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(
            select(CloudEventSourceMapping).where(CloudEventSourceMapping.uuid == uid)
        )
        assert row is not None
        return {"result": row.last_result, "enabled": row.enabled}


async def test_a_batch_is_read_called_and_deleted(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    uid = await mapping(fn_client, aws, "batch-q")
    await send(aws, "batch-q", "one", "two")
    deleted = await poller.poll_mapping(cloud.state.sessions, cloud_settings, uid)
    assert deleted == 2
    assert len(fake.payloads[0]["Records"]) == 2
    assert fake.payloads[0]["Records"][0]["eventSource"] == "aws:sqs"
    assert (await record(cloud, uid))["result"] == "2 processed"


async def test_a_reported_failure_is_kept_and_the_rest_are_deleted(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    uid = await mapping(fn_client, aws, "report-q")
    first, _ = await send(aws, "report-q", "keep me", "delete me")
    fake.answers.append(
        Outcome(json.dumps({"batchItemFailures": [{"itemIdentifier": first}]}).encode(), None)
    )
    deleted = await poller.poll_mapping(cloud.state.sessions, cloud_settings, uid)
    assert deleted == 1
    assert (await record(cloud, uid))["result"] == "1 processed, 1 kept"


async def test_a_function_error_keeps_the_whole_batch(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    uid = await mapping(fn_client, aws, "error-q")
    await send(aws, "error-q", "one")
    fake.answers.append(Outcome(b"{}", "Unhandled"))
    assert await poller.poll_mapping(cloud.state.sessions, cloud_settings, uid) == 0
    assert (await record(cloud, uid))["result"] == "Function error"


async def test_an_answer_of_the_wrong_shape_keeps_the_batch(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    uid = await mapping(fn_client, aws, "shape-q")
    await send(aws, "shape-q", "one")
    fake.answers.append(Outcome(b"[]", None))
    assert await poller.poll_mapping(cloud.state.sessions, cloud_settings, uid) == 0
    assert (await record(cloud, uid))["result"] == "Invalid answer: the batch is kept"


async def test_messages_the_filters_drop_are_deleted_without_a_call(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    filters = {"Filters": [{"Pattern": json.dumps({"body": {"City": ["Seattle"]}})}]}
    uid = await mapping(fn_client, aws, "filter-q", filters)
    await send(aws, "filter-q", json.dumps({"City": "Paris"}))
    assert await poller.poll_mapping(cloud.state.sessions, cloud_settings, uid) == 1
    assert fake.payloads == []
    assert (await record(cloud, uid))["result"] == "Filtered out"


async def test_a_kept_message_goes_to_the_function_past_the_filters(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    filters = {"Filters": [{"Pattern": json.dumps({"body": {"City": ["Seattle"]}})}]}
    uid = await mapping(fn_client, aws, "pass-q", filters)
    await send(aws, "pass-q", json.dumps({"City": "Seattle"}), json.dumps({"City": "Paris"}))
    assert await poller.poll_mapping(cloud.state.sessions, cloud_settings, uid) == 2
    assert len(fake.payloads[0]["Records"]) == 1
    assert (await record(cloud, uid))["result"] == "1 processed"


async def test_an_empty_queue_processes_nothing(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    uid = await mapping(fn_client, aws, "empty-q")
    assert await poller.poll_mapping(cloud.state.sessions, cloud_settings, uid) == 0
    assert fake.payloads == []
    assert (await record(cloud, uid))["result"] == "No records processed"


async def test_a_disabled_mapping_is_not_polled(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    uid = await mapping(fn_client, aws, "off-q")
    await send(aws, "off-q", "waiting")
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(
            select(CloudEventSourceMapping).where(CloudEventSourceMapping.uuid == uid)
        )
        assert row is not None
        row.enabled = False
    assert await poller.poll_mapping(cloud.state.sessions, cloud_settings, uid) == 0
    assert fake.payloads == []


async def test_a_mapping_whose_function_is_gone_keeps_its_batch(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    uid = await mapping(fn_client, aws, "gone-q")
    await send(aws, "gone-q", "stays")
    async with cloud.state.sessions.begin() as session:
        fn = await session.scalar(select(CloudFunction).where(CloudFunction.name == "poll-fn"))
        assert fn is not None
        await session.delete(fn)
    assert await poller.poll_mapping(cloud.state.sessions, cloud_settings, uid) == 0
    assert (await record(cloud, uid))["result"] == "Function not found"


async def test_a_mapping_removed_during_its_call_deletes_nothing(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    uid = await mapping(fn_client, aws, "removed-q")
    await send(aws, "removed-q", "gone soon")

    async def remove() -> None:
        async with cloud.state.sessions.begin() as session:
            row = await session.scalar(
                select(CloudEventSourceMapping).where(CloudEventSourceMapping.uuid == uid)
            )
            assert row is not None
            await session.delete(row)

    fake.during = remove
    assert await poller.poll_mapping(cloud.state.sessions, cloud_settings, uid) == 0


async def test_a_pass_goes_on_past_a_mapping_that_fails(
    cloud: FastAPI,
    cloud_settings: Settings,
    aws: Aws,
    fn_client: Aws,
    mappings_on: None,
    fake: Fake,
) -> None:
    uid = await mapping(fn_client, aws, "pass-one-q")
    await send(aws, "pass-one-q", "one")
    fake.answers.append(RuntimeError("the box broke"))
    total = await poller.poll_once(cloud.state.sessions, cloud_settings)
    assert total == 0
    assert (await record(cloud, uid))["result"] == ""

    await send(aws, "pass-one-q", "two")
    assert await poller.poll_once(cloud.state.sessions, cloud_settings) == 1


async def test_the_loop_polls_until_it_is_stopped(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = asyncio.Event()
    passes: list[int] = []

    async def one_pass(sessions: Any, settings: Any) -> int:
        passes.append(1)
        if len(passes) == 1:
            raise RuntimeError("the pass broke")
        if len(passes) == 2:
            return 0
        stop.set()
        return 0

    monkeypatch.setattr(poller, "poll_once", one_pass)
    await poller.run_forever(cloud.state.sessions, cloud_settings, 0.01, stop)
    assert len(passes) == 3
