"""Cloud Functions 1st gen through the app's HTTP door, over the database: a deploy, a call, a
webhook, a Pub/Sub event, and a refusal for each rule. The runner is the real one; only the
container driver is a fake, and each run is held until the test (or the call that waits) runs it.
Sign-in is the one stubbed part, as in the 2nd gen tests. No container, no network."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any, cast
from urllib.parse import urlparse

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Refused
from app.cloud.compute import google_gen1_handoff as handoff
from app.cloud.compute.google_gen1_runner import Gen1Runner
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_gen1 import GoogleGen1Run
from app.cloud.containers.driver import ContainerDriver, JobResult

from .containers_support import make_tar
from .containers_support import settings as container_settings
from .test_topics_google import app, auth_for, key, wire  # noqa: F401

ARCHIVE = make_tar([("main.py", "file", b"print('hi')")])


class FakeDriver:
    """The container driver of a test. It keeps the jobs it was asked to run, and answers each with
    `result`."""

    def __init__(self, settings: Any, result: JobResult) -> None:
        self.settings = settings
        self.result = result
        self.jobs: list[Any] = []

    async def volume_create(self, name: str, size_mb: int) -> None:
        return None

    async def volume_copy_in(self, volume: str, source: str, dest: str, image: str) -> None:
        return None

    async def run_job(self, spec: Any, timeout_s: int = 300) -> JobResult:
        self.jobs.append(spec)
        return self.result

    async def volume_remove(self, name: str) -> None:
        return None


class Held:
    """The runner's hand-off for the tests. A run waits until it is drained, and a call that waits
    drains it first."""

    def __init__(self, runner: Gen1Runner, driver: FakeDriver) -> None:
        self.runner = runner
        self.driver = driver
        self.waiting: list[str] = []

    def start(self, run_id: str) -> None:
        self.waiting.append(run_id)

    async def drain(self) -> None:
        while self.waiting:
            await self.runner.run(self.waiting.pop(0))

    async def wait(self, run_id: str, seconds: float) -> None:
        await self.drain()


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_FUNCTIONS_ENABLED", "true")
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    monkeypatch.setenv("GOOGLE_FUNCTIONS_RUNTIMES", json.dumps({"python312": "python:3.12-slim"}))


@pytest.fixture
def signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key with the prefix fn- for functions, and the empty prefix for topics, as the `key`
    fixture makes it. Without an authorization header, a sign-in is refused as the server does."""

    async def caller(call: Any, api: str = "cloudfunctions") -> Caller:
        if "authorization" not in call.request.headers:
            raise Refused("UNAUTHENTICATED", "Send an access token as Authorization: Bearer.", 401)
        return Caller(key_id="test", queue_prefix="", group_prefix=None, function_prefix="fn-")

    monkeypatch.setattr(auth, "google_caller", caller)


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """The client of a signed-in caller: every call sends a token, which the stub above reads."""
    transport = httpx.ASGITransport(app=app)
    headers = {"authorization": "Bearer signed-in"}
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", headers=headers
    ) as client:
        yield client


@pytest.fixture
async def box(app: FastAPI, tmp_path: Any) -> AsyncIterator[Held]:
    driver = FakeDriver(
        container_settings(container_files_dir=str(tmp_path)), JobResult(0, "hello", False)
    )
    runner = Gen1Runner(
        app.state.sessions,
        cast(ContainerDriver, driver),
        GoogleFunctionsSettings(google_functions_runtimes={"python312": "python:3.12-slim"}),
    )
    held = Held(runner, driver)
    handoff.set_runner(held)
    yield held
    handoff.set_runner(None)


@pytest.fixture
def region(cloud_settings: Any) -> str:
    return str(cloud_settings.cloud_region)


async def upload(http: httpx.AsyncClient, region: str) -> str:
    made = await http.post(
        f"/v1/projects/p1/locations/{region}/functions:generateUploadUrl", json={}
    )
    assert made.status_code == 200, made.text
    url = made.json()["uploadUrl"]
    sent = await http.put(urlparse(url).path, content=ARCHIVE)
    assert sent.status_code == 200, sent.text
    return url


