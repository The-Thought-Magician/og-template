"""The worker of asynchronous calls through the server (amazon_async_worker.py): a payload that is
not JSON is kept as text, a refusal of the runtime is one failed try with its own code, a
destination that has gone or refuses its message is logged and the call still ends, a call with no
dead letter queue sends nothing, a call that ends after its row is gone is not sent again, and the
loop goes on after a fault.

The fixtures and the calls are those of test_compute_amazon_async.py; the runtime is its fake.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import delete

from app.cloud.call import Refused
from app.cloud.compute import amazon_async_worker as worker
from app.cloud.compute.amazon_functions_run import Outcome, Target
from app.cloud.compute.settings_amazon_async import AsyncSettings
from app.cloud.compute.tables_amazon_async import CloudAsyncEvent
from app.config import Settings
from app.models import CloudQueue

from .conftest import Aws, arn
from .test_compute_amazon_async import (  # noqa: F401  (the fixtures and helpers of the call tests)
    CONFIG,
    EVENT,
    FN,
    INVOKE,
    LAMBDA_ARN,
    NEXT,
    FakeRuntime,
    client,
    delivered,
    fake,
    functions_on,
    lambda_call,
    make,
    queued,
    tick,
)


async def _fail_once(client: Aws, *, retries: int = 0, on_failure: str | None = None) -> None:
    """Puts a config that makes the next failure final, with the failure destination if named."""
    body: dict[str, Any] = {"MaximumRetryAttempts": retries}
    if on_failure is not None:
        body["DestinationConfig"] = {"OnFailure": {"Destination": on_failure}}
    put = await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    assert put.status_code == 200


async def test_a_payload_that_is_not_json_is_kept_as_text(
    client: Aws, cloud: FastAPI, cloud_settings: Settings, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    await make(client, NEXT)
    body = {"DestinationConfig": {"OnSuccess": {"Destination": LAMBDA_ARN + NEXT}}}
    await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    fake.answers.append(Outcome(b"plain answer", None))
    await lambda_call(client, "POST", INVOKE, b"plain request", EVENT)
    assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 2
    record = json.loads(fake.calls[1][2])
    assert record["requestPayload"] == "plain request"
    assert record["responsePayload"] == "plain answer"


async def test_a_refusal_from_the_runtime_is_one_failed_try_with_its_own_code(
    client: Aws,
    aws: Aws,
    cloud: FastAPI,
    cloud_settings: Settings,
    fake: FakeRuntime,
    functions_on: None,
) -> None:
    await make(client, FN)
    await aws.queue("ev-dead")
    await _fail_once(client, on_failure=arn("ev-dead"))
    fake.answers.append(Refused("AccessDeniedException", "The role may not run it."))
    await lambda_call(client, "POST", INVOKE, b'{"x": 1}', EVENT)
    assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 1
    (body,) = await delivered(cloud, "ev-dead")
    record = json.loads(body)
    assert record["requestContext"]["condition"] == "RetriesExhausted"
    assert record["responseContext"]["functionError"] == "AccessDeniedException"
    assert record["responsePayload"] == {"errorMessage": "The role may not run it."}


async def test_a_destination_queue_that_is_gone_loses_the_message_and_logs_it(
    client: Aws,
    aws: Aws,
    cloud: FastAPI,
    cloud_settings: Settings,
    fake: FakeRuntime,
    functions_on: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await make(client, FN)
    await aws.queue("ev-dead")
    await _fail_once(client, on_failure=arn("ev-dead"))
    async with cloud.state.sessions.begin() as session:
        await session.execute(delete(CloudQueue).where(CloudQueue.name == "ev-dead"))
    fake.answers.append(Outcome(b'{"errorMessage": "boom"}', "Unhandled"))
    await lambda_call(client, "POST", INVOKE, b'{"x": 1}', EVENT)
    with caplog.at_level(logging.WARNING, logger="app.cloud"):
        assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 1
    assert "does not exist, so its message is lost" in caplog.text
    assert await queued(cloud) == []


async def test_a_destination_message_too_big_for_the_queue_is_logged_and_the_call_ends(
    client: Aws,
    aws: Aws,
    cloud: FastAPI,
    cloud_settings: Settings,
    fake: FakeRuntime,
    functions_on: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await make(client, FN)
    await aws.queue("ev-dead", MaximumMessageSize="1024")
    await _fail_once(client, on_failure=arn("ev-dead"))
    fake.answers.append(Outcome(b'{"errorMessage": "boom"}', "Unhandled"))
    big = json.dumps({"blob": "x" * 2000}).encode()
    await lambda_call(client, "POST", INVOKE, big, EVENT)
    with caplog.at_level(logging.ERROR, logger="app.cloud"):
        assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 1
    assert "refused the message" in caplog.text
    assert await delivered(cloud, "ev-dead") == []
    assert await queued(cloud) == []


async def test_a_failed_call_with_no_dead_letter_queue_sends_nothing(
    client: Aws,
    cloud: FastAPI,
    cloud_settings: Settings,
    fake: FakeRuntime,
    functions_on: None,
) -> None:
    await make(client, FN)
    await _fail_once(client)
    fake.answers.append(Outcome(b'{"errorMessage": "boom"}', "Unhandled"))
    await lambda_call(client, "POST", INVOKE, b'{"x": 1}', EVENT)
    assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 1
    assert await queued(cloud) == []
    assert len(fake.calls) == 1


async def test_a_call_whose_row_is_gone_when_it_ends_is_settled_without_a_destination(
    client: Aws,
    cloud: FastAPI,
    cloud_settings: Settings,
    fake: FakeRuntime,
    functions_on: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await make(client, FN)
    await make(client, NEXT)
    body = {"DestinationConfig": {"OnSuccess": {"Destination": LAMBDA_ARN + NEXT}}}
    await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    await lambda_call(client, "POST", INVOKE, b'{"x": 1}', EVENT)

    async def forget_and_answer(target: Target, payload: bytes, timeout_s: int) -> Outcome:
        fake.calls.append((target.name, target.version, payload))
        async with cloud.state.sessions.begin() as session:
            await session.execute(delete(CloudAsyncEvent))
        return Outcome(b'{"ok": true}', None)

    monkeypatch.setattr(fake, "invoke", forget_and_answer)
    assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 1
    assert [call[0] for call in fake.calls] == [FN]
    assert await queued(cloud) == []


async def test_the_loop_goes_on_after_a_fault_and_ends_when_stopped(
    cloud: FastAPI,
    cloud_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[int] = []
    stop = asyncio.Event()

    async def flaky(sessions: object, settings: object, at: datetime) -> int:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the database was busy")
        stop.set()
        return 0

    monkeypatch.setattr(worker, "tick", flaky)
    monkeypatch.setattr(
        worker, "async_settings", lambda: AsyncSettings(functions_async_poll_seconds=0.1)
    )
    with caplog.at_level(logging.ERROR, logger="app.cloud"):
        await asyncio.wait_for(
            worker.run_forever(cloud.state.sessions, cloud_settings, stop), timeout=10
        )
    assert len(calls) == 2
    assert "asynchronous call worker failed; it tries again" in caplog.text
