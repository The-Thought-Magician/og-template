"""Azure's addresses, the refusals before a sign-in, and the reading of mail and AI bodies, with
no database or network. The answers, streams and signatures are in test_mailai_azure_shapes."""

import dataclasses
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import format_datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import DataError

from app import ai as app_ai
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request
from app.cloud.mailai import azure, azure_ai, azure_common, azure_path, azure_values
from app.cloud.mailai.settings_azure import AzureMailaiSettings
from app.platforms.ai_text import Prompt

CAP = 4096


def refusal_of(call: Any, *args: Any) -> Refused:
    with pytest.raises(Refused) as caught:
        call(*args)
    return caught.value


# Addresses


@pytest.mark.parametrize(
    ("raw", "kind", "extra"),
    [
        ("/emails:send", "send", {}),
        ("/emails%3Asend", "send", {}),
        ("/emails/operations/0b7a8c1e-5d2f-4b7a-9c3e-1f2a3b4c5d6e", "operation", {}),
        ("/openai/deployments/gpt-4o/chat/completions", "chat", {"deployment": "gpt-4o"}),
        ("/openai/v1/chat/completions", "chat_v1", {}),
        ("/openai/v1/responses", "responses", {}),
        ("/openai/v1/responses/resp_1", "stored", {}),
        ("/openai/deployments/gpt-4o/embeddings", "not_built", {}),
        ("/openai/v1/models", "not_built", {}),
        ("/openai/other", "unknown", {}),
        ("/openai/deployments/bad$name/chat/completions", "unknown", {}),
        ("/emails/operations/not-a-uuid", "unknown", {}),
    ],
)
def test_each_address_is_read_to_its_kind(raw: str, kind: str, extra: dict[str, str]) -> None:
    route = azure_path.read(raw, "POST", {"api-version": "v1"})
    assert route.kind == kind
    assert route.api_version == "v1"
    assert route.deployment == extra.get("deployment")


def test_the_operation_id_is_kept_and_the_version_may_be_missing() -> None:
    route = azure_path.read("/emails/operations/0b7a8c1e-5d2f-4b7a-9c3e-1f2a3b4c5d6e", "GET", {})
    assert route.kind == "operation"
    assert route.operation_id == "0b7a8c1e-5d2f-4b7a-9c3e-1f2a3b4c5d6e"
    assert route.api_version is None


def test_only_the_azure_addresses_are_claimed() -> None:
    assert azure.matches("/emails:send")
    assert azure.matches("/openai/v1/responses")
    assert not azure.matches("/v2/email/outbound-emails")
    assert not azure.matches("/v1/projects/p/secrets")
    assert azure_path.is_mail("/emails:send")
    assert not azure_path.is_mail("/openai/v1/responses")


# The refusals before any sign-in


def test_an_unknown_address_is_not_found() -> None:
    error = refusal_of(azure._check, azure_path.Route("unknown", "POST"))
    assert (error.code, error.status) == ("NotFound", 404)


def test_a_stored_response_and_an_unbuilt_call_are_refused_with_a_sentence() -> None:
    stored = refusal_of(azure._check, azure_path.Route("stored", "GET"))
    assert (stored.code, stored.status) == ("NotImplemented", 501)
    assert "not kept" in stored.message
    built = refusal_of(azure._check, azure_path.Route("not_built", "POST"))
    assert "only chat and responses" in built.message


def test_the_method_must_be_the_one_the_call_is_served_with() -> None:
    error = refusal_of(azure._check, azure_path.Route("send", "GET", "2025-09-01"))
    assert (error.code, error.status) == ("MethodNotAllowed", 405)
    azure._check(azure_path.Route("send", "POST", "2025-09-01"))


@pytest.mark.parametrize(
    ("route", "ok"),
    [
        (azure_path.Route("send", "POST", "2025-09-01"), True),
        (azure_path.Route("send", "POST", "2023-03-31"), True),
        (azure_path.Route("send", "POST", "2020-01-01"), False),
        (azure_path.Route("operation", "GET", None), False),
        (azure_path.Route("chat", "POST", "2024-10-21"), True),
        (azure_path.Route("chat", "POST", "v1"), False),
        (azure_path.Route("chat_v1", "POST", "v1"), True),
        (azure_path.Route("chat_v1", "POST", None), True),
        (azure_path.Route("chat_v1", "POST", "2024-10-21"), False),
        (azure_path.Route("responses", "POST", "v1"), True),
        (azure_path.Route("responses", "POST", "preview"), False),
    ],
)
def test_the_api_version_is_checked_per_call(route: azure_path.Route, ok: bool) -> None:
    if ok:
        azure._version(route)
    else:
        error = refusal_of(azure._version, route)
        assert error.status == 400


