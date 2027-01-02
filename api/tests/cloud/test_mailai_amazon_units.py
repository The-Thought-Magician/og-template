"""Amazon mail and AI calls, without a database: the frames, the bodies, the refusals and the
claims of each service. The calls over the server's routes are in test_mailai_amazon_calls.py."""

import base64
import json
import struct
import zlib
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DataError

from app.cloud.call import Refused
from app.cloud.mailai import (
    amazon,
    amazon_ai,
    amazon_bedrock,
    amazon_refused,
    amazon_ses,
    amazon_ses_v1,
    amazon_stream,
)
from app.cloud.topics import amazon_form
from app.platforms.ai_text import Prompt, Reply, Tokens


def _auth(service: str) -> str:
    scope = f"AKID/20270101/us-east-1/{service}/aws4_request"
    return f"AWS4-HMAC-SHA256 Credential={scope}, SignedHeaders=host"


SES_AUTH = _auth("ses")
BEDROCK_AUTH = _auth("bedrock")
SNS_AUTH = _auth("sns")


def refused_code(work: object) -> str:
    assert callable(work)
    with pytest.raises(Refused) as caught:
        work()
    return caught.value.code


def parse_frame(data: bytes) -> tuple[dict[str, str], bytes]:
    """Checks both CRCs of one frame and returns its string headers and payload."""
    total, head_len = struct.unpack(">II", data[:8])
    assert struct.unpack(">I", data[8:12])[0] == zlib.crc32(data[:8])
    assert len(data) == total
    assert struct.unpack(">I", data[-4:])[0] == zlib.crc32(data[:-4])
    headers: dict[str, str] = {}
    pos, end = 12, 12 + head_len
    while pos < end:
        name_len = data[pos]
        name = data[pos + 1 : pos + 1 + name_len].decode()
        pos += 1 + name_len
        assert data[pos] == amazon_stream.STRING
        value_len = struct.unpack(">H", data[pos + 1 : pos + 3])[0]
        headers[name] = data[pos + 3 : pos + 3 + value_len].decode()
        pos += 3 + value_len
    return headers, data[end : total - 4]


def test_frame_has_valid_crcs_and_headers() -> None:
    headers, payload = parse_frame(amazon_stream.frame({":event-type": "chunk"}, b"{}"))
    assert headers == {":event-type": "chunk"}
    assert payload == b"{}"


def test_chunk_carries_base64_json() -> None:
    headers, payload = parse_frame(amazon_stream.chunk({"type": "message_stop"}))
    assert headers[":event-type"] == "chunk"
    inner = json.loads(base64.b64decode(json.loads(payload)["bytes"]))
    assert inner == {"type": "message_stop"}


def test_failure_frame_is_an_exception() -> None:
    headers, payload = parse_frame(amazon_stream.failure("modelStreamErrorException", "x"))
    assert headers[":message-type"] == "exception"
    assert headers[":exception-type"] == "modelStreamErrorException"
    assert json.loads(payload) == {"message": "x"}


def test_usage_is_zero_when_the_provider_did_not_say() -> None:
    reply = Reply("hi", None, "end")
    assert amazon_stream.usage_of(reply)["usage"]["totalTokens"] == 0


def test_usage_adds_up() -> None:
    reply = Reply("hi", Tokens(3, 4), "end")
    assert amazon_stream.usage_of(reply)["usage"] == {
        "inputTokens": 3,
        "outputTokens": 4,
        "totalTokens": 7,
    }


def test_converse_prompt_reads_text_and_system() -> None:
    body = {
        "system": [{"text": "Be short."}],
        "messages": [{"role": "user", "content": [{"text": "Hi"}]}],
        "inferenceConfig": {"maxTokens": 20},
    }
    prompt = amazon_bedrock.converse_prompt(body)
    assert prompt.system == "Be short."
    assert prompt.max_tokens == 20
    assert prompt.messages[0].content == "Hi"


def test_converse_default_max_tokens() -> None:
    body = {"messages": [{"role": "user", "content": [{"text": "Hi"}]}]}
    assert amazon_bedrock.converse_prompt(body).max_tokens == 4096


ok_body = {"messages": [{"role": "user", "content": [{"text": "a"}]}]}


