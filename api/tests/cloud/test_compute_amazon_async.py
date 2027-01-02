"""Lambda's asynchronous calls and streamed answers, through the cloud server and its database.

The worker is run by hand with a fixed time, and the runtime is a fake that gives the answers each
test sets.
The key of these tests may use every function name: it is made here, with `function_prefix` set to
"".
"""

import asyncio
import base64
import io
import json
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select

from app.cloud.auth import add_key
from app.cloud.call import Refused
from app.cloud.compute import amazon_async_worker as worker
from app.cloud.compute.amazon_async_queue import use_async_settings
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.amazon_functions_run import Outcome, Runtime, Target, set_runtime
from app.cloud.compute.settings_amazon_async import AsyncSettings
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_amazon_async import CloudAsyncEvent
from app.cloud.compute.tables_compute import CloudFunction
from app.cloud.containers import ContainerError
from app.config import Settings
from app.models import CloudMessage, CloudQueue

from .conftest import SECRET, Aws, arn

JSON = {"content-type": "application/json"}
FN = "ev-fn"
NEXT = "ev-next"
EVENT = {"x-amz-invocation-type": "Event"}
CONFIG = f"/2019-09-25/functions/{FN}/event-invoke-config"
STREAM = f"/2021-11-15/functions/{FN}/response-streaming-invocations"
INVOKE = f"/2015-03-31/functions/{FN}/invocations"
LAMBDA_ARN = "arn:aws:lambda:us-east-1:000000000000:function:"


class FakeRuntime:
    """Answers each call with the next answer set by the test, or an empty success when none is
    left. A delete or a change of code asks it to forget the boxes of the function."""

    def __init__(self) -> None:
        self.answers: list[Outcome | Exception] = []
        self.calls: list[tuple[str, str, bytes]] = []
        self.forgotten: list[str] = []

    async def invoke(self, target: Target, payload: bytes, timeout_s: int) -> Outcome:
        self.calls.append((target.name, target.version, payload))
        item = self.answers.pop(0) if self.answers else Outcome(b'{"ok": true}', None)
        if isinstance(item, Exception):
            raise item
        return item

    async def forget(self, name: str) -> None:
        self.forgotten.append(name)


@pytest.fixture
def functions_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"functions_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
def fake() -> Iterator[FakeRuntime]:
    runtime = FakeRuntime()
    set_runtime(cast(Runtime, runtime))
    yield runtime
    set_runtime(None)


@pytest.fixture
async def client(aws: Aws, cloud: FastAPI) -> Aws:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "ev-key", "ev-secret", function_prefix="")
    return Aws(aws.http, "ev-key", "ev-secret")


def code_zip() -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("app.py", "def handler(event, context):\n    return event\n")
    return base64.b64encode(buf.getvalue()).decode("ascii")


async def make(client: Aws, name: str, **extra: Any) -> None:
    body: dict[str, Any] = {
        "FunctionName": name,
        "Runtime": "python3.13",
        "Handler": "app.handler",
        "Role": "arn:aws:iam::000000000000:role/run",
        "Code": {"ZipFile": code_zip()},
    } | extra
    made = await client.send(
        "POST", "/2015-03-31/functions", json.dumps(body).encode(), JSON, "lambda"
    )
    assert made.status_code == 201, made.text


async def lambda_call(
    client: Aws, method: str, path: str, body: bytes = b"", headers: dict[str, str] | None = None
) -> Any:
    return await client.send(method, path, body, JSON | (headers or {}), "lambda")


async def queued(cloud: FastAPI) -> list[SimpleNamespace]:
    """The waiting calls, copied out of the session so their fields can be read after it closes."""
    async with cloud.state.sessions.begin() as session:
        rows = (await session.scalars(select(CloudAsyncEvent))).all()
        return [
            SimpleNamespace(
                id=row.id,
                function_name=row.function_name,
                qualifier=row.qualifier,
                version=row.version,
                payload=row.payload,
                attempts=row.attempts,
                first_at=row.first_at,
                run_at=row.run_at,
            )
            for row in rows
        ]