def test_a_refusal_renders_in_azure_shape_and_mail_adds_the_error_header() -> None:
    mail = azure.render(Refused("Forbidden", "No.", 403), "req-1", mail=True)
    assert mail.status_code == 403
    assert mail.headers["x-ms-error-code"] == "Forbidden"
    assert mail.headers["x-ms-request-id"] == "req-1"
    assert json.loads(bytes(mail.body)) == {"error": {"code": "Forbidden", "message": "No."}}
    ai = azure.render(Refused("NotFound", "Gone.", 404), "req-2", mail=False)
    assert "x-ms-error-code" not in ai.headers


def test_the_echoed_request_id_is_sent_only_when_asked() -> None:
    headers = {"x-ms-return-client-request-id": "true", "x-ms-client-request-id": "abc"}
    call = _call(headers)
    assert azure._echo_headers(call) == {"x-ms-client-request-id": "abc"}
    assert azure._echo_headers(_call({"x-ms-client-request-id": "abc"})) == {}


def _call(headers: dict[str, str]) -> Any:
    request = Request("POST", "/emails:send", "", headers, b"", "req")
    return type("Fake", (), {"request": request})()


# Values: chat and responses bodies


def test_chat_messages_are_split_into_the_system_text_and_the_turns() -> None:
    body = {
        "messages": [
            {"role": "system", "content": "Be short."},
            {"role": "developer", "content": [{"type": "text", "text": "Plain."}]},
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
            {"role": "user", "content": [{"type": "text", "text": p} for p in ("A", "B")]},
        ],
    }  # fmt: skip
    prompt = azure_values.chat_prompt(body, CAP)
    assert prompt.system == "Be short.\n\nPlain."
    assert [(turn.role, turn.content) for turn in prompt.messages] == [
        ("user", "Hi"),
        ("assistant", "Hello"),
        ("user", "AB"),
    ]
    assert prompt.max_tokens == CAP


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"messages": []}, "messages must be a list"),
        ({"messages": ["x"]}, "Each message must be an object"),
        ({"messages": [{"role": "user", "content": "a", "name": "n"}]}, "may hold only"),
        ({"messages": [{"role": "tool", "content": "a"}]}, "Only system, developer"),
        ({"messages": [{"role": "user", "content": 3}]}, "must be text"),
        ({"messages": [{"role": "user", "content": []}]}, "must be text or a list"),
        ({"messages": [{"role": "user", "content": [{"type": "image_url"}]}]}, "Only text"),
        ({"messages": [{"role": "user", "content": [{"type": "text", "text": "a", "x": 1}]}]},
         "may hold only type and text"),  # fmt: skip
        ({"messages": [{"role": "system", "content": "s"}]}, "At least one user or assistant"),
        ({"messages": [{"role": "user", "content": "a\x00"}]}, "must be text"),
    ],
)  # fmt: skip
def test_bad_chat_messages_are_refused(body: dict[str, Any], message: str) -> None:
    error = refusal_of(azure_values.chat_prompt, body, CAP)
    assert message in error.message
    assert error.status == 400


@pytest.mark.parametrize("name", ["temperature", "tools", "store", "n", "logit_bias"])
def test_a_refused_field_that_is_set_is_refused_by_name(name: str) -> None:
    body = {"messages": [{"role": "user", "content": "a"}], name: 1}
    error = refusal_of(azure_values.chat_prompt, body, CAP)
    assert name in error.message and "not taken" in error.message


def test_a_refused_field_that_is_unset_is_allowed_and_an_unknown_one_is_not_built() -> None:
    body = {"messages": [{"role": "user", "content": "a"}], "tools": [], "store": False}
    assert azure_values.chat_prompt(body, CAP).max_tokens == CAP
    error = refusal_of(
        azure_values.chat_prompt, {"messages": [{"role": "user", "content": "a"}], "zz": 1}, CAP
    )
    assert "zz is not built" in error.message


