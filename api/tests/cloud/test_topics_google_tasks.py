"""Cloud Tasks through the app's routes: buffer, the queue's HTTP target, and its read-back.
Keys are made in the test, and no push is sent: the sender is not run here.
"""

import base64
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI

from app import config
from app.cloud import keys
from app.cloud.server import create_app
from tests.reset import empty_tables

TASKS = "https://cloudtasks.googleapis.com/"
PARENT = "/v2/projects/p1/locations/us-east-1/queues"
QUEUE = "projects/p1/locations/us-east-1/queues"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def self_signed(file: dict[str, Any], audience: str) -> str:
    private = serialization.load_pem_private_key(file["private_key"].encode(), None)
    email = file["client_email"]
    head = {"alg": "RS256", "kid": file["private_key_id"], "typ": "JWT"}
    when = int(datetime.now(UTC).timestamp())
    claims = {"iss": email, "sub": email, "aud": audience, "iat": when, "exp": when + 600}
    data = ".".join(_b64(json.dumps(part).encode()) for part in (head, claims))
    assert isinstance(private, rsa.RSAPrivateKey)
    signature = private.sign(data.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{data}.{_b64(signature)}"


def auth() -> dict[str, str]:
    return {"authorization": f"Bearer {TOKEN[0]}"}


TOKEN: list[str] = []


@pytest.fixture
async def app(tables: None, cloud_settings: config.Settings) -> AsyncIterator[FastAPI]:
    built = create_app(cloud_settings)
    async with built.state.sessions.begin() as session:
        await empty_tables(session)
    yield built


@pytest.fixture
async def http(app: FastAPI, cloud_settings: config.Settings) -> AsyncIterator[httpx.AsyncClient]:
    async with app.state.sessions.begin() as session:
        file = json.loads(await keys.make_google(session, cloud_settings, "", queues=""))
    TOKEN[:] = [self_signed(file, TASKS)]
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def make_queue(http: httpx.AsyncClient, name: str, **extra: Any) -> httpx.Response:
    return await http.post(PARENT, headers=auth(), json={"name": f"{QUEUE}/{name}", **extra})


def target(**parts: Any) -> dict[str, Any]:
    return {"httpTarget": parts}


def wire(data: bytes) -> str:
    return base64.b64encode(data).decode()


# Buffer --------------------------------------------------------------------------------------


async def test_buffer_needs_a_queue_target(http: httpx.AsyncClient) -> None:
    await make_queue(http, "plain")
    body = {"body": {"data": wire(b"x")}}
    sent = await http.post(f"{PARENT}/plain/tasks:buffer", headers=auth(), json=body)
    assert sent.status_code == 400
    assert sent.json()["error"]["status"] == "FAILED_PRECONDITION"


async def test_buffer_uses_the_queue_target_and_the_body(http: httpx.AsyncClient) -> None:
    made = await make_queue(
        http,
        "lane",
        **target(
            httpMethod="PUT",
            headerOverrides=[{"header": {"key": "X-Lane", "value": "a"}}],
            uriOverride={
                "scheme": "HTTPS",
                "host": "worker.example.test",
                "pathOverride": {"path": "/jobs"},
                "uriOverrideEnforceMode": "ALWAYS",
            },
        ),
    )
    assert made.status_code == 200, made.text
    body = {"body": {"contentType": "text/plain", "data": wire(b"hello")}}
    sent = await http.post(f"{PARENT}/lane/tasks:buffer", headers=auth(), json=body)
    assert sent.status_code == 200, sent.text
    task = sent.json()["task"]
    assert task["name"].startswith(f"{QUEUE}/lane/tasks/")
    request = task["httpRequest"]
    assert request["url"] == "https://worker.example.test/jobs"
    assert request["httpMethod"] == "PUT"
    assert request["headers"]["Content-Type"] == "text/plain"
    assert request["headers"]["X-Lane"] == "a"


async def test_buffer_takes_the_task_id_from_the_path(http: httpx.AsyncClient) -> None:
    await make_queue(http, "named", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    sent = await http.post(
        f"{PARENT}/named/tasks/buf-1:buffer", headers=auth(), json={"body": {"data": ""}}
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["task"]["name"] == f"{QUEUE}/named/tasks/buf-1"


async def test_buffer_extensions_are_not_built(http: httpx.AsyncClient) -> None:
    await make_queue(http, "ext", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    body = {"body": {"data": "", "extensions": [{"@type": "x"}]}}
    sent = await http.post(f"{PARENT}/ext/tasks:buffer", headers=auth(), json=body)
    assert sent.status_code == 501
    assert sent.json()["error"]["status"] == "UNIMPLEMENTED"


async def test_buffer_body_must_be_an_object(http: httpx.AsyncClient) -> None:
    await make_queue(http, "shape", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    sent = await http.post(f"{PARENT}/shape/tasks:buffer", headers=auth(), json={"body": "x"})
    assert sent.status_code == 400


# Queue target --------------------------------------------------------------------------------


async def test_the_uri_override_of_a_task_without_url(http: httpx.AsyncClient) -> None:
    """IF_NOT_EXISTS keeps the task's own URL, and fills in the one a task without a URL lacks."""
    override = {
        "scheme": "HTTPS",
        "host": "w.example.test",
        "pathOverride": {"path": "/fallback"},
        "uriOverrideEnforceMode": "IF_NOT_EXISTS",
    }
    await make_queue(http, "fill", **target(uriOverride=override))
    own = {"task": {"httpRequest": {"url": "https://own.example.test/x"}}}
    kept = await http.post(f"{PARENT}/fill/tasks", headers=auth(), json=own)
    assert kept.json()["httpRequest"]["url"] == "https://own.example.test/x"
    empty = await http.post(f"{PARENT}/fill/tasks", headers=auth(), json={"task": {}})
    assert empty.status_code == 200, empty.text
    assert empty.json()["httpRequest"]["url"] == "https://w.example.test/fallback"


async def test_a_task_without_url_needs_the_queue_target(http: httpx.AsyncClient) -> None:
    await make_queue(http, "bare")
    sent = await http.post(f"{PARENT}/bare/tasks", headers=auth(), json={"task": {}})
    assert sent.status_code == 400
    assert "httpRequest" in sent.json()["error"]["message"]


async def test_a_queue_target_overrides_the_task_method_and_header(http: httpx.AsyncClient) -> None:
    override = {"scheme": "HTTPS", "host": "w.example.test", "uriOverrideEnforceMode": "ALWAYS"}
    await make_queue(
        http,
        "wins",
        **target(
            httpMethod="DELETE",
            headerOverrides=[{"header": {"key": "x-lane", "value": "queue"}}],
            uriOverride=override,
        ),
    )
    task = {
        "task": {
            "httpRequest": {
                "url": "https://own.example.test/x",
                "httpMethod": "POST",
                "headers": {"X-Lane": "task", "X-Keep": "1"},
            }
        }
    }
    sent = await http.post(f"{PARENT}/wins/tasks", headers=auth(), json=task)
    assert sent.status_code == 200, sent.text
    request = sent.json()["httpRequest"]
    assert request["httpMethod"] == "DELETE"
    assert request["url"] == "https://w.example.test/x"
    assert request["headers"]["x-lane"] == "queue"
    assert "X-Lane" not in request["headers"]
    assert request["headers"]["X-Keep"] == "1"


async def test_a_queue_target_takes_the_enum_numbers_the_clients_send(
    http: httpx.AsyncClient,
) -> None:
    # The official Python client sends an enum as its number: 2 is HTTPS, and 2 is ALWAYS.
    override = {"scheme": 2, "host": "w.example.test", "port": "8443", "uriOverrideEnforceMode": 2}
    made = await make_queue(http, "numbers", **target(uriOverride=override))
    assert made.status_code == 200, made.text
    read = made.json()["httpTarget"]["uriOverride"]
    assert read["scheme"] == "HTTPS"
    assert read["port"] == 8443
    assert read["uriOverrideEnforceMode"] == "ALWAYS"


async def test_a_queue_enum_number_out_of_range_is_refused(http: httpx.AsyncClient) -> None:
    refused = await make_queue(http, "badenum", **target(uriOverride={"scheme": 9}))
    assert refused.status_code == 400, refused.text


async def test_the_queue_target_is_read_back(http: httpx.AsyncClient) -> None:
    override = {"scheme": "HTTPS", "host": "w.test", "port": 8443, "pathOverride": {"path": "/p"}}
    made = await make_queue(
        http,
        "back",
        rateLimits={"maxDispatchesPerSecond": 20, "maxConcurrentDispatches": 5},
        **target(uriOverride=override, oidcToken={"serviceAccountEmail": "s@x.test"}),
    )
    got = made.json()
    assert got["httpTarget"]["uriOverride"]["host"] == "w.test"
    assert got["httpTarget"]["uriOverride"]["port"] == 8443
    assert got["httpTarget"]["oidcToken"]["serviceAccountEmail"] == "s@x.test"
    assert got["rateLimits"]["maxBurstSize"] >= 1


async def test_a_mask_cannot_clear_the_queue_target(http: httpx.AsyncClient) -> None:
    await make_queue(http, "keep", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    sent = await http.patch(f"{PARENT}/keep?updateMask=httpTarget", headers=auth(), json={})
    assert sent.status_code == 400


@pytest.mark.parametrize(
    "parts",
    [
        {"oauthToken": {"serviceAccountEmail": "s@x.test"}},
        {"uriOverride": {"scheme": "FTP", "host": "w.test"}},
        {"uriOverride": {"scheme": "HTTPS", "host": "w.test", "pathOverride": {"path": "p"}}},
        {
            "uriOverride": {
                "scheme": "HTTPS",
                "host": "w.test",
                "uriOverrideEnforceMode": "SOMETIMES",
            }
        },
        {"headerOverrides": [{"header": {"key": "X-Google-Secret", "value": "1"}}]},
        {"headerOverrides": "not a list"},
    ],
)
async def test_a_bad_queue_target_is_refused(
    http: httpx.AsyncClient, parts: dict[str, Any]
) -> None:
    made = await make_queue(http, "bad", **target(**parts))
    assert made.status_code in (400, 501), made.text


# Queues --------------------------------------------------------------------------------------


async def test_a_queue_is_made_and_read_back(http: httpx.AsyncClient) -> None:
    made = await make_queue(
        http, "q1", rateLimits={"maxDispatchesPerSecond": 10, "maxConcurrentDispatches": 7}
    )
    assert made.status_code == 200, made.text
    got = await http.get(f"{PARENT}/q1", headers=auth())
    assert got.status_code == 200, got.text
    assert got.json()["name"] == f"{QUEUE}/q1"
    assert got.json()["state"] == "RUNNING"
    assert got.json()["rateLimits"]["maxDispatchesPerSecond"] == 10
    assert got.json()["rateLimits"]["maxConcurrentDispatches"] == 7


async def test_a_queue_name_must_be_in_this_parent(http: httpx.AsyncClient) -> None:
    sent = await http.post(
        PARENT, headers=auth(), json={"name": "projects/p2/locations/us-east-1/queues/q"}
    )
    assert sent.status_code == 400


async def test_a_queue_that_exists_is_not_made_again(http: httpx.AsyncClient) -> None:
    await make_queue(http, "dup")
    again = await make_queue(http, "dup")
    assert again.status_code == 409
    assert again.json()["error"]["status"] == "ALREADY_EXISTS"


async def test_a_queue_refuses_the_fields_not_built(http: httpx.AsyncClient) -> None:
    logs = await make_queue(http, "logs", stackdriverLoggingConfig={"samplingRatio": 1})
    assert logs.status_code == 501
    engine = await make_queue(http, "engine", appEngineRoutingOverride={"service": "x"})
    assert engine.status_code == 501


@pytest.mark.parametrize(
    "rate",
    [
        {"maxDispatchesPerSecond": 0},
        {"maxDispatchesPerSecond": 501},
        {"maxDispatchesPerSecond": True},
        {"maxDispatchesPerSecond": "5"},
        {"maxConcurrentDispatches": -1},
        {"maxConcurrentDispatches": 5001},
    ],
)
async def test_a_queue_rate_out_of_range_is_refused(
    http: httpx.AsyncClient, rate: dict[str, Any]
) -> None:
    sent = await make_queue(http, "rate", rateLimits=rate)
    assert sent.status_code == 400, sent.text


async def test_a_queue_retry_settings_are_read_back(http: httpx.AsyncClient) -> None:
    made = await make_queue(
        http,
        "retry",
        retryConfig={
            "maxAttempts": 3,
            "maxRetryDuration": "600s",
            "minBackoff": "2s",
            "maxBackoff": "30s",
            "maxDoublings": 4,
        },
    )
    assert made.status_code == 200, made.text
    # Cloud Tasks writes each duration as a string, such as 600s, and a count as a number.
    assert made.json()["retryConfig"] == {
        "maxAttempts": 3,
        "maxRetryDuration": "600s",
        "minBackoff": "2s",
        "maxBackoff": "30s",
        "maxDoublings": 4,
    }


@pytest.mark.parametrize(
    "retry",
    [
        {"maxAttempts": "3"},
        {"maxAttempts": -2},
        {"maxRetryDuration": "1y"},
        {"maxRetryDuration": "3000000s"},
        {"minBackoff": "0s"},
        {"maxBackoff": "2h"},
        {"maxDoublings": 101},
    ],
)
async def test_a_queue_retry_out_of_range_is_refused(
    http: httpx.AsyncClient, retry: dict[str, Any]
) -> None:
    sent = await make_queue(http, "retry-bad", retryConfig=retry)
    assert sent.status_code == 400, sent.text


async def test_a_missing_queue_is_not_found(http: httpx.AsyncClient) -> None:
    sent = await http.get(f"{PARENT}/none", headers=auth())
    assert sent.status_code == 404
    assert sent.json()["error"]["status"] == "NOT_FOUND"


async def test_queues_are_listed_in_name_order_and_paged(http: httpx.AsyncClient) -> None:
    for name in ("a3", "a1", "a2"):
        await make_queue(http, name)
    first = await http.get(f"{PARENT}?pageSize=2", headers=auth())
    assert [each["name"] for each in first.json()["queues"]] == [f"{QUEUE}/a1", f"{QUEUE}/a2"]
    token = first.json()["nextPageToken"]
    second = await http.get(f"{PARENT}?pageSize=2&pageToken={token}", headers=auth())
    assert [each["name"] for each in second.json()["queues"]] == [f"{QUEUE}/a3"]
    assert "nextPageToken" not in second.json()


async def test_queue_filters_are_not_built(http: httpx.AsyncClient) -> None:
    await make_queue(http, "filtered")
    sent = await http.get(f"{PARENT}?filter=state%3DPAUSED", headers=auth())
    assert sent.status_code == 501


async def test_a_patch_creates_the_queue_when_it_is_missing(http: httpx.AsyncClient) -> None:
    body = {"rateLimits": {"maxDispatchesPerSecond": 3}}
    sent = await http.patch(f"{PARENT}/made?updateMask=rateLimits", headers=auth(), json=body)
    assert sent.status_code == 200, sent.text
    assert sent.json()["rateLimits"]["maxDispatchesPerSecond"] == 3
    assert (await http.get(f"{PARENT}/made", headers=auth())).status_code == 200


async def test_a_patch_changes_only_the_masked_fields(http: httpx.AsyncClient) -> None:
    await make_queue(http, "pq", rateLimits={"maxDispatchesPerSecond": 10})
    body = {"retryConfig": {"maxAttempts": 5}, "rateLimits": {"maxDispatchesPerSecond": 2}}
    sent = await http.patch(f"{PARENT}/pq?updateMask=retryConfig", headers=auth(), json=body)
    assert sent.status_code == 200, sent.text
    assert sent.json()["retryConfig"]["maxAttempts"] == 5
    assert sent.json()["rateLimits"]["maxDispatchesPerSecond"] == 10


async def test_a_patch_without_a_mask_changes_every_field_sent(http: httpx.AsyncClient) -> None:
    await make_queue(http, "pall", rateLimits={"maxDispatchesPerSecond": 10})
    body = {"rateLimits": {"maxDispatchesPerSecond": 2}}
    sent = await http.patch(f"{PARENT}/pall", headers=auth(), json=body)
    assert sent.status_code == 200, sent.text
    assert sent.json()["rateLimits"]["maxDispatchesPerSecond"] == 2


@pytest.mark.parametrize(
    ("mask", "body"),
    [
        ("state", {}),
        ("name", {}),
        ("httpTarget", {}),
        ("rateLimits", {"name": f"{QUEUE}/other"}),
    ],
)
async def test_a_patch_mask_or_name_that_cannot_change_is_refused(
    http: httpx.AsyncClient, mask: str, body: dict[str, Any]
) -> None:
    await make_queue(http, "locked", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    sent = await http.patch(f"{PARENT}/locked?updateMask={mask}", headers=auth(), json=body)
    assert sent.status_code == 400, sent.text


async def test_a_queue_is_deleted(http: httpx.AsyncClient) -> None:
    await make_queue(http, "gone")
    sent = await http.delete(f"{PARENT}/gone", headers=auth())
    assert sent.status_code == 200, sent.text
    assert (await http.get(f"{PARENT}/gone", headers=auth())).status_code == 404
    again = await http.delete(f"{PARENT}/gone", headers=auth())
    assert again.status_code == 404


async def test_a_queue_pauses_and_resumes(http: httpx.AsyncClient) -> None:
    await make_queue(http, "pz")
    paused = await http.post(f"{PARENT}/pz:pause", headers=auth(), json={})
    assert paused.status_code == 200, paused.text
    assert paused.json()["state"] == "PAUSED"
    resumed = await http.post(f"{PARENT}/pz:resume", headers=auth(), json={})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["state"] == "RUNNING"


async def test_purge_removes_the_tasks_made_before_it(http: httpx.AsyncClient) -> None:
    """As Cloud Tasks' purge: every task created before the call goes, even one scheduled later.
    A task made after the call stays."""
    await make_queue(http, "pg", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    later = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    ahead = {"task": {"name": f"{QUEUE}/pg/tasks/later", "scheduleTime": later}}
    await http.post(f"{PARENT}/pg/tasks", headers=auth(), json=ahead)
    purged = await http.post(f"{PARENT}/pg:purge", headers=auth(), json={})
    assert purged.status_code == 200, purged.text
    listed = await http.get(f"{PARENT}/pg/tasks", headers=auth())
    assert listed.json() == {"tasks": []}
    after = {"task": {"name": f"{QUEUE}/pg/tasks/new"}}
    await http.post(f"{PARENT}/pg/tasks", headers=auth(), json=after)
    listed = await http.get(f"{PARENT}/pg/tasks", headers=auth())
    assert [each["name"] for each in listed.json()["tasks"]] == [f"{QUEUE}/pg/tasks/new"]


# Tasks ---------------------------------------------------------------------------------------


async def test_a_task_name_must_be_a_task_of_this_queue(http: httpx.AsyncClient) -> None:
    await make_queue(http, "tq")
    other = {"task": {"name": f"{QUEUE}/other/tasks/t", "httpRequest": {"url": "https://w.test"}}}
    assert (await http.post(f"{PARENT}/tq/tasks", headers=auth(), json=other)).status_code == 400
    bad_id = {"task": {"name": f"{QUEUE}/tq/tasks/bad.name", "httpRequest": {"url": "https://w"}}}
    assert (await http.post(f"{PARENT}/tq/tasks", headers=auth(), json=bad_id)).status_code == 400


async def test_a_task_needs_a_task_object(http: httpx.AsyncClient) -> None:
    await make_queue(http, "tn")
    sent = await http.post(f"{PARENT}/tn/tasks", headers=auth(), json={"task": "x"})
    assert sent.status_code == 400


async def test_a_task_that_exists_is_not_made_again(http: httpx.AsyncClient) -> None:
    await make_queue(http, "td")
    task = {"task": {"name": f"{QUEUE}/td/tasks/t1", "httpRequest": {"url": "https://w.test"}}}
    first = await http.post(f"{PARENT}/td/tasks", headers=auth(), json=task)
    assert first.status_code == 200, first.text
    again = await http.post(f"{PARENT}/td/tasks", headers=auth(), json=task)
    assert again.status_code == 409


async def test_a_task_is_scheduled_at_most_30_days_ahead(http: httpx.AsyncClient) -> None:
    await make_queue(http, "far", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    too_far = (datetime.now(UTC) + timedelta(days=31)).isoformat()
    sent = await http.post(
        f"{PARENT}/far/tasks", headers=auth(), json={"task": {"scheduleTime": too_far}}
    )
    assert sent.status_code == 400, sent.text


@pytest.mark.parametrize(("deadline", "status"), [("5s", 400), ("20s", 200)])
async def test_a_task_dispatch_deadline_is_checked(
    http: httpx.AsyncClient, deadline: str, status: int
) -> None:
    await make_queue(http, "dl", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    task = {"task": {"dispatchDeadline": deadline}}
    sent = await http.post(f"{PARENT}/dl/tasks", headers=auth(), json=task)
    assert sent.status_code == status, sent.text


async def test_an_app_engine_task_is_not_built(http: httpx.AsyncClient) -> None:
    await make_queue(http, "ae", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    task = {"task": {"appEngineHttpRequest": {"relativeUri": "/x"}}}
    sent = await http.post(f"{PARENT}/ae/tasks", headers=auth(), json=task)
    assert sent.status_code == 501, sent.text


async def test_a_task_is_read_run_listed_and_deleted(http: httpx.AsyncClient) -> None:
    await make_queue(http, "tr", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    task = {"task": {"name": f"{QUEUE}/tr/tasks/t1", "httpRequest": {"body": wire(b"hi")}}}
    made = await http.post(f"{PARENT}/tr/tasks", headers=auth(), json=task)
    assert made.status_code == 200, made.text
    got = await http.get(f"{PARENT}/tr/tasks/t1", headers=auth())
    assert got.json()["name"] == f"{QUEUE}/tr/tasks/t1"
    assert got.json()["view"] == "BASIC"
    assert "body" not in got.json()["httpRequest"]
    full = await http.get(f"{PARENT}/tr/tasks/t1?responseView=FULL", headers=auth())
    assert full.json()["httpRequest"]["body"] == wire(b"hi")
    listed = await http.get(f"{PARENT}/tr/tasks?responseView=FULL", headers=auth())
    assert listed.json()["tasks"][0]["httpRequest"]["body"] == wire(b"hi")
    ran = await http.post(f"{PARENT}/tr/tasks/t1:run", headers=auth(), json={})
    assert ran.status_code == 200, ran.text
    assert ran.json()["name"] == f"{QUEUE}/tr/tasks/t1"
    gone = await http.delete(f"{PARENT}/tr/tasks/t1", headers=auth())
    assert gone.status_code == 200, gone.text
    assert (await http.get(f"{PARENT}/tr/tasks/t1", headers=auth())).status_code == 404
    assert (await http.delete(f"{PARENT}/tr/tasks/t1", headers=auth())).status_code == 404
    assert (
        await http.post(f"{PARENT}/tr/tasks/t1:run", headers=auth(), json={})
    ).status_code == 404


async def test_a_task_list_is_paged_by_name(http: httpx.AsyncClient) -> None:
    await make_queue(http, "tp", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    for name in ("b", "a", "c"):
        await http.post(
            f"{PARENT}/tp/tasks",
            headers=auth(),
            json={"task": {"name": f"{QUEUE}/tp/tasks/{name}"}},
        )
    first = await http.get(f"{PARENT}/tp/tasks?pageSize=2", headers=auth())
    assert [each["name"] for each in first.json()["tasks"]] == [
        f"{QUEUE}/tp/tasks/a",
        f"{QUEUE}/tp/tasks/b",
    ]
    token = first.json()["nextPageToken"]
    second = await http.get(f"{PARENT}/tp/tasks?pageSize=2&pageToken={token}", headers=auth())
    assert [each["name"] for each in second.json()["tasks"]] == [f"{QUEUE}/tp/tasks/c"]


async def test_a_batch_makes_every_task_or_none(http: httpx.AsyncClient) -> None:
    await make_queue(http, "bc", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    names = [f"{QUEUE}/bc/tasks/b1", f"{QUEUE}/bc/tasks/b2"]
    ok = {"requests": [{"task": {"name": name}} for name in names]}
    sent = await http.post(f"{PARENT}/bc/tasks:batchCreate", headers=auth(), json=ok)
    assert sent.status_code == 200, sent.text
    assert sent.json()["done"] is True
    # The official client reads the answer as this message, so its type is named.
    assert sent.json()["response"]["@type"] == (
        "type.googleapis.com/google.cloud.tasks.v2.BatchCreateTasksResponse"
    )
    assert [each["name"] for each in sent.json()["response"]["tasks"]] == names
    refused = {
        "requests": [
            {"task": {"name": f"{QUEUE}/bc/tasks/b3"}},
            {"task": {"appEngineHttpRequest": {}}},
        ]
    }
    assert (
        await http.post(f"{PARENT}/bc/tasks:batchCreate", headers=auth(), json=refused)
    ).status_code == 501
    listed = await http.get(f"{PARENT}/bc/tasks", headers=auth())
    assert [each["name"] for each in listed.json()["tasks"]] == names


@pytest.mark.parametrize(
    "requests",
    [[], [{"task": {}}] * 101, ["not an object"]],
)
async def test_a_batch_create_needs_from_1_to_100_object_requests(
    http: httpx.AsyncClient, requests: list[Any]
) -> None:
    await make_queue(http, "bl", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    sent = await http.post(
        f"{PARENT}/bl/tasks:batchCreate", headers=auth(), json={"requests": requests}
    )
    assert sent.status_code == 400, sent.text


async def test_a_batch_delete_removes_the_named_tasks(http: httpx.AsyncClient) -> None:
    await make_queue(http, "bd", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    for name in ("t1", "t2"):
        await http.post(
            f"{PARENT}/bd/tasks",
            headers=auth(),
            json={"task": {"name": f"{QUEUE}/bd/tasks/{name}"}},
        )
    names = [f"{QUEUE}/bd/tasks/t1", f"{QUEUE}/bd/tasks/none"]
    sent = await http.post(f"{PARENT}/bd/tasks:batchDelete", headers=auth(), json={"names": names})
    assert sent.status_code == 200, sent.text
    assert sent.json()["done"] is True
    listed = await http.get(f"{PARENT}/bd/tasks", headers=auth())
    assert [each["name"] for each in listed.json()["tasks"]] == [f"{QUEUE}/bd/tasks/t2"]


@pytest.mark.parametrize(
    "names",
    [[], ["projects/p1/locations/us-east-1/queues/other/tasks/t1"], [1]],
)
async def test_a_batch_delete_needs_task_names_of_this_queue(
    http: httpx.AsyncClient, names: list[Any]
) -> None:
    await make_queue(http, "bn")
    sent = await http.post(f"{PARENT}/bn/tasks:batchDelete", headers=auth(), json={"names": names})
    assert sent.status_code == 400, sent.text


async def test_locations_are_listed_and_read_one_at_a_time(http: httpx.AsyncClient) -> None:
    listed = await http.get("/v2/projects/p1/locations", headers=auth())
    assert listed.json()["locations"] == [
        {"name": "projects/p1/locations/us-east-1", "locationId": "us-east-1"}
    ]
    got = await http.get("/v2/projects/p1/locations/us-east-1", headers=auth())
    assert got.json()["locationId"] == "us-east-1"
    other = await http.get("/v2/projects/p1/locations/eu-west-1", headers=auth())
    assert other.status_code == 404


async def test_a_task_with_an_oidc_token_reads_it_back(http: httpx.AsyncClient) -> None:
    await make_queue(http, "oi", **target(uriOverride={"scheme": "HTTPS", "host": "w.test"}))
    oidc = {"serviceAccountEmail": "s@x.test", "audience": "https://w.test"}
    task = {"task": {"name": f"{QUEUE}/oi/tasks/t1", "httpRequest": {"oidcToken": oidc}}}
    made = await http.post(f"{PARENT}/oi/tasks", headers=auth(), json=task)
    assert made.status_code == 200, made.text
    assert made.json()["httpRequest"]["oidcToken"] == oidc
    assert (
        await http.post(
            f"{PARENT}/oi/tasks", headers=auth(), json={"task": {"httpRequest": {"oidcToken": "x"}}}
        )
    ).status_code == 400