async def tick(cloud: FastAPI, settings: Settings, at: datetime) -> int:
    return await worker.tick(cloud.state.sessions, settings, at)


async def delivered(cloud: FastAPI, name: str) -> list[str]:
    """The bodies a queue got. Read from the table: the worker sends them at the time it ticks
    at, which the tests set ahead, so a receive at the real time would not see them yet."""
    async with cloud.state.sessions.begin() as session:
        query = (
            select(CloudMessage.body)
            .join(CloudQueue, CloudMessage.queue_id == CloudQueue.id)
            .where(CloudQueue.name == name)
            .order_by(CloudMessage.id)
        )
        return list(await session.scalars(query))


# The configs of a function.


async def test_a_config_is_put_read_and_deleted(client: Aws, aws: Aws, functions_on: None) -> None:
    await make(client, FN)
    await aws.queue("ev-dead")
    body = {
        "MaximumRetryAttempts": 1,
        "MaximumEventAgeInSeconds": 600,
        "DestinationConfig": {"OnFailure": {"Destination": arn("ev-dead")}},
    }
    put = await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    assert put.status_code == 200
    assert put.json()["DestinationConfig"] == {"OnFailure": {"Destination": arn("ev-dead")}}
    got = await lambda_call(client, "GET", CONFIG)
    assert got.json()["MaximumRetryAttempts"] == 1
    assert got.json()["MaximumEventAgeInSeconds"] == 600
    assert got.json()["FunctionArn"].endswith(f":function:{FN}:$LATEST")
    gone = await lambda_call(client, "DELETE", CONFIG)
    assert gone.status_code == 204
    missing = await lambda_call(client, "GET", CONFIG)
    assert missing.status_code == 404
    assert missing.headers["x-amzn-errortype"] == "ResourceNotFoundException"


async def test_an_update_changes_only_the_fields_it_names(client: Aws, functions_on: None) -> None:
    await make(client, FN)
    first = {"MaximumRetryAttempts": 1, "MaximumEventAgeInSeconds": 600}
    await lambda_call(client, "PUT", CONFIG, json.dumps(first).encode())
    update = await lambda_call(
        client, "POST", CONFIG, json.dumps({"MaximumEventAgeInSeconds": 120}).encode()
    )
    assert update.status_code == 200
    body = update.json()
    assert body["MaximumRetryAttempts"] == 1
    assert body["MaximumEventAgeInSeconds"] == 120


async def test_the_list_shows_the_configs_of_the_function(client: Aws, functions_on: None) -> None:
    await make(client, FN)
    await lambda_call(client, "PUT", CONFIG, json.dumps({"MaximumRetryAttempts": 0}).encode())
    listed = await lambda_call(client, "GET", f"{CONFIG}/list")
    assert listed.status_code == 200
    items = listed.json()["FunctionEventInvokeConfigs"]
    assert [item["MaximumRetryAttempts"] for item in items] == [0]
    assert "NextMarker" not in listed.json()