@pytest.mark.parametrize(
    ("extra", "limit", "message"),
    [
        ({"max_tokens": 10}, 10, None),
        ({"max_completion_tokens": 7}, 7, None),
        ({"max_tokens": 1, "max_completion_tokens": 1}, None, "Set only one"),
        ({"max_tokens": True}, None, "whole number"),
        ({"max_tokens": 0}, None, "whole number"),
        ({"max_tokens": CAP + 1}, None, "at most"),
    ],
)
def test_the_answer_length_is_the_one_name_set_and_never_above_the_cap(
    extra: dict[str, Any], limit: int | None, message: str | None
) -> None:
    body = {"messages": [{"role": "user", "content": "a"}], **extra}
    if message is None:
        assert azure_values.chat_prompt(body, CAP).max_tokens == limit
    else:
        assert message in refusal_of(azure_values.chat_prompt, body, CAP).message


@pytest.mark.parametrize(
    ("body", "usage"),
    [
        ({}, False),
        ({"stream": True, "stream_options": {"include_usage": True}}, True),
        ({"stream": True, "stream_options": {}}, False),
    ],
)
def test_the_stream_usage_is_read_only_for_a_stream(body: dict[str, Any], usage: bool) -> None:
    assert azure_values.stream_usage(body) is usage


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"stream_options": {"include_usage": True}}, "only for a stream"),
        ({"stream": True, "stream_options": {"x": 1}}, "may only set include_usage"),
        ({"stream": True, "stream_options": {"include_usage": "yes"}}, "true or false"),
        ({"stream": True, "stream_options": "yes"}, "may only set include_usage"),
    ],
)
def test_bad_stream_options_are_refused(body: dict[str, Any], message: str) -> None:
    assert message in refusal_of(azure_values.stream_usage, body).message


def test_the_stream_flag_is_true_false_or_nothing() -> None:
    assert azure_values.wants_stream({}) is False
    assert azure_values.wants_stream({"stream": True}) is True
    assert "true or false" in refusal_of(azure_values.wants_stream, {"stream": "y"}).message


def test_the_model_name_is_required_text() -> None:
    assert azure_values.model_name({"model": "gpt-4o"}) == "gpt-4o"
    for bad in ({}, {"model": ""}, {"model": 3}, {"model": "a\x00"}):
        assert "model is required" in refusal_of(azure_values.model_name, bad).message


def test_responses_input_as_text_and_as_messages_with_instructions() -> None:
    text = azure_values.responses_prompt({"input": "Hi", "instructions": "Short."}, CAP)
    assert (text.system, [turn.content for turn in text.messages]) == ("Short.", ["Hi"])
    body = {
        "input": [
            {"role": "system", "content": "Be kind."},
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "A"}]},
            {"role": "assistant", "content": "B"},
        ],
        "max_output_tokens": 50,
        "store": False,
    }
    prompt = azure_values.responses_prompt(body, CAP)
    assert prompt.system == "Be kind."
    turns = [(turn.role, turn.content) for turn in prompt.messages]
    assert turns == [("user", "A"), ("assistant", "B")]
    assert prompt.max_tokens == 50


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"input": 3}, "input must be text"),
        ({"input": []}, "input must be text"),
        ({"input": ["x"]}, "Each input item must be an object"),
        ({"input": [{"role": "user", "content": "a", "id": "x"}]}, "may hold only"),
        ({"input": [{"type": "function_call", "role": "user"}]}, "Only message items"),
        ({"input": [{"role": "tool", "content": "a"}]}, "role must be"),
        ({"input": [{"role": "system", "content": "a"}]}, "At least one user or assistant"),
        ({"input": "a", "store": True}, "not stored"),
        ({"input": "a", "instructions": 3}, "instructions must be text"),
        ({"input": "a", "stream_options": {}}, "stream_options is not built"),
        ({"input": "a", "previous_response_id": "r"}, "not taken"),
    ],
)
def test_bad_responses_bodies_are_refused(body: dict[str, Any], message: str) -> None:
    assert message in refusal_of(azure_values.responses_prompt, body, CAP).message


def test_sse_framing_has_the_data_line_and_the_named_event() -> None:
    assert azure_values.sse_data({"a": 1}) == b'data: {"a": 1}\n\n'
    assert azure_values.sse_event("x.y", {"a": 1}) == b'event: x.y\ndata: {"a": 1}\n\n'


NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
MAIL_PATH = "/emails:send?api-version=2025-09-01"


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    yield data


def _http(raw_path: str) -> SimpleNamespace:
    """The parts of the HTTP request that the serve functions read."""
    path, _, query = raw_path.partition("?")
    return SimpleNamespace(
        scope={"raw_path": path.encode(), "query_string": query.encode()},
        method="POST",
        headers={},
        stream=lambda: _chunks(b"{}"),
    )