@pytest.mark.parametrize(
    "body",
    [
        {"messages": [{"role": "user", "content": [{"image": {}}]}]},
        {"messages": [{"role": "user", "content": [{"text": "a", "cachePoint": {}}]}]},
        {"messages": [{"role": "system", "content": [{"text": "a"}]}]},
        {"messages": [{"role": "user", "content": [{"text": "a"}]}], "toolConfig": {}},
        {**ok_body, "inferenceConfig": {"temperature": 0}},
        {**ok_body, "inferenceConfig": {"maxTokens": 9999}},
        {**ok_body, "inferenceConfig": {"maxTokens": 0}},
        {"messages": [{"role": "user", "content": [{"text": "a"}]}], "mystery": 1},
        {"messages": []},
    ],
)
def test_converse_refuses_what_the_app_cannot_carry(body: dict) -> None:
    assert refused_code(lambda: amazon_bedrock.converse_prompt(body)) == "ValidationException"


def test_invoke_prompt_takes_the_anthropic_body() -> None:
    body = {
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": 50,
        "system": "Short.",
        "messages": [{"role": "user", "content": [{"type": "text", "text": "Hi"}]}],
    }
    prompt = amazon_bedrock.invoke_prompt("us.anthropic.claude-sonnet", body)
    assert isinstance(prompt, Prompt)
    assert (prompt.system, prompt.max_tokens) == ("Short.", 50)


def test_invoke_refuses_other_families_and_sampling() -> None:
    body = {
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": 5,
        "messages": [{"role": "user", "content": "Hi"}],
    }
    assert refused_code(lambda: amazon_bedrock.invoke_prompt("amazon.titan-text", body)) == (
        "ValidationException"
    )
    with_top_k = {**body, "top_k": 3}
    assert refused_code(lambda: amazon_bedrock.invoke_prompt("anthropic.x", with_top_k)) == (
        "ValidationException"
    )
    assert (
        refused_code(
            lambda: amazon_bedrock.invoke_prompt("anthropic.x", {**body, "anthropic_version": "v0"})
        )
        == "ValidationException"
    )


def test_served_model_is_the_providers_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    call = SimpleNamespace(settings=SimpleNamespace(ai_text_provider="fake"))
    monkeypatch.setattr(amazon_ai, "model_of", lambda provider: f"{provider}-1")
    assert amazon_ai.served_model(call) == "fake-1"  # type: ignore[arg-type]
    monkeypatch.setattr(amazon_ai, "model_of", lambda provider: "")
    assert refused_code(lambda: amazon_ai.served_model(call)) == "InternalServerException"  # type: ignore[arg-type]


def test_limits_are_whole_numbers_in_range() -> None:
    assert amazon_bedrock._limit(1, "max_tokens") == 1
    for bad in (0, -1, True, 1.5, "3", None, 10**9):
        assert refused_code(lambda bad=bad: amazon_bedrock._limit(bad, "max_tokens")) == (
            "ValidationException"
        )


def test_bedrock_routes_name_the_refusal() -> None:
    assert "count" in amazon_refused.bedrock_route("/model/x/count-tokens").message.lower()
    assert "Guardrails" in amazon_refused.bedrock_route("/guardrail/x/version/1/apply").message
    assert "Asynchronous" in amazon_refused.bedrock_route("/async-invoke").message
    assert "not served" in amazon_refused.bedrock_route("/other").message


def test_claims_follow_the_service_in_the_scope() -> None:
    assert amazon.matches("/v2/email/outbound-emails", "", {"authorization": SES_AUTH})
    assert amazon.matches("/", "", {"authorization": SES_AUTH})
    assert amazon.matches("/model/x/converse", "", {"authorization": BEDROCK_AUTH})
    assert amazon.matches("/v2/email/account", "", {})  # refused later, in the service's words
    assert not amazon.matches("/", "", {"authorization": SNS_AUTH})
    assert not amazon.matches("/model/x/converse", "", {"authorization": SES_AUTH})
    assert not amazon.matches("/queue/x", "", {"authorization": SES_AUTH})


def test_json_error_shape() -> None:
    response = amazon.render(Refused("BadRequestException", "No.", 400), "rid")
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "BadRequestException"
    assert json.loads(bytes(response.body)) == {"message": "No."}


def test_xml_error_shape_is_sender_fault() -> None:
    response = amazon.render(Refused("MessageRejected", "No & no.", 400), "rid", xml=True)
    text = bytes(response.body).decode()
    assert "<Type>Sender</Type>" in text
    assert "<Code>MessageRejected</Code>" in text
    assert "No &amp; no." in text
    assert "<RequestId>rid</RequestId>" in text


