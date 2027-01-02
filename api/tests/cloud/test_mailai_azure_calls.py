"""Azure mail and AI calls over the server's own routes, with a database. The app's mail sender and
AI provider are fakes here, so nothing is sent and no model is called. Each signature is made the
way Communication Services makes it, with the access key of the test key."""

import asyncio
import base64
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import format_datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import func, select

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.mailai import azure_ai, azure_common, azure_mail
from app.cloud.mailai.tables_azure import CloudMailOperation
from app.config import Settings
from app.models import CloudKey, User
from app.platforms import PlatformError
from app.platforms.ai_text import Reply, Tokens

from .conftest import SECRET

MAIL = "/emails:send?api-version=2025-09-01"
CHAT = "/openai/deployments/fake-deploy/chat/completions?api-version=2024-10-21"
V1_CHAT = "/openai/v1/chat/completions?api-version=v1"
RESPONSES = "/openai/v1/responses?api-version=v1"
SEND = {
    "senderAddress": "ops@example.org",
    "content": {"subject": "Hi", "plainText": "Hello"},
    "recipients": {"to": [{"address": "a@example.net"}]},
}
CHAT_BODY = {"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 20}


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.fail = False

    async def send(self, email: Any) -> None:
        if self.fail:
            raise PlatformError("fake")
        self.sent.append(email)


class FakeWriter:
    def __init__(self) -> None:
        self.fail = False

    async def answer(self, prompt: Any) -> Reply:
        if self.fail:
            raise PlatformError("fake")
        return Reply("hello", Tokens(1, 2), "end")

    async def stream(self, prompt: Any) -> AsyncIterator[str | Reply]:
        if self.fail:
            raise PlatformError("fake")
        yield "he"
        yield "llo"
        yield Reply("hello", Tokens(1, 2), "end")


def signed(key: str, method: str, path: str, body: bytes) -> dict[str, str]:
    """The headers Communication Services' client sends, signed with the key's access key."""
    date = format_datetime(datetime.now(UTC), usegmt=True)
    digest = azure_common.content_hash(body)
    mac = azure_common.signature(base64.b64decode(key), method, path, date, "test", digest)
    return {
        "host": "test",
        "x-ms-date": date,
        "x-ms-content-sha256": digest,
        "authorization": (
            "HMAC-SHA256 SignedHeaders=x-ms-date;host;x-ms-content-sha256&Signature=" + mac
        ),
        "content-type": "application/json",
    }


def error_of(response: httpx.Response) -> str:
    return str(response.json()["error"]["code"])


async def count(cloud: FastAPI) -> int:
    async with cloud.state.sessions.begin() as session:
        return int(await session.scalar(select(func.count()).select_from(CloudMailOperation)) or 0)


@pytest.fixture
def cloud_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"cloud_secret": SecretStr(SECRET)})


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def keys(cloud: FastAPI, cloud_settings: Settings) -> AsyncIterator[dict[str, str]]:
    """Two mail keys (one sends from ops@, the other from zz@), and an AI key of an app user."""
    async with cloud.state.sessions.begin() as session:
        user = User(email="owner@example.org")
        session.add(user)
        await session.flush()
        made = {
            "mail": await azure_common.make_key(
                session, cloud_settings, azure_common.KIND_MAIL, "acs-test", mail_prefix="ops@"
            ),
            "other": await azure_common.make_key(
                session, cloud_settings, azure_common.KIND_MAIL, "acs-other", mail_prefix="zz@"
            ),
            "ai": await azure_common.make_key(
                session,
                cloud_settings,
                azure_common.KIND_AI,
                "aoai-test",
                ai_prefix="fake",
                ai_user_id=user.id,
            ),
        }
    yield made


