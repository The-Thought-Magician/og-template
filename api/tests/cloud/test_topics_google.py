"""Google Pub/Sub and Cloud Tasks, through the app's own routes. Keys are made in the test, a
push goes to a fake address, and the background loop is not started: each step is called here.
No call reaches a real cloud.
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
from sqlalchemy import text

from app import config
from app.cloud import keys
from app.cloud.server import create_app
from app.cloud.topics import push
from tests.reset import empty_tables

PUBSUB = "https://pubsub.googleapis.com/"
TASKS = "https://cloudtasks.googleapis.com/"
NOW = datetime.now(UTC)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def self_signed(file: dict[str, Any], audience: str, issued: datetime, life: int = 600) -> str:
    """A JWT made the way the official client makes one, from the key file."""
    private = serialization.load_pem_private_key(file["private_key"].encode(), None)
    email = file["client_email"]
    head = {"alg": "RS256", "kid": file["private_key_id"], "typ": "JWT"}
    when = int(issued.timestamp())
    claims = {"iss": email, "sub": email, "aud": audience, "iat": when, "exp": when + life}
    data = ".".join(_b64(json.dumps(part).encode()) for part in (head, claims))
    assert isinstance(private, rsa.RSAPrivateKey)
    signature = private.sign(data.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{data}.{_b64(signature)}"


@pytest.fixture
async def app(tables: None, cloud_settings: config.Settings) -> AsyncIterator[FastAPI]:
    built = create_app(cloud_settings)
    async with built.state.sessions.begin() as session:
        await empty_tables(session)
    yield built


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def key(app: FastAPI, cloud_settings: config.Settings) -> dict[str, Any]:
    async with app.state.sessions.begin() as session:
        text_file = await keys.make_google(session, cloud_settings, "", queues="")
    return json.loads(text_file)


@pytest.fixture
def pushes(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Every push the sender makes, answered 200. No name is looked up and no network is used."""
    seen: list[httpx.Request] = []

    async def public_address(host: str, port: int, local: bool) -> str:
        return "8.8.8.8"

    monkeypatch.setattr(push, "_address", public_address)

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    real = httpx.AsyncClient

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setattr(push.httpx, "AsyncClient", factory)
    return seen


def auth_for(key: dict[str, Any], audience: str = PUBSUB) -> dict[str, str]:
    token = self_signed(key, audience, datetime.now(UTC))
    return {"authorization": f"Bearer {token}"}


def wire(data: bytes) -> str:
    return base64.b64encode(data).decode()


# Sign-in ---------------------------------------------------------------------------------------


async def test_a_call_without_a_token_is_refused(http: httpx.AsyncClient) -> None:
    reply = await http.get("/v1/projects/p1/topics")
    assert reply.status_code == 401
    assert reply.json()["error"]["status"] == "UNAUTHENTICATED"


async def test_a_token_for_another_api_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    reply = await http.get("/v1/projects/p1/topics", headers=auth_for(key, TASKS))
    assert reply.status_code == 401