def test_ses_v2_simple_email_is_read() -> None:
    email = amazon_ses.email_of(
        {
            "FromEmailAddress": "ops@example.org",
            "Destination": {"ToAddresses": ["a@example.net"]},
            "Content": {"Simple": {"Subject": {"Data": "S"}, "Body": {"Text": {"Data": "T"}}}},
        }
    )
    assert (email.sender, email.to, email.subject, email.text) == (
        "ops@example.org",
        "a@example.net",
        "S",
        "T",
    )


SIMPLE_TEXT = {"Text": {"Data": "T"}}


@pytest.mark.parametrize(
    "change",
    [
        {"Destination": {"ToAddresses": ["a@x.net"], "CcAddresses": ["b@x.net"]}},
        {"Destination": {"ToAddresses": ["a@x.net", "b@x.net"]}},
        {"Content": {"Raw": {"Data": "x"}}},
        {"Content": {"Template": {"TemplateName": "t"}}},
        {"Content": {"Simple": {"Subject": {"Data": "S"}, "Body": {"Html": {"Data": "h"}}}}},
        {"Content": {"Simple": {"Subject": {"Data": "S", "Charset": "X"}, "Body": SIMPLE_TEXT}}},
        {"Content": {"Simple": {"Subject": {"Data": "S"}, "Body": SIMPLE_TEXT, "Headers": [1]}}},
        {"ReplyToAddresses": ["r@x.net"]},
        {"ConfigurationSetName": "c"},
    ],
)
def test_ses_v2_refuses_what_the_sender_cannot_carry(change: dict) -> None:
    body = {
        "FromEmailAddress": "ops@example.org",
        "Destination": {"ToAddresses": ["a@example.net"]},
        "Content": {"Simple": {"Subject": {"Data": "S"}, "Body": {"Text": {"Data": "T"}}}},
    }
    body |= change
    assert refused_code(lambda: amazon_ses.email_of(body)) == "BadRequestException"


def test_ses_v1_form_is_read_with_the_sns_decoder() -> None:
    form = (
        "Action=SendEmail&Source=ops%40example.org"
        "&Destination.ToAddresses.member.1=a%40example.net"
        "&Message.Subject.Data=S&Message.Body.Text.Data=T"
    )
    action, params = amazon_form.decode(form)
    email = amazon_ses_v1.email_of(params)
    assert action == "SendEmail"
    assert (email.sender, email.to, email.subject, email.text) == (
        "ops@example.org",
        "a@example.net",
        "S",
        "T",
    )


def test_ses_v1_refuses_raw_and_templates_by_name() -> None:
    assert amazon_refused.ses_v1_action("SendRawEmail") is not None
    assert amazon_refused.ses_v1_action("SendTemplatedEmail") is not None
    assert amazon_refused.ses_v1_action("SendEmail") is None
    assert amazon_refused.ses_v1_unknown().code == "InvalidAction"


class _Begin:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _Sessions:
    def begin(self) -> _Begin:
        return _Begin()


async def _body(data: bytes) -> AsyncIterator[bytes]:
    yield data


def _serve_http(raw_path: str) -> SimpleNamespace:
    return SimpleNamespace(
        scope={"raw_path": raw_path.encode(), "query_string": b""},
        method="POST",
        headers={},
        stream=lambda: _body(b"{}"),
    )


@pytest.mark.parametrize(
    ("error", "status"),
    [(DataError("INSERT", {}, Exception("value")), 400), (RuntimeError("secret detail"), 500)],
)
async def test_a_failed_call_is_answered_without_its_detail(
    monkeypatch: pytest.MonkeyPatch, error: Exception, status: int
) -> None:
    async def failing(*_args: object) -> None:
        raise error

    monkeypatch.setattr(amazon, "answer", failing)
    response = await amazon.serve(
        _serve_http("/model/anthropic.claude-x/converse"),  # type: ignore[arg-type]  # fake
        "req-1",
        _Sessions(),  # type: ignore[arg-type]  # fake
        SimpleNamespace(),  # type: ignore[arg-type]  # fake
    )
    assert response.status_code == status
    assert b"secret detail" not in bytes(response.body)