@pytest.fixture(autouse=True)
def switches_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mail is on and allowed twice a day, and AI is on. The app reads its switches when it is
    made, so they are set before the `cloud` fixture makes it (autouse fixtures come first)."""
    monkeypatch.setenv("CLOUD_MAILAI_AZURE_MAIL_ENABLED", "true")
    monkeypatch.setenv("CLOUD_MAILAI_AZURE_MAIL_A_DAY", "2")
    monkeypatch.setenv("CLOUD_MAILAI_AZURE_AI_ENABLED", "true")


@pytest.fixture
def mail_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLOUD_MAILAI_AZURE_MAIL_ENABLED", "false")


@pytest.fixture
def ai_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLOUD_MAILAI_AZURE_AI_ENABLED", "false")


@pytest.fixture
def wired(cloud: FastAPI, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """The fakes for the mail sender and the AI provider, and the model name of the provider."""
    cloud.state.email = FakeSender()
    cloud.state.writer = FakeWriter()
    monkeypatch.setattr(azure_ai, "model_of", lambda provider: "fake-model")
    return cloud


async def send(
    http: httpx.AsyncClient, key: str, body: dict[str, Any], **headers: str
) -> httpx.Response:
    raw = json.dumps(body).encode()
    return await http.post(MAIL, content=raw, headers=signed(key, "POST", MAIL, raw) | headers)


async def test_a_signed_send_is_accepted_and_its_operation_reads_back(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    response = await send(http, keys["mail"], SEND)
    assert response.status_code == 202
    operation = response.headers["operation-location"].rsplit("/", 1)[1].split("?")[0]
    assert len(wired.state.email.sent) == 1
    path = f"/emails/operations/{operation}?api-version=2025-09-01"
    got = await http.get(path, headers=signed(keys["mail"], "GET", path, b""))
    assert got.status_code == 200
    assert got.json() == {"id": operation, "status": "Succeeded"}


async def test_a_sender_outside_the_key_prefix_is_refused_and_nothing_is_counted(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    response = await send(http, keys["other"], SEND)
    assert response.status_code == 403
    assert error_of(response) == "Forbidden"
    assert response.headers["x-ms-error-code"] == "Forbidden"
    assert wired.state.email.sent == []
    assert await count(wired) == 0


async def test_a_wrong_signature_is_refused_with_401(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    other = base64.b64encode(b"x" * 64).decode()
    response = await send(http, other, SEND)
    assert response.status_code == 401
    assert error_of(response) == "Unauthorized"


async def test_the_daily_limit_counts_the_emails_of_the_key(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    assert (await send(http, keys["mail"], SEND)).status_code == 202
    assert (await send(http, keys["mail"], SEND)).status_code == 202
    third = await send(http, keys["mail"], SEND)
    assert third.status_code == 429
    assert error_of(third) == "TooManyRequests"


async def test_a_send_the_platform_refuses_is_recorded_as_failed(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    wired.state.email.fail = True
    response = await send(http, keys["mail"], SEND)
    assert response.status_code == 202
    operation = response.headers["operation-location"].rsplit("/", 1)[1].split("?")[0]
    path = f"/emails/operations/{operation}?api-version=2025-09-01"
    got = await http.get(path, headers=signed(keys["mail"], "GET", path, b""))
    assert got.json()["status"] == "Failed"
    assert got.json()["error"]["code"] == "SendFailed"


async def test_a_repeated_operation_id_is_a_conflict(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    operation = str(uuid.uuid4())
    first = await send(http, keys["mail"], SEND, **{"operation-id": operation})
    assert first.status_code == 202
    again = await send(http, keys["mail"], SEND, **{"operation-id": operation})
    assert again.status_code == 409
    assert error_of(again) == "Conflict"


async def test_another_keys_operation_is_not_found(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    response = await send(http, keys["mail"], SEND)
    operation = response.headers["operation-location"].rsplit("/", 1)[1].split("?")[0]
    path = f"/emails/operations/{operation}?api-version=2025-09-01"
    got = await http.get(path, headers=signed(keys["other"], "GET", path, b""))
    assert got.status_code == 404
    assert error_of(got) == "NotFound"


async def test_mail_off_is_refused_before_anything_else(
    mail_off: None, wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    response = await send(http, keys["mail"], SEND)
    assert response.status_code == 403
    assert "switched off" in response.json()["error"]["message"]


async def test_a_copy_is_refused_and_an_unknown_version_is_refused(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    copy = dict(SEND, recipients={"to": [{"address": "a@x.net"}], "cc": [{"address": "c@x.net"}]})
    response = await send(http, keys["mail"], copy)
    assert response.status_code == 400
    assert "Copies" in response.json()["error"]["message"]
    path = "/emails:send?api-version=2020-01-01"
    raw = json.dumps(SEND).encode()
    old = await http.post(path, content=raw, headers=signed(keys["mail"], "POST", path, raw))
    assert old.status_code == 400


async def test_a_chat_deployment_answers_with_the_provider_model_and_its_counts(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    raw = json.dumps(CHAT_BODY).encode()
    response = await http.post(CHAT, content=raw, headers={"api-key": keys["ai"]})
    assert response.status_code == 200
    body = response.json()
    assert body["model"] == "fake-model"
    assert body["choices"][0]["message"]["content"] == "hello"
    assert body["usage"]["total_tokens"] == 3


async def test_a_chat_stream_is_sent_as_server_sent_events(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    body = dict(CHAT_BODY, stream=True, stream_options={"include_usage": True})
    response = await http.post(CHAT, content=json.dumps(body), headers={"api-key": keys["ai"]})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.endswith("data: [DONE]\n\n")


async def test_the_v1_chat_and_the_responses_answer_in_their_own_shapes(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    v1 = CHAT_BODY | {"model": "fake-deploy"}
    chat = await http.post(V1_CHAT, content=json.dumps(v1), headers={"api-key": keys["ai"]})
    assert chat.json()["object"] == "chat.completion"
    answer = await http.post(
        RESPONSES,
        content=json.dumps({"model": "fake-deploy", "input": "Hi", "max_output_tokens": 20}),
        headers={"api-key": keys["ai"]},
    )
    assert answer.json()["object"] == "response"
    assert answer.json()["output_text"] == "hello"


async def test_the_v1_route_takes_the_api_key_as_a_bearer_as_the_plain_openai_client_sends_it(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    body = json.dumps({"model": "fake-deploy", "input": "Hi", "max_output_tokens": 20})
    bearer = {"authorization": f"Bearer {keys['ai']}"}
    answer = await http.post("/openai/v1/responses", content=body, headers=bearer)
    assert answer.status_code == 200, answer.text
    wrong = await http.post(
        "/openai/v1/responses", content=body, headers={"authorization": "Bearer bm90LWEta2V5"}
    )
    assert wrong.status_code == 401
    # A deployment call takes a bearer token of the login only.
    deployment = await http.post(
        "/openai/deployments/fake-deploy/chat/completions?api-version=2024-10-21",
        content=json.dumps(CHAT_BODY),
        headers=bearer,
    )
    assert deployment.status_code == 401


async def test_a_name_outside_the_ai_prefix_and_a_sampling_field_are_refused(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    outside = await http.post(
        "/openai/deployments/claude/chat/completions?api-version=2024-10-21",
        content=json.dumps(CHAT_BODY),
        headers={"api-key": keys["ai"]},
    )
    assert outside.status_code == 403
    sampled = await http.post(
        CHAT,
        content=json.dumps(CHAT_BODY | {"temperature": 0.2}),
        headers={"api-key": keys["ai"]},
    )
    assert sampled.status_code == 400
    assert "temperature is not taken" in sampled.json()["error"]["message"]


async def test_a_wrong_api_key_or_no_key_is_refused(
    wired: FastAPI, http: httpx.AsyncClient
) -> None:
    wrong = await http.post(CHAT, content=json.dumps(CHAT_BODY), headers={"api-key": "not-a-key"})
    assert wrong.status_code == 401
    none = await http.post(CHAT, content=json.dumps(CHAT_BODY))
    assert none.status_code == 401


async def test_ai_off_is_refused_in_azure_shape(
    ai_off: None, wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    off = await http.post(CHAT, content=json.dumps(CHAT_BODY), headers={"api-key": keys["ai"]})
    assert off.status_code == 403


async def test_a_provider_failure_is_refused_in_azure_shape(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    wired.state.writer.fail = True
    failed = await http.post(CHAT, content=json.dumps(CHAT_BODY), headers={"api-key": keys["ai"]})
    assert failed.status_code == 503
    assert error_of(failed) == "ServiceUnavailable"


async def test_a_stored_response_an_unbuilt_call_and_an_unknown_address_are_refused(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    stored = await http.get(
        "/openai/v1/responses/resp_1?api-version=v1", headers={"api-key": keys["ai"]}
    )
    assert stored.status_code == 501
    models = await http.get("/openai/v1/models?api-version=v1", headers={"api-key": keys["ai"]})
    assert models.status_code == 501
    missing = await http.get("/openai/other", headers={"api-key": keys["ai"]})
    assert missing.status_code == 404
    path = f"/emails/operations/{uuid.uuid4()}?api-version=2025-09-01"
    reused = await http.get(path, headers=signed(keys["mail"], "GET", path, b""))
    assert reused.status_code == 404


async def test_a_line_break_in_the_subject_is_refused_and_nothing_is_sent(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    body = json.loads(json.dumps(SEND))
    body["content"]["subject"] = "Hi\r\nBcc: x@example.net"
    response = await send(http, keys["mail"], body)
    assert response.status_code == 400
    assert error_of(response) == "BadRequest"
    assert "line break" in response.json()["error"]["message"]
    assert wired.state.email.sent == []
    assert await count(wired) == 0


async def test_a_line_break_in_a_display_name_or_a_header_is_refused(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    named = {**SEND, "recipients": {"to": [{"address": "a@example.net", "displayName": "A\nB"}]}}
    response = await send(http, keys["mail"], named)
    assert response.status_code == 400
    assert "line break" in response.json()["error"]["message"]
    threaded = {**SEND, "headers": {"In-Reply-To": "<x@y>\r\nBcc: z@example.net"}}
    response = await send(http, keys["mail"], threaded)
    assert response.status_code == 400
    assert "line break" in response.json()["error"]["message"]
    assert wired.state.email.sent == []
    assert await count(wired) == 0


async def test_a_chat_with_no_model_name_set_is_refused_before_the_provider_answers(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(azure_ai, "model_of", lambda provider: "")
    raw = json.dumps(CHAT_BODY).encode()
    response = await http.post(CHAT, content=raw, headers={"api-key": keys["ai"]})
    assert response.status_code == 503
    assert error_of(response) == "ServiceUnavailable"
    assert "model answers" in response.json()["error"]["message"]


async def test_two_sends_at_once_share_the_last_unit_of_the_daily_limit(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    # The limit is 2 emails a day. Three sends at once: exactly two are accepted.
    answers = await asyncio.gather(*(send(http, keys["mail"], SEND) for _ in range(3)))
    assert sorted(response.status_code for response in answers) == [202, 202, 429]
    assert len(wired.state.email.sent) == 2
    assert await count(wired) == 2


async def test_a_chat_stream_refused_when_the_provider_fails_at_once(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    wired.state.writer.fail = True
    body = dict(CHAT_BODY, stream=True)
    response = await http.post(CHAT, content=json.dumps(body), headers={"api-key": keys["ai"]})
    assert response.status_code == 503
    assert error_of(response) == "ServiceUnavailable"


async def test_a_responses_stream_is_sent_as_server_sent_events(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    body = {"model": "fake-deploy", "input": "Hi", "max_output_tokens": 20, "stream": True}
    response = await http.post(RESPONSES, content=json.dumps(body), headers={"api-key": keys["ai"]})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "response.completed" in response.text


async def test_a_mail_call_is_refused_when_no_mail_sender_is_set(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    wired.state.email = None
    response = await send(http, keys["mail"], SEND)
    assert response.status_code == 503
    assert response.json()["error"]["message"] == azure_mail.NOT_SET


async def test_a_reply_header_is_refused_when_the_mail_sender_cannot_carry_it(
    wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    body = {**SEND, "headers": {"In-Reply-To": "<x@example.net>"}}
    response = await send(http, keys["mail"], body)
    assert response.status_code == 400
    assert response.json()["error"]["message"] == azure_mail.NO_REPLY_HEADERS
    assert wired.state.email.sent == []


async def test_a_key_with_no_stored_secret_is_passed_over(
    cloud: FastAPI, wired: FastAPI, http: httpx.AsyncClient, keys: dict[str, str]
) -> None:
    async with cloud.state.sessions.begin() as session:
        session.add(CloudKey(id="acs-aaa-empty", cloud=azure_common.KIND_MAIL, secret=None))
    response = await send(http, keys["mail"], SEND)
    assert response.status_code == 202


async def test_a_key_made_with_another_cloud_secret_is_refused(
    cloud: FastAPI, cloud_settings: Settings, http: httpx.AsyncClient
) -> None:
    other = cloud_settings.model_copy(update={"cloud_secret": SecretStr("another-cloud-secret")})
    async with cloud.state.sessions.begin() as session:
        raw = await azure_common.make_key(
            session, other, azure_common.KIND_MAIL, "acs-other-secret", mail_prefix="ops@"
        )
    response = await send(http, raw, SEND)
    assert response.status_code == 401
    assert "another CLOUD_SECRET" in response.json()["error"]["message"]


async def test_a_call_with_no_signature_or_bearer_is_refused(
    wired: FastAPI, http: httpx.AsyncClient
) -> None:
    raw = json.dumps(SEND).encode()
    response = await http.post(MAIL, content=raw, headers={"content-type": "application/json"})
    assert response.status_code == 401
    assert error_of(response) == "Unauthorized"


async def test_a_bearer_token_of_the_login_sends_as_its_own_key(
    wired: FastAPI,
    http: httpx.AsyncClient,
    keys: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def caller(call: Any, audience: str = "") -> Caller:
        return Caller("acs-test", None, None, cloud=azure_common.KIND_MAIL, mail_prefix="ops@")

    monkeypatch.setattr(auth, "azure_caller", caller)
    raw = json.dumps(SEND).encode()
    response = await http.post(
        MAIL,
        content=raw,
        headers={"authorization": "Bearer token", "content-type": "application/json"},
    )
    assert response.status_code == 202


async def test_a_bearer_token_is_checked_for_the_ai_user_and_the_day(
    wired: FastAPI, http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def caller(call: Any, audience: str = "") -> Caller:
        return Caller("acs-ai", None, None, cloud=azure_common.KIND_AI, ai_prefix="fake")

    monkeypatch.setattr(auth, "azure_caller", caller)
    headers = {"authorization": "Bearer token"}
    no_user = await http.post(CHAT, content=json.dumps(CHAT_BODY), headers=headers)
    assert no_user.status_code == 403
    assert no_user.json()["error"]["message"] == azure_ai.NO_USER

    async def gone(call: Any, audience: str = "") -> Caller:
        return Caller(
            "acs-ai",
            None,
            None,
            cloud=azure_common.KIND_AI,
            ai_prefix="fake",
            ai_user_id=uuid.uuid4(),
        )

    monkeypatch.setattr(auth, "azure_caller", gone)
    missing = await http.post(CHAT, content=json.dumps(CHAT_BODY), headers=headers)
    assert missing.status_code == 403
    assert missing.json()["error"]["message"] == azure_ai.GONE