@pytest.mark.parametrize(
    "body",
    [
        {"MaximumRetryAttempts": 3},
        {"MaximumRetryAttempts": -1},
        {"MaximumRetryAttempts": "2"},
        {"MaximumEventAgeInSeconds": 59},
        {"MaximumEventAgeInSeconds": 21601},
        {
            "DestinationConfig": {
                "OnSuccess": {"Destination": "arn:aws:sns:us-east-1:000000000000:topic"}
            }
        },
        {
            "DestinationConfig": {
                "OnFailure": {"Destination": "arn:aws:events:us-east-1:000000000000:bus/x"}
            }
        },
        {"DestinationConfig": {"OnFailure": {"Destination": "kafka://x"}}},
        {"DestinationConfig": {"OnFailure": {"Destination": arn("ev-nothere")}}},
        {"DestinationConfig": {"OnFailure": {"Destination": arn("ev-fifo.fifo")}}},
        {
            "DestinationConfig": {
                "OnFailure": {"Destination": "arn:aws:sqs:eu-west-1:000000000000:ev-x"}
            }
        },
        {"DestinationConfig": {"OnFailure": {"Destination": LAMBDA_ARN + FN}}},
        {"DestinationConfig": {"OnFailure": {"Destination": LAMBDA_ARN + "ev-nothere"}}},
        {"DestinationConfig": {"OnFailure": {"Destination": LAMBDA_ARN + NEXT + ":9"}}},
        {"DestinationConfig": {"OnFailure": "arn"}},
        {"DestinationConfig": "arn"},
        {},
    ],
)
async def test_a_bad_config_is_refused_and_nothing_is_kept(
    client: Aws, body: dict[str, Any], functions_on: None
) -> None:
    await make(client, FN)
    response = await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"
    assert response.json()["message"]
    assert (await lambda_call(client, "GET", CONFIG)).status_code == 404


async def test_a_destination_of_a_function_that_is_not_ours_is_refused(
    client: Aws, functions_on: None
) -> None:
    await make(client, FN)
    body = {
        "DestinationConfig": {
            "OnFailure": {"Destination": "arn:aws:lambda:eu-west-1:000000000000:function:x"}
        }
    }
    response = await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    assert response.status_code == 400


async def test_a_config_for_a_missing_function_is_not_found(
    client: Aws, functions_on: None
) -> None:
    response = await lambda_call(
        client, "PUT", CONFIG, json.dumps({"MaximumRetryAttempts": 0}).encode()
    )
    assert response.status_code == 404
    assert response.headers["x-amzn-errortype"] == "ResourceNotFoundException"


async def test_a_config_for_a_missing_version_or_alias_is_not_found(
    client: Aws, functions_on: None
) -> None:
    await make(client, FN)
    body = json.dumps({"MaximumRetryAttempts": 0}).encode()
    version = await lambda_call(client, "PUT", f"{CONFIG}?Qualifier=7", body)
    alias = await lambda_call(client, "PUT", f"{CONFIG}?Qualifier=nope", body)
    assert version.status_code == 404
    assert alias.status_code == 404


async def test_an_update_or_a_delete_of_a_missing_config_is_not_found(
    client: Aws, functions_on: None
) -> None:
    await make(client, FN)
    body = json.dumps({"MaximumRetryAttempts": 0}).encode()
    update = await lambda_call(client, "POST", CONFIG, body)
    delete = await lambda_call(client, "DELETE", CONFIG)
    assert update.status_code == 404
    assert delete.status_code == 404


# Asynchronous calls: they are queued, and not run by the call itself.