def body_of(region: str, url: str) -> dict[str, Any]:
    return {
        "name": f"projects/p1/locations/{region}/functions/fn-one",
        "runtime": "python312",
        "entryPoint": "main",
        "httpsTrigger": {},
        "sourceUploadUrl": url,
    }


def pubsub_trigger(
    body: dict[str, Any], resource: str = "projects/p1/topics/topic-one"
) -> dict[str, Any]:
    body.pop("httpsTrigger")
    body["eventTrigger"] = {"eventType": "google.pubsub.topic.publish", "resource": resource}
    return body


async def create(http: httpx.AsyncClient, region: str, body: dict[str, Any]) -> httpx.Response:
    return await http.post(f"/v1/projects/p1/locations/{region}/functions", json=body)


async def get_fn(http: httpx.AsyncClient, region: str, name: str = "fn-one") -> httpx.Response:
    return await http.get(f"/v1/projects/p1/locations/{region}/functions/{name}")


def refusal(response: httpx.Response) -> tuple[int, str]:
    error = response.json()["error"]
    return response.status_code, error["status"]


# Deploy ----------------------------------------------------------------------------------------


async def test_a_deploy_is_a_run_that_makes_the_function_active(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    url = await upload(http, region)
    made = await create(http, region, body_of(region, url))
    assert made.status_code == 200, made.text
    assert made.json()["done"] is False
    assert (await get_fn(http, region)).json()["status"] == "DEPLOYING"
    await box.drain()
    fn = (await get_fn(http, region)).json()
    assert fn["status"] == "ACTIVE"
    assert fn["httpsTrigger"]["url"] == f"https://test/google/functions/gen1/p1/{region}/fn-one"
    op_id = made.json()["name"].rsplit("/", 1)[1]
    # The Host names Cloud Functions: the operations of our region are Secret Manager's too.
    done = await http.get(
        f"/v1/projects/p1/locations/{region}/operations/{op_id}",
        headers={"host": "cloudfunctions.localhost"},
    )
    assert done.json()["done"] is True


async def test_a_patch_deploys_again_and_a_busy_function_is_refused(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    url = await upload(http, region)
    await create(http, region, body_of(region, url))
    busy = await http.patch(
        f"/v1/projects/p1/locations/{region}/functions/fn-one", json={"description": "x"}
    )
    assert refusal(busy) == (400, "FAILED_PRECONDITION")
    await box.drain()
    changed = await http.patch(
        f"/v1/projects/p1/locations/{region}/functions/fn-one", json={"availableMemoryMb": 512}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["metadata"]["type"] == "UPDATE_FUNCTION"
    await box.drain()
    assert (await get_fn(http, region)).json()["availableMemoryMb"] == 512


async def test_a_delete_ends_at_once_and_the_function_is_gone(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    url = await upload(http, region)
    await create(http, region, body_of(region, url))
    await box.drain()
    deleted = await http.delete(f"/v1/projects/p1/locations/{region}/functions/fn-one")
    assert deleted.json()["done"] is True
    assert (await get_fn(http, region)).status_code == 404


async def test_a_deploy_that_the_runner_cannot_start_leaves_no_function(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None
) -> None:
    url = await upload(http, region)
    assert refusal(await create(http, region, body_of(region, url))) == (400, "FAILED_PRECONDITION")
    assert (await get_fn(http, region)).status_code == 404


async def test_functions_off_refuses_a_deploy(
    http: httpx.AsyncClient, region: str, signed_in: None
) -> None:
    # Off, the archive is not taken either, so the deploy is refused without an upload.
    body = body_of(region, "http://test/unused")
    assert refusal(await create(http, region, body)) == (400, "FAILED_PRECONDITION")


# Create refusals -------------------------------------------------------------------------------


def both_triggers(body: dict[str, Any]) -> None:
    body["eventTrigger"] = {
        "eventType": "google.pubsub.topic.publish",
        "resource": "projects/p1/topics/topic-one",
    }


def no_trigger(body: dict[str, Any]) -> None:
    body.pop("httpsTrigger")


def other_event(body: dict[str, Any]) -> None:
    pubsub_trigger(body)
    body["eventTrigger"]["eventType"] = "google.storage.object.finalize"


def bad_topic(body: dict[str, Any]) -> None:
    pubsub_trigger(body, resource="topic-one")


def retried(body: dict[str, Any]) -> None:
    pubsub_trigger(body)
    body["eventTrigger"]["failurePolicy"] = {"retry": {}}


def other_runtime(body: dict[str, Any]) -> None:
    body["runtime"] = "go121"


def too_big(body: dict[str, Any]) -> None:
    body["availableMemoryMb"] = 300


@pytest.mark.parametrize(
    ("edit", "status", "code"),
    [
        (both_triggers, 400, "INVALID_ARGUMENT"),
        (no_trigger, 400, "INVALID_ARGUMENT"),
        (other_event, 501, "UNIMPLEMENTED"),
        (bad_topic, 400, "INVALID_ARGUMENT"),
        (retried, 501, "UNIMPLEMENTED"),
        (other_runtime, 501, "UNIMPLEMENTED"),
        (too_big, 400, "INVALID_ARGUMENT"),
    ],
)
async def test_a_refused_create_leaves_no_function(
    http: httpx.AsyncClient,
    region: str,
    on: None,
    signed_in: None,
    box: Held,
    edit: Callable[[dict[str, Any]], None],
    status: int,
    code: str,
) -> None:
    url = await upload(http, region)
    body = body_of(region, url)
    edit(body)
    assert refusal(await create(http, region, body)) == (status, code)
    assert (await get_fn(http, region)).status_code == 404


async def test_a_pubsub_trigger_is_kept_with_its_topic(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    url = await upload(http, region)
    await create(http, region, pubsub_trigger(body_of(region, url)))
    await box.drain()
    fn = (await get_fn(http, region)).json()
    assert fn["eventTrigger"]["resource"] == "projects/p1/topics/topic-one"
    assert "httpsTrigger" not in fn


# Calls -----------------------------------------------------------------------------------------


async def deployed(http: httpx.AsyncClient, region: str, box: Held, **extra: Any) -> None:
    url = await upload(http, region)
    body = body_of(region, url)
    body.update(extra)
    assert (await create(http, region, body)).status_code == 200
    await box.drain()


async def test_a_call_answers_with_the_output_of_its_box(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deployed(http, region, box)
    answer = await http.post(
        f"/v1/projects/p1/locations/{region}/functions/fn-one:call", json={"data": "hi"}
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["result"] == "hello"
    assert box.driver.jobs[-1].env["FUNCTION_INPUT"] == "hi"


async def test_a_call_whose_box_fails_answers_with_its_error(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deployed(http, region, box)
    box.driver.result = JobResult(1, "boom", False)
    answer = await http.post(
        f"/v1/projects/p1/locations/{region}/functions/fn-one:call", json={"data": ""}
    )
    assert answer.json()["error"] == "The function exited with code 1."


async def test_a_call_past_its_time_limit_answers_with_a_timeout(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deployed(http, region, box)
    box.driver.result = JobResult(None, "", True)
    answer = await http.post(f"/v1/projects/p1/locations/{region}/functions/fn-one:call", json={})
    assert answer.json()["error"] == "The function ran past its time limit."


async def test_a_call_to_a_function_not_yet_active_is_refused(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    url = await upload(http, region)
    await create(http, region, body_of(region, url))
    answer = await http.post(
        f"/v1/projects/p1/locations/{region}/functions/fn-one:call", json={"data": ""}
    )
    assert refusal(answer) == (400, "FAILED_PRECONDITION")


async def test_a_call_with_context_is_refused_with_a_sentence(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deployed(http, region, box)
    answer = await http.post(
        f"/v1/projects/p1/locations/{region}/functions/fn-one:call",
        json={"data": "", "context": {}},
    )
    assert refusal(answer) == (501, "UNIMPLEMENTED")


async def test_a_call_whose_data_is_not_text_is_refused(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deployed(http, region, box)
    answer = await http.post(
        f"/v1/projects/p1/locations/{region}/functions/fn-one:call", json={"data": 3}
    )
    assert refusal(answer) == (400, "INVALID_ARGUMENT")


async def test_a_call_over_the_input_limit_is_refused(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deployed(http, region, box)
    answer = await http.post(
        f"/v1/projects/p1/locations/{region}/functions/fn-one:call",
        json={"data": "x" * (32 * 1024 + 1)},
    )
    assert refusal(answer) == (400, "INVALID_ARGUMENT")


async def test_a_call_to_an_unknown_function_is_not_found(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    answer = await http.post(
        f"/v1/projects/p1/locations/{region}/functions/fn-zero:call", json={"data": ""}
    )
    assert answer.status_code == 404


# Webhooks --------------------------------------------------------------------------------------


async def test_a_webhook_answers_with_the_output_of_its_box(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deployed(http, region, box)
    reply = await http.get(f"/google/functions/gen1/p1/{region}/fn-one", params={"x": "1"})
    assert reply.status_code == 200
    assert reply.text == "hello"
    sent = json.loads(box.driver.jobs[-1].env["FUNCTION_INPUT"])
    assert sent["method"] == "GET" and sent["query"] == "x=1"


async def test_a_secure_always_webhook_needs_a_token(
    app: FastAPI, http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    url = await upload(http, region)
    body = body_of(region, url)
    body["httpsTrigger"] = {"securityLevel": "SECURE_ALWAYS"}
    await create(http, region, body)
    await box.drain()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as anonymous:
        refused_reply = await anonymous.get(f"/google/functions/gen1/p1/{region}/fn-one")
    assert refusal(refused_reply) == (401, "UNAUTHENTICATED")
    signed = await http.get(
        f"/google/functions/gen1/p1/{region}/fn-one", headers={"authorization": "Bearer t"}
    )
    assert signed.text == "hello"


async def test_a_webhook_to_an_event_function_is_not_found(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    url = await upload(http, region)
    await create(http, region, pubsub_trigger(body_of(region, url)))
    await box.drain()
    assert (await http.get(f"/google/functions/gen1/p1/{region}/fn-one")).status_code == 404


async def test_a_webhook_to_an_unknown_function_is_not_found(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    assert (await http.get(f"/google/functions/gen1/p1/{region}/fn-zero")).status_code == 404


async def test_a_webhook_whose_box_fails_is_a_server_error(
    http: httpx.AsyncClient, region: str, on: None, signed_in: None, box: Held
) -> None:
    await deployed(http, region, box)
    box.driver.result = JobResult(2, "", False)
    reply = await http.get(f"/google/functions/gen1/p1/{region}/fn-one")
    assert reply.status_code == 500
    assert reply.text == "The function exited with code 2."


# Pub/Sub events ---------------------------------------------------------------------------------


async def test_a_publish_runs_the_function_that_listens(
    http: httpx.AsyncClient,
    region: str,
    app: FastAPI,
    key: dict[str, Any],
    on: None,
    signed_in: None,
    box: Held,
) -> None:
    url = await upload(http, region)
    await create(http, region, pubsub_trigger(body_of(region, url)))
    await box.drain()
    made = await http.put("/v1/projects/p1/topics/topic-one", headers=auth_for(key), json={})
    assert made.status_code == 200, made.text
    published = await http.post(
        "/v1/projects/p1/topics/topic-one:publish",
        headers=auth_for(key),
        json={"messages": [{"data": wire(b"hi")}]},
    )
    assert published.status_code == 200, published.text
    await box.drain()
    async with app.state.sessions.begin() as session:
        rows = (
            await session.scalars(select(GoogleGen1Run).where(GoogleGen1Run.kind == "event"))
        ).all()
    assert [row.status for row in rows] == ["SUCCESS"]
    assert json.loads(rows[0].data)["data"]["data"] == wire(b"hi")


async def test_a_publish_is_refused_when_the_runner_is_off(
    http: httpx.AsyncClient,
    region: str,
    app: FastAPI,
    key: dict[str, Any],
    on: None,
    signed_in: None,
    box: Held,
) -> None:
    url = await upload(http, region)
    await create(http, region, pubsub_trigger(body_of(region, url)))
    await box.drain()
    await http.put("/v1/projects/p1/topics/topic-one", headers=auth_for(key), json={})
    handoff.set_runner(None)
    published = await http.post(
        "/v1/projects/p1/topics/topic-one:publish",
        headers=auth_for(key),
        json={"messages": [{"data": wire(b"hi")}]},
    )
    assert published.status_code == 400
    assert "container service" in published.text