class _Begin:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _Sessions:
    def begin(self) -> _Begin:
        return _Begin()


class _UserSession:
    """Only the read of the app user that the AI take makes."""

    def __init__(self, user: object) -> None:
        self.user = user

    async def get(self, _model: object, _key: object) -> object:
        return self.user


def _signed_call(headers: dict[str, str], body: bytes = b"") -> Call:
    """A call whose signature checks stop before any key is read, so it has no session."""
    request = Request("POST", "/emails:send", "", headers, body, "req-1")
    return Call(request, None, SimpleNamespace(), NOW)  # type: ignore[arg-type]  # fake


SIGNATURE = "HMAC-SHA256 SignedHeaders=x-ms-date;host;x-ms-content-sha256&Signature=YWJj"


async def test_an_hmac_header_that_is_not_a_signature_is_refused() -> None:
    header = "HMAC-SHA256 nothing-signed"
    with pytest.raises(Refused) as caught:
        await azure_common.hmac_key(_signed_call({"authorization": header}), header)
    assert "not an HMAC signature" in caught.value.message


async def test_a_body_that_does_not_match_its_hash_is_refused() -> None:
    headers = {"x-ms-content-sha256": "not-the-hash", "authorization": SIGNATURE}
    with pytest.raises(Refused) as caught:
        await azure_common.hmac_key(_signed_call(headers, b"{}"), SIGNATURE)
    assert "x-ms-content-sha256" in caught.value.message


async def test_a_signed_call_with_no_host_header_is_refused() -> None:
    headers = {
        "x-ms-content-sha256": azure_common.content_hash(b"{}"),
        "x-ms-date": format_datetime(NOW, usegmt=True),
        "authorization": SIGNATURE,
    }
    with pytest.raises(Refused) as caught:
        await azure_common.hmac_key(_signed_call(headers, b"{}"), SIGNATURE)
    assert "host header" in caught.value.message


async def test_a_serve_error_is_answered_without_its_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(*_args: Any) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(azure, "answer", broken)
    response = await azure.serve(
        _http(MAIL_PATH),  # type: ignore[arg-type]  # fake
        "req-1",
        _Sessions(),  # type: ignore[arg-type]  # fake
        SimpleNamespace(),  # type: ignore[arg-type]  # fake
        None,
        None,
        AzureMailaiSettings(),
    )
    assert response.status_code == 500
    assert b"secret detail" not in bytes(response.body)


async def test_a_database_error_in_a_call_is_answered_as_a_bad_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def bad_store(*_args: Any) -> None:
        raise DataError("INSERT", {}, Exception("value"))

    monkeypatch.setattr(azure, "answer", bad_store)
    response = await azure.serve(
        _http(MAIL_PATH),  # type: ignore[arg-type]  # fake
        "req-2",
        _Sessions(),  # type: ignore[arg-type]  # fake
        SimpleNamespace(),  # type: ignore[arg-type]  # fake
        None,
        None,
        AzureMailaiSettings(),
    )
    assert response.status_code == 400
    assert json.loads(bytes(response.body))["error"]["code"] == "BadRequest"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (403, ("PermissionDenied", 403)),
        (429, ("TooManyRequests", 429)),
        (404, ("ServiceUnavailable", 503)),
        (500, ("ServiceUnavailable", 503)),
    ],
)
async def test_the_apps_refusals_keep_their_meaning_in_azure_shape(
    monkeypatch: pytest.MonkeyPatch, status: int, expected: tuple[str, int]
) -> None:
    async def take(*_args: Any) -> None:
        raise HTTPException(status, "The app says no.")

    monkeypatch.setattr(app_ai, "take", take)
    user_id = uuid4()
    caller = Caller("acs-ai", None, None, cloud=azure_common.KIND_AI, ai_prefix="fake")
    caller = dataclasses.replace(caller, ai_user_id=user_id)
    call = Call(
        Request("POST", "/openai/deployments/fake/chat/completions", "", {}, b"", "r"),
        _UserSession(SimpleNamespace(id=user_id)),  # type: ignore[arg-type]  # fake
        SimpleNamespace(),  # type: ignore[arg-type]  # fake
        NOW,
    )
    with pytest.raises(Refused) as caught:
        await azure_ai.answer_text(call, caller, None, Prompt("", [], 1))
    assert (caught.value.code, caught.value.status) == expected