async def test_an_event_call_is_queued_and_not_run(
    client: Aws, cloud: FastAPI, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    response = await lambda_call(client, "POST", INVOKE, b'{"n": 1}', EVENT)
    assert response.status_code == 202
    assert fake.calls == []
    rows = await queued(cloud)
    assert [(row.function_name, row.payload, row.attempts) for row in rows] == [
        (FN, b'{"n": 1}', 0)
    ]


async def test_invoke_async_is_queued_too(
    client: Aws, cloud: FastAPI, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    response = await lambda_call(client, "POST", f"/2014-11-13/functions/{FN}/invoke-async", b"{}")
    assert response.status_code == 202
    assert len(await queued(cloud)) == 1


async def test_an_event_call_without_the_container_service_is_refused(
    client: Aws, functions_on: None
) -> None:
    await make(client, FN)
    set_runtime(None)
    response = await lambda_call(client, "POST", INVOKE, b"{}", EVENT)
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"


async def test_an_event_call_over_one_megabyte_is_refused(
    client: Aws, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    response = await lambda_call(client, "POST", INVOKE, b"x" * (1024 * 1024 + 1), EVENT)
    assert response.status_code == 413
    assert response.headers["x-amzn-errortype"] == "RequestTooLargeException"


async def test_a_full_queue_refuses_the_call(
    client: Aws, cloud: FastAPI, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    use_async_settings(AsyncSettings.model_validate({"functions_async_max_queued": 1}))
    try:
        first = await lambda_call(client, "POST", INVOKE, b"{}", EVENT)
        second = await lambda_call(client, "POST", INVOKE, b"{}", EVENT)
    finally:
        use_async_settings(None)
    assert first.status_code == 202
    assert second.status_code == 429
    assert second.headers["x-amzn-errortype"] == "TooManyRequestsException"


# The worker: a queued call runs once it is due, and then is settled.


async def test_a_call_that_succeeds_is_removed(
    client: Aws, cloud: FastAPI, cloud_settings: Settings, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    await lambda_call(client, "POST", INVOKE, b'{"n": 2}', EVENT)
    assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 1
    assert fake.calls == [(FN, "$LATEST", b'{"n": 2}')]
    assert await queued(cloud) == []


async def test_a_failed_call_is_retried_then_sent_to_the_failure_destination(
    client: Aws,
    aws: Aws,
    cloud: FastAPI,
    cloud_settings: Settings,
    fake: FakeRuntime,
    functions_on: None,
) -> None:
    await make(client, FN)
    await aws.queue("ev-failed")
    failed = Outcome(b'{"errorMessage": "boom"}', "Unhandled")
    fake.answers = [failed, failed, failed]
    body = {
        "MaximumRetryAttempts": 2,
        "DestinationConfig": {"OnFailure": {"Destination": arn("ev-failed")}},
    }
    await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    await lambda_call(client, "POST", INVOKE, b"{}", EVENT)
    start = datetime.now(UTC) + timedelta(seconds=1)
    assert await tick(cloud, cloud_settings, start) == 1
    assert (await queued(cloud))[0].attempts == 1
    assert await tick(cloud, cloud_settings, start) == 0
    assert await tick(cloud, cloud_settings, start + timedelta(seconds=61)) == 1
    assert (await queued(cloud))[0].attempts == 2
    assert await tick(cloud, cloud_settings, start + timedelta(seconds=61 + 120)) == 1
    assert await queued(cloud) == []
    assert len(fake.calls) == 3
    record = json.loads((await delivered(cloud, "ev-failed"))[0])
    assert record["requestContext"]["condition"] == "RetriesExhausted"
    assert record["responseContext"]["functionError"] == "Unhandled"
    assert record["responsePayload"] == {"errorMessage": "boom"}


async def test_a_call_older_than_its_maximum_age_is_not_retried(
    client: Aws,
    aws: Aws,
    cloud: FastAPI,
    cloud_settings: Settings,
    fake: FakeRuntime,
    functions_on: None,
) -> None:
    await make(client, FN)
    await aws.queue("ev-old")
    fake.answers = [Outcome(b"{}", "Unhandled")]
    body = {
        "MaximumEventAgeInSeconds": 60,
        "DestinationConfig": {"OnFailure": {"Destination": arn("ev-old")}},
    }
    await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    await lambda_call(client, "POST", INVOKE, b"{}", EVENT)
    assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=120)) == 1
    assert await queued(cloud) == []
    assert (
        json.loads((await delivered(cloud, "ev-old"))[0])["requestContext"]["condition"]
        == "EventAgeExceeded"
    )


async def test_without_a_failure_destination_the_dead_letter_queue_gets_the_call(
    client: Aws,
    aws: Aws,
    cloud: FastAPI,
    cloud_settings: Settings,
    fake: FakeRuntime,
    functions_on: None,
) -> None:
    await aws.queue("ev-dlq")
    await make(client, FN, DeadLetterConfig={"TargetArn": arn("ev-dlq")})
    fake.answers = [Outcome(b"{}", "Unhandled")]
    await lambda_call(client, "PUT", CONFIG, json.dumps({"MaximumRetryAttempts": 0}).encode())
    await lambda_call(client, "POST", INVOKE, b'{"dead": true}', EVENT)
    assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 1
    assert await delivered(cloud, "ev-dlq") == ['{"dead": true}']


async def test_a_success_calls_the_success_destination_function(
    client: Aws, cloud: FastAPI, cloud_settings: Settings, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    await make(client, NEXT)
    body = {"DestinationConfig": {"OnSuccess": {"Destination": LAMBDA_ARN + NEXT}}}
    await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    await lambda_call(client, "POST", INVOKE, b'{"first": 1}', EVENT)
    now = datetime.now(UTC) + timedelta(seconds=1)
    assert await tick(cloud, cloud_settings, now) == 2
    assert [call[0] for call in fake.calls] == [FN, NEXT]
    record = json.loads(fake.calls[1][2])
    assert record["requestContext"]["condition"] == "Success"
    assert record["requestPayload"] == {"first": 1}


async def test_a_busy_call_waits_and_keeps_its_tries(
    client: Aws, cloud: FastAPI, cloud_settings: Settings, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    fake.answers = [Refused("TooManyRequestsException", "Rate Exceeded.", 429)]
    await lambda_call(client, "POST", INVOKE, b"{}", EVENT)
    now = datetime.now(UTC) + timedelta(seconds=1)
    assert await tick(cloud, cloud_settings, now) == 1
    (row,) = await queued(cloud)
    assert row.attempts == 0
    assert row.run_at > now


async def test_a_container_error_is_one_failed_try(
    client: Aws, cloud: FastAPI, cloud_settings: Settings, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    fake.answers = [ContainerError("The box did not answer.")]
    await lambda_call(client, "POST", INVOKE, b"{}", EVENT)
    assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 1
    (row,) = await queued(cloud)
    assert row.attempts == 1


async def test_a_call_whose_function_is_gone_is_one_failed_try(
    client: Aws, cloud: FastAPI, cloud_settings: Settings, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    await lambda_call(client, "POST", INVOKE, b"{}", EVENT)
    # A delete through the API also removes the waiting calls, so the function goes another way:
    # its row is gone while the call waits, as if it had been removed just before the call ran.
    async with cloud.state.sessions.begin() as session:
        await session.execute(delete(CloudFunction).where(CloudFunction.name == FN))
    assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 1
    assert fake.calls == []
    (row,) = await queued(cloud)
    assert row.attempts == 1


async def test_the_worker_does_nothing_without_the_runtime(
    client: Aws, cloud: FastAPI, cloud_settings: Settings, fake: FakeRuntime, functions_on: None
) -> None:
    await make(client, FN)
    await lambda_call(client, "POST", INVOKE, b"{}", EVENT)
    set_runtime(None)
    assert await tick(cloud, cloud_settings, datetime.now(UTC) + timedelta(seconds=1)) == 0
    assert len(await queued(cloud)) == 1


async def test_the_loop_ends_at_once_when_it_is_stopped(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    stop = asyncio.Event()
    stop.set()
    await asyncio.wait_for(
        worker.run_forever(cloud.state.sessions, cloud_settings, stop), timeout=5
    )


async def test_a_dead_letter_must_be_an_sqs_queue(client: Aws, functions_on: None) -> None:
    response = await lambda_call(
        client,
        "POST",
        "/2015-03-31/functions",
        json.dumps(
            {
                "FunctionName": "ev-bad-dlq",
                "Runtime": "python3.13",
                "Handler": "app.handler",
                "Role": "arn:aws:iam::000000000000:role/run",
                "Code": {"ZipFile": code_zip()},
                "DeadLetterConfig": {"TargetArn": "arn:aws:sns:us-east-1:000000000000:topic"},
            }
        ).encode(),
    )
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"