async def test_an_expired_token_is_refused(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    old = datetime.now(UTC) - timedelta(hours=2)
    headers = {"authorization": f"Bearer {self_signed(key, PUBSUB, old)}"}
    assert (await http.get("/v1/projects/p1/topics", headers=headers)).status_code == 401


async def test_a_token_over_an_hour_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    token = self_signed(key, PUBSUB, datetime.now(UTC), life=7200)
    assert (
        await http.get("/v1/projects/p1/topics", headers={"authorization": f"Bearer {token}"})
    ).status_code == 401


async def test_the_push_keys_are_served_without_a_token(http: httpx.AsyncClient) -> None:
    reply = await http.get("/google/push/keys")
    assert reply.status_code == 200
    assert reply.json()["keys"][0]["alg"] == "RS256"


# Topics and subscriptions ----------------------------------------------------------------------


async def test_topic_lifecycle(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key)
    made = await http.put("/v1/projects/p1/topics/orders", headers=headers, json={})
    assert made.json()["name"] == "projects/p1/topics/orders"
    assert (
        await http.put("/v1/projects/p1/topics/orders", headers=headers, json={})
    ).status_code == 409
    patched = await http.patch(
        "/v1/projects/p1/topics/orders",
        headers=headers,
        json={"topic": {"labels": {"a": "b"}}, "updateMask": "labels"},
    )
    assert patched.json()["labels"] == {"a": "b"}
    listed = await http.get("/v1/projects/p1/topics", headers=headers)
    assert [item["name"] for item in listed.json()["topics"]] == ["projects/p1/topics/orders"]
    assert (await http.delete("/v1/projects/p1/topics/orders", headers=headers)).status_code == 200
    assert (await http.get("/v1/projects/p1/topics/orders", headers=headers)).status_code == 404


async def test_a_field_not_built_is_refused_with_a_sentence(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    reply = await http.put("/v1/projects/p1/topics/top1", headers=headers, json={"kmsKeyName": "k"})
    assert reply.status_code == 501
    assert "Customer keys are not built" in reply.json()["error"]["message"]


async def test_iam_is_refused_and_a_seek_on_a_topic_is_unknown(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    assert (await http.get("/v1/projects/p1/schemas", headers=headers)).json() == {"schemas": []}
    assert (
        await http.post("/v1/projects/p1/topics/top1:setIamPolicy", headers=headers, json={})
    ).status_code == 501
    assert (
        await http.post("/v1/projects/p1/topics/top1:seek", headers=headers, json={})
    ).status_code == 404


async def test_publish_pull_and_ack(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key)
    await http.put("/v1/projects/p1/topics/top1", headers=headers, json={})
    made = await http.put(
        "/v1/projects/p1/subscriptions/sub1",
        headers=headers,
        json={"topic": "projects/p1/topics/top1"},
    )
    assert made.json()["ackDeadlineSeconds"] == 10
    body = {
        "messages": [{"data": wire(b"hello"), "attributes": {"k": "v"}}, {"data": wire(b"two")}]
    }
    published = await http.post("/v1/projects/p1/topics/top1:publish", headers=headers, json=body)
    assert len(published.json()["messageIds"]) == 2
    pulled = await http.post(
        "/v1/projects/p1/subscriptions/sub1:pull",
        headers=headers,
        json={"maxMessages": 10, "returnImmediately": True},
    )
    received = pulled.json()["receivedMessages"]
    assert [item["message"]["data"] for item in received] == [wire(b"hello"), wire(b"two")]
    assert received[0]["message"]["attributes"] == {"k": "v"}
    acked = await http.post(
        "/v1/projects/p1/subscriptions/sub1:acknowledge",
        headers=headers,
        json={"ackIds": [item["ackId"] for item in received]},
    )
    assert acked.status_code == 200
    again = await http.post(
        "/v1/projects/p1/subscriptions/sub1:pull",
        headers=headers,
        json={"maxMessages": 10, "returnImmediately": True},
    )
    assert again.json()["receivedMessages"] == []


async def test_a_lease_hides_a_message_until_it_ends(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await http.put("/v1/projects/p1/topics/top1", headers=headers, json={})
    await http.put(
        "/v1/projects/p1/subscriptions/sub1",
        headers=headers,
        json={"topic": "projects/p1/topics/top1"},
    )
    await http.post(
        "/v1/projects/p1/topics/top1:publish",
        headers=headers,
        json={"messages": [{"data": wire(b"x")}]},
    )
    first = await http.post(
        "/v1/projects/p1/subscriptions/sub1:pull",
        headers=headers,
        json={"maxMessages": 1, "returnImmediately": True},
    )
    ack_id = first.json()["receivedMessages"][0]["ackId"]
    await http.post(
        "/v1/projects/p1/subscriptions/sub1:modifyAckDeadline",
        headers=headers,
        json={"ackDeadlineSeconds": 0, "ackIds": [ack_id]},
    )
    again = await http.post(
        "/v1/projects/p1/subscriptions/sub1:pull",
        headers=headers,
        json={"maxMessages": 1, "returnImmediately": True},
    )
    assert len(again.json()["receivedMessages"]) == 1


async def test_a_message_without_data_or_attributes_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await http.put("/v1/projects/p1/topics/top1", headers=headers, json={})
    reply = await http.post(
        "/v1/projects/p1/topics/top1:publish", headers=headers, json={"messages": [{}]}
    )
    assert reply.status_code == 400


async def test_a_bad_base64_body_is_refused(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key)
    await http.put("/v1/projects/p1/topics/top1", headers=headers, json={})
    reply = await http.post(
        "/v1/projects/p1/topics/top1:publish", headers=headers, json={"messages": [{"data": "@@"}]}
    )
    assert reply.status_code == 400


async def test_a_filter_is_kept_and_a_bad_one_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await http.put("/v1/projects/p1/topics/top1", headers=headers, json={})
    reply = await http.put(
        "/v1/projects/p1/subscriptions/sub1",
        headers=headers,
        json={"topic": "projects/p1/topics/top1", "filter": 'attributes.k = "v"'},
    )
    assert reply.status_code == 200
    assert reply.json()["filter"] == 'attributes.k = "v"'
    bad = await http.put(
        "/v1/projects/p1/subscriptions/sub2",
        headers=headers,
        json={"topic": "projects/p1/topics/top1", "filter": "attributes.k <"},
    )
    assert bad.status_code == 400


async def test_a_push_subscription_sends_a_signed_envelope(
    http: httpx.AsyncClient,
    key: dict[str, Any],
    app: FastAPI,
    cloud_settings: config.Settings,
    pushes: list[httpx.Request],
) -> None:
    headers = auth_for(key)
    await http.put("/v1/projects/p1/topics/top1", headers=headers, json={})
    made = await http.put(
        "/v1/projects/p1/subscriptions/push1",
        headers=headers,
        json={
            "topic": "projects/p1/topics/top1",
            "pushConfig": {
                "pushEndpoint": "https://receiver.example.test/hook",
                "oidcToken": {"serviceAccountEmail": "svc@p1.example.invalid"},
            },
        },
    )
    assert made.json()["pushConfig"]["pushEndpoint"] == "https://receiver.example.test/hook"
    await http.post(
        "/v1/projects/p1/topics/top1:publish",
        headers=headers,
        json={"messages": [{"data": wire(b"hi")}]},
    )
    await push.tick(app.state.sessions, cloud_settings, datetime.now(UTC))
    assert len(pushes) == 1
    sent = pushes[0]
    assert sent.headers["authorization"].startswith("Bearer ")
    envelope = json.loads(sent.content)
    assert envelope["subscription"] == "projects/p1/subscriptions/push1"
    assert envelope["message"]["data"] == wire(b"hi")


async def test_a_push_to_http_is_refused_when_created(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await http.put("/v1/projects/p1/topics/top1", headers=headers, json={})
    reply = await http.put(
        "/v1/projects/p1/subscriptions/push2",
        headers=headers,
        json={
            "topic": "projects/p1/topics/top1",
            "pushConfig": {"pushEndpoint": "http://receiver.example.test/"},
        },
    )
    assert reply.status_code == 400
    assert "https" in reply.json()["error"]["message"]


async def test_a_detached_subscription_takes_no_pull(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await http.put("/v1/projects/p1/topics/top1", headers=headers, json={})
    await http.put(
        "/v1/projects/p1/subscriptions/sub1",
        headers=headers,
        json={"topic": "projects/p1/topics/top1"},
    )
    await http.post("/v1/projects/p1/subscriptions/sub1:detach", headers=headers, json={})
    reply = await http.post(
        "/v1/projects/p1/subscriptions/sub1:pull", headers=headers, json={"maxMessages": 1}
    )
    assert reply.status_code == 400
    assert reply.json()["error"]["status"] == "FAILED_PRECONDITION"


async def test_a_deleted_topic_keeps_its_subscription(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await http.put("/v1/projects/p1/topics/top1", headers=headers, json={})
    await http.put(
        "/v1/projects/p1/subscriptions/sub1",
        headers=headers,
        json={"topic": "projects/p1/topics/top1"},
    )
    await http.delete("/v1/projects/p1/topics/top1", headers=headers)
    kept = await http.get("/v1/projects/p1/subscriptions/sub1", headers=headers)
    assert kept.json()["topic"] == "_deleted-topic_"


async def test_a_key_with_a_prefix_sees_only_its_names(
    http: httpx.AsyncClient, app: FastAPI, cloud_settings: config.Settings
) -> None:
    async with app.state.sessions.begin() as session:
        file = json.loads(await keys.make_google(session, cloud_settings, "a-", queues="a-"))
    headers = auth_for(file)
    assert (
        await http.put("/v1/projects/p1/topics/b-x", headers=headers, json={})
    ).status_code == 403
    await http.put("/v1/projects/p1/topics/a-x", headers=headers, json={})
    listed = await http.get("/v1/projects/p1/topics", headers=headers)
    assert [item["name"] for item in listed.json()["topics"]] == ["projects/p1/topics/a-x"]


async def test_a_key_with_no_prefix_sees_no_name(
    http: httpx.AsyncClient, app: FastAPI, cloud_settings: config.Settings
) -> None:
    async with app.state.sessions.begin() as session:
        file = json.loads(await keys.make_google(session, cloud_settings, None))
    headers = auth_for(file)
    assert (
        await http.put("/v1/projects/p1/topics/a-x", headers=headers, json={})
    ).status_code == 403
    listed = await http.get("/v1/projects/p1/topics", headers=headers)
    assert listed.json().get("topics", []) == []


async def test_the_page_token_is_a_name_and_a_nul_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    assert (await http.get("/v1/projects/p1/topics?pageSize=0", headers=headers)).status_code == 400
    assert (
        await http.get("/v1/projects/p1/topics?pageToken=a%00b", headers=headers)
    ).status_code == 400


async def test_a_deep_body_is_refused(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key)
    deep = "[" * 100000
    reply = await http.put("/v1/projects/p1/topics/top1", headers=headers, content=deep)
    assert reply.status_code == 400


# Snapshots -------------------------------------------------------------------------------------


async def test_snapshot_lifecycle(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key)
    await http.put("/v1/projects/p1/topics/top1", headers=headers, json={})
    await http.put(
        "/v1/projects/p1/subscriptions/sub1",
        headers=headers,
        json={"topic": "projects/p1/topics/top1"},
    )
    made = await http.put(
        "/v1/projects/p1/snapshots/snap1",
        headers=headers,
        json={"subscription": "projects/p1/subscriptions/sub1"},
    )
    assert made.json()["topic"] == "projects/p1/topics/top1"
    listed = await http.get("/v1/projects/p1/snapshots", headers=headers)
    assert [item["name"] for item in listed.json()["snapshots"]] == ["projects/p1/snapshots/snap1"]
    assert (
        await http.delete("/v1/projects/p1/snapshots/snap1", headers=headers)
    ).status_code == 200


# Cloud Tasks -----------------------------------------------------------------------------------


async def test_queue_and_task_lifecycle(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key, TASKS)
    parent = "/v2/projects/p1/locations/us-east-1/queues"
    made = await http.post(
        parent, headers=headers, json={"name": "projects/p1/locations/us-east-1/queues/q1"}
    )
    assert made.json()["state"] == "RUNNING"
    task = {
        "task": {
            "httpRequest": {
                "url": "https://worker.example.test/run",
                "httpMethod": "POST",
                "body": wire(b"job"),
            }
        }
    }
    created = await http.post(f"{parent}/q1/tasks", headers=headers, json=task)
    name = created.json()["name"]
    assert name.startswith("projects/p1/locations/us-east-1/queues/q1/tasks/")
    task_id = name.rsplit("/", 1)[1]
    assert (await http.get(f"{parent}/q1/tasks/{task_id}", headers=headers)).status_code == 200
    assert (await http.post(f"{parent}/q1:pause", headers=headers, json={})).json()[
        "state"
    ] == "PAUSED"
    assert (await http.post(f"{parent}/q1:resume", headers=headers, json={})).json()[
        "state"
    ] == "RUNNING"
    assert (await http.post(f"{parent}/q1:purge", headers=headers, json={})).status_code == 200
    assert (await http.get(f"{parent}/q1/tasks/{task_id}", headers=headers)).status_code == 404


async def test_task_names_must_be_unique_and_in_the_queue(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, TASKS)
    parent = "/v2/projects/p1/locations/us-east-1/queues"
    await http.post(
        parent, headers=headers, json={"name": "projects/p1/locations/us-east-1/queues/q1"}
    )
    named = "projects/p1/locations/us-east-1/queues/q1/tasks/t-one"
    body = {"task": {"name": named, "httpRequest": {"url": "https://worker.example.test/run"}}}
    assert (await http.post(f"{parent}/q1/tasks", headers=headers, json=body)).status_code == 200
    assert (await http.post(f"{parent}/q1/tasks", headers=headers, json=body)).status_code == 409
    other = {
        "task": {
            "name": "projects/p1/locations/us-east-1/queues/q2/tasks/t",
            "httpRequest": {"url": "https://w.example.test/"},
        }
    }
    assert (await http.post(f"{parent}/q1/tasks", headers=headers, json=other)).status_code == 400


async def test_oauth_tokens_are_not_built(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key, TASKS)
    parent = "/v2/projects/p1/locations/us-east-1/queues"
    await http.post(
        parent, headers=headers, json={"name": "projects/p1/locations/us-east-1/queues/q1"}
    )
    oauth = {
        "task": {
            "httpRequest": {
                "url": "https://worker.example.test/",
                "oauthToken": {"serviceAccountEmail": "a@b"},
            }
        }
    }
    reply = await http.post(f"{parent}/q1/tasks", headers=headers, json=oauth)
    assert reply.status_code == 501


async def test_a_task_reserved_header_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, TASKS)
    parent = "/v2/projects/p1/locations/us-east-1/queues"
    await http.post(
        parent, headers=headers, json={"name": "projects/p1/locations/us-east-1/queues/q1"}
    )
    body = {
        "task": {
            "httpRequest": {"url": "https://w.example.test/", "headers": {"X-Google-Thing": "1"}}
        }
    }
    assert (await http.post(f"{parent}/q1/tasks", headers=headers, json=body)).status_code == 400


async def test_a_task_is_more_than_30_days_ahead_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, TASKS)
    parent = "/v2/projects/p1/locations/us-east-1/queues"
    await http.post(
        parent, headers=headers, json={"name": "projects/p1/locations/us-east-1/queues/q1"}
    )
    later = (datetime.now(UTC) + timedelta(days=40)).isoformat()
    body = {"task": {"scheduleTime": later, "httpRequest": {"url": "https://w.example.test/"}}}
    assert (await http.post(f"{parent}/q1/tasks", headers=headers, json=body)).status_code == 400


async def test_a_batch_is_all_or_nothing(
    http: httpx.AsyncClient, key: dict[str, Any], app: FastAPI
) -> None:
    headers = auth_for(key, TASKS)
    parent = "/v2/projects/p1/locations/us-east-1/queues"
    await http.post(
        parent, headers=headers, json={"name": "projects/p1/locations/us-east-1/queues/q1"}
    )
    batch = {
        "requests": [{"task": {"httpRequest": {"url": "https://w.example.test/"}}}, {"task": {}}]
    }
    reply = await http.post(f"{parent}/q1/tasks:batchCreate", headers=headers, json=batch)
    assert reply.status_code == 400
    async with app.state.sessions() as session:
        count = await session.execute(text("SELECT count(*) FROM cloud_pushes"))
    assert count.scalar_one() == 0


async def test_a_queue_name_must_match_its_path(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, TASKS)
    parent = "/v2/projects/p1/locations/us-east-1/queues"
    reply = await http.post(
        parent, headers=headers, json={"name": "projects/p1/locations/us-east-1/queues/q9x/y"}
    )
    assert reply.status_code == 400


async def test_another_location_is_not_found(http: httpx.AsyncClient, key: dict[str, Any]) -> None:
    headers = auth_for(key, TASKS)
    reply = await http.get("/v2/projects/p1/locations/mars-1/queues", headers=headers)
    assert reply.status_code == 404
