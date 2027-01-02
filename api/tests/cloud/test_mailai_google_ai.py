"""The Vertex AI text calls with the app's AI faked: no database, no network, no model.

The app's take and give-back are replaced by fakes, so these tests check what the cloud side
does with each answer, refusal and failure of the provider.
"""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import DataError
from starlette.responses import StreamingResponse

from app import ai as app_ai
from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request
from app.cloud.mailai import google as mailai
from app.cloud.mailai import google_ai as calls
from app.cloud.mailai.settings_google import GoogleAiSettings
from app.platforms import PlatformError
from app.platforms.ai_text import Prompt, Reply, Tokens

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
MODEL = "/v1/projects/p/locations/us-east-1/publishers/google/models/gemini-x"
PATH = f"{MODEL}:generateContent"
STREAM = f"{MODEL}:streamGenerateContent"
BODY = json.dumps({"contents": [{"parts": [{"text": "hi"}]}]}).encode()
REPLY = Reply("hello", Tokens(2, 3), "end")


@dataclass
class FakeWriter:
    reply: Reply = REPLY
    pieces: tuple[str, ...] = ("hel", "lo")
    fail_answer: bool = False
    fail_first: bool = False
    fail_later: bool = False
    asked: list[Prompt] = field(default_factory=list)

    async def answer(self, prompt: Prompt) -> Reply:
        self.asked.append(prompt)
        if self.fail_answer:
            raise PlatformError("Fake", 500, "down")
        return self.reply

    async def stream(self, prompt: Prompt) -> AsyncIterator[str | Reply]:
        self.asked.append(prompt)
        if self.fail_first:
            raise PlatformError("Fake", 500, "down")
        for piece in self.pieces:
            yield piece
        if self.fail_later:
            raise PlatformError("Fake", 500, "down")
        yield self.reply


class FakeSession:
    def __init__(self, user: object | None) -> None:
        self.user = user

    async def get(self, _model: object, _key: object) -> object | None:
        return self.user


class FakeBegin:
    async def __aenter__(self) -> FakeSession:
        return FakeSession(SimpleNamespace(id=uuid4(), email="x@example.test"))

    async def __aexit__(self, *_exc: object) -> None:
        return None


class FakeSessions:
    def begin(self) -> FakeBegin:
        return FakeBegin()


class BrokenSessions:
    def begin(self) -> Any:
        raise RuntimeError("database detail")


def options(enabled: bool = True, cap: int = 4096) -> GoogleAiSettings:
    return GoogleAiSettings(
        cloud_mailai_google_enabled=enabled,
        cloud_mailai_google_max_output_tokens=cap,
    )


def make_call(raw_path: str = PATH, query: str = "", body: bytes = BODY, user: bool = True) -> Call:
    request = Request("POST", raw_path, query, {}, body, "req-1")
    app_settings = SimpleNamespace(cloud_region="us-east-1", ai_text_provider="gemini")
    session = FakeSession(SimpleNamespace(id=uuid4(), email="x@example.test") if user else None)
    return Call(request, session, app_settings, NOW, FakeSessions())  # type: ignore[arg-type]


def key(user: bool = True, prefix: str | None = "gemini") -> Caller:
    user_id = uuid4() if user else None
    return Caller("key", None, None, cloud="google", ai_prefix=prefix, ai_user_id=user_id)


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The key, the app's model name, and the app's take and give-back, all recorded."""
    state: dict[str, Any] = {"given_back": 0, "take_error": None, "key": key()}

    async def sign_in(_call: Call, api: str = "secretmanager") -> Caller:
        assert api == "aiplatform"
        return state["key"]

    async def take(session: Any, _settings: Any, writer: Any, user: Any, team: Any) -> Any:
        if state["take_error"] is not None:
            raise state["take_error"]
        return app_ai.Ai(session, writer, team, user.id, NOW.date())

    async def give_back(_session: Any, _team: Any, _user: Any, _day: Any) -> None:
        state["given_back"] += 1

    monkeypatch.setattr(auth, "google_caller", sign_in)
    monkeypatch.setattr(app_ai, "take", take)
    monkeypatch.setattr(app_ai, "_give_back", give_back)
    monkeypatch.setattr(calls, "model_of", lambda _provider: "gemini-real")
    return state


async def refused(work: Any) -> tuple[str, int]:
    with pytest.raises(Refused) as caught:
        await work
    return caught.value.code, caught.value.status


async def answered(call: Call, writer: FakeWriter | None, opts: GoogleAiSettings) -> Any:
    return await mailai.answer(call, writer, opts)  # type: ignore[arg-type]


def payload(chunk: bytes) -> dict[str, Any]:
    """The JSON of one server-sent event."""
    return json.loads(chunk[len(b"data: ") :])


async def test_a_generate_call_is_answered_with_the_model_that_really_answered(
    fakes: dict[str, Any],
) -> None:
    response = await answered(make_call(), FakeWriter(), options())
    body = json.loads(bytes(response.body))
    assert response.status_code == 200
    assert body["candidates"][0]["content"]["parts"] == [{"text": "hello"}]
    assert body["candidates"][0]["finishReason"] == "STOP"
    assert body["modelVersion"] == "gemini-real"
    assert body["usageMetadata"]["totalTokenCount"] == 5
    assert fakes["given_back"] == 0


async def test_the_prompt_reaches_the_app_with_the_default_cap(fakes: dict[str, Any]) -> None:
    writer = FakeWriter()
    await answered(make_call(), writer, options())
    assert writer.asked[0].max_tokens == 4096
    assert writer.asked[0].messages[0].content == "hi"


async def test_the_off_switch_refuses_first(fakes: dict[str, Any]) -> None:
    code = await refused(answered(make_call(), FakeWriter(), options(enabled=False)))
    assert code == ("FAILED_PRECONDITION", 400)


async def test_no_provider_is_refused_with_a_sentence(fakes: dict[str, Any]) -> None:
    assert await refused(answered(make_call(), None, options())) == ("FAILED_PRECONDITION", 400)


@pytest.mark.parametrize(
    ("raw_path", "expected"),
    [
        (MODEL.replace("publishers/google", "publishers/anthropic"), ("NOT_FOUND", 404)),
        (f"{MODEL}:countTokens", ("UNIMPLEMENTED", 501)),
        (f"{MODEL}:embedContent", ("UNIMPLEMENTED", 501)),
        (f"{MODEL}:madeUp", ("NOT_FOUND", 404)),
        (MODEL.replace("us-east-1", "eu-west-1") + ":generateContent", ("NOT_FOUND", 404)),
    ],
)
async def test_a_call_that_is_not_served_is_refused(
    fakes: dict[str, Any], raw_path: str, expected: tuple[str, int]
) -> None:
    assert await refused(answered(make_call(raw_path), FakeWriter(), options())) == expected


async def test_a_key_that_may_not_use_the_model_is_refused(fakes: dict[str, Any]) -> None:
    fakes["key"] = key(prefix="claude")
    assert await refused(answered(make_call(), FakeWriter(), options())) == (
        "PERMISSION_DENIED",
        403,
    )


async def test_a_key_without_an_app_user_is_refused(fakes: dict[str, Any]) -> None:
    fakes["key"] = key(user=False)
    assert await refused(answered(make_call(), FakeWriter(), options())) == (
        "PERMISSION_DENIED",
        403,
    )


async def test_a_user_that_is_gone_is_refused(fakes: dict[str, Any]) -> None:
    call = make_call(user=False)
    assert await refused(answered(call, FakeWriter(), options())) == ("PERMISSION_DENIED", 403)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (429, ("RESOURCE_EXHAUSTED", 429)),
        (403, ("PERMISSION_DENIED", 403)),
        (404, ("FAILED_PRECONDITION", 400)),
        (502, ("UNAVAILABLE", 503)),
    ],
)
async def test_the_apps_own_refusals_keep_their_meaning(
    fakes: dict[str, Any], status: int, expected: tuple[str, int]
) -> None:
    fakes["take_error"] = HTTPException(status, "The app says no.")
    assert await refused(answered(make_call(), FakeWriter(), options())) == expected


async def test_a_provider_that_does_not_answer_gives_the_request_back(
    fakes: dict[str, Any],
) -> None:
    writer = FakeWriter(fail_answer=True)
    assert await refused(answered(make_call(), writer, options())) == ("UNAVAILABLE", 503)
    assert fakes["given_back"] == 1


async def test_a_bad_body_is_refused_before_a_request_is_taken(fakes: dict[str, Any]) -> None:
    call = make_call(body=b'{"contents": [], "tools": []}')
    assert await refused(answered(call, FakeWriter(), options())) == ("INVALID_ARGUMENT", 400)
    assert fakes["given_back"] == 0


async def test_an_alt_value_other_than_json_is_refused_for_generate(
    fakes: dict[str, Any],
) -> None:
    call = make_call(query="alt=sse")
    assert await refused(answered(call, FakeWriter(), options())) == ("INVALID_ARGUMENT", 400)


async def test_a_stream_call_streams_pieces_then_the_last_frame(fakes: dict[str, Any]) -> None:
    response = await answered(make_call(STREAM, "alt=sse"), FakeWriter(), options())
    assert isinstance(response, StreamingResponse)
    assert response.media_type == "text/event-stream"
    chunks: list[bytes] = []
    async for chunk in response.body_iterator:
        assert isinstance(chunk, bytes)
        chunks.append(chunk)
    candidates = [payload(chunk)["candidates"][0] for chunk in chunks]
    assert candidates[0]["content"]["parts"] == [{"text": "hel"}]
    assert candidates[1]["content"]["parts"] == [{"text": "lo"}]
    assert candidates[2]["finishReason"] == "STOP"


async def test_a_stream_without_alt_sse_is_refused(fakes: dict[str, Any]) -> None:
    assert await refused(answered(make_call(STREAM), FakeWriter(), options())) == (
        "INVALID_ARGUMENT",
        400,
    )


async def test_a_stream_that_fails_at_once_gives_the_request_back(fakes: dict[str, Any]) -> None:
    writer = FakeWriter(fail_first=True)
    assert await refused(answered(make_call(STREAM, "alt=sse"), writer, options())) == (
        "UNAVAILABLE",
        503,
    )
    assert fakes["given_back"] == 1


async def test_a_stream_that_fails_later_ends_with_an_error_event(fakes: dict[str, Any]) -> None:
    items = FakeWriter(pieces=(), fail_later=True).stream(Prompt("", [], 1))
    chunks = [chunk async for chunk in calls.frames(items, "first", "m", "r", NOW)]
    assert len(chunks) == 2
    assert payload(chunks[-1])["error"]["status"] == "UNAVAILABLE"


async def test_a_stream_that_ends_without_an_answer_ends_with_an_error_event(
    fakes: dict[str, Any],
) -> None:
    async def nothing() -> AsyncIterator[str | Reply]:
        if False:
            yield "never"

    chunks = [chunk async for chunk in calls.frames(nothing(), "first", "m", "r", NOW)]
    assert payload(chunks[-1])["error"]["code"] == 503


async def test_a_stream_whose_first_item_is_the_answer_sends_one_frame(
    fakes: dict[str, Any],
) -> None:
    async def only_answer() -> AsyncIterator[str | Reply]:
        yield REPLY

    chunks = [chunk async for chunk in calls.frames(only_answer(), REPLY, "m", "r", NOW)]
    assert len(chunks) == 1
    assert payload(chunks[0])["candidates"][0]["finishReason"] == "STOP"


def test_the_model_name_is_the_apps_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-model")
    calls.model_of.cache_clear()
    try:
        assert calls.model_of("gemini") == "gemini-test-model"
    finally:
        calls.model_of.cache_clear()


async def test_a_call_that_breaks_inside_the_app_answers_with_no_detail() -> None:
    http = SimpleNamespace(
        scope={"raw_path": PATH.encode(), "query_string": b""},
        method="POST",
        headers={},
        stream=lambda: _chunks(BODY),
    )
    options_ = options()
    response = await mailai.serve(
        http,  # type: ignore[arg-type]
        "req-1",
        BrokenSessions(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        None,
        options_,
    )
    assert response.status_code == 500
    assert b"database detail" not in response.body


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    yield data


async def test_serve_answers_a_refusal_in_google_s_error_shape() -> None:
    http = SimpleNamespace(
        scope={
            "raw_path": f"{MODEL.replace('gemini-x', 'm')}:rawPredict".encode(),
            "query_string": b"",
        },
        method="POST",
        headers={},
        stream=lambda: _chunks(b""),
    )
    response = await mailai.serve(
        http,  # type: ignore[arg-type]
        "req-2",
        FakeSessions(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        None,
        options(),
    )
    body = json.loads(bytes(response.body))
    assert response.status_code == 501
    assert body["error"]["status"] == "UNIMPLEMENTED"


def test_the_claim_takes_only_vertex_addresses() -> None:
    assert mailai.matches(PATH, "", {})
    assert not mailai.matches("/v1/projects/p/secrets", "", {})


async def test_no_model_name_is_refused_with_a_sentence(
    fakes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(calls, "model_of", lambda _provider: "")
    assert await refused(answered(make_call(), FakeWriter(), options())) == (
        "FAILED_PRECONDITION",
        400,
    )


async def test_a_database_error_is_answered_as_a_bad_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def bad_store(*_args: Any) -> None:
        raise DataError("INSERT", {}, Exception("value"))

    monkeypatch.setattr(mailai, "answer", bad_store)
    http = SimpleNamespace(
        scope={"raw_path": PATH.encode(), "query_string": b""},
        method="POST",
        headers={},
        stream=lambda: _chunks(BODY),
    )
    response = await mailai.serve(
        http,  # type: ignore[arg-type]
        "req-4",
        FakeSessions(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        None,
        options(),
    )
    assert response.status_code == 400
