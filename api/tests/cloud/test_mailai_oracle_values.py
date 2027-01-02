"""The bodies of the Oracle mail and AI calls, read and refused field by field.

No network, no database.
"""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.mailai import oracle_ai, oracle_mail
from app.cloud.mailai import oracle_values as values
from app.platforms.ai_text import Reply, Tokens

NOW = datetime(2027, 1, 1, 12, 0, 0, 123456, tzinfo=UTC)
COMPARTMENT = "ocid1.compartment.oc1..aaaa"


def mail_body(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "sender": {
            "senderAddress": {"email": "ops@example.org", "name": "Ops"},
            "compartmentId": COMPARTMENT,
        },
        "recipients": {"to": [{"email": "ann@example.net", "name": "Ann"}]},
        "subject": "Hello",
        "bodyText": "Text.",
    }
    body.update(changes)
    return body


def chat_body(**changes: Any) -> dict[str, Any]:
    request: dict[str, Any] = {
        "apiFormat": "GENERIC",
        "messages": [{"role": "USER", "content": [{"type": "TEXT", "text": "Hi"}]}],
    }
    body: dict[str, Any] = {
        "compartmentId": COMPARTMENT,
        "servingMode": {"servingType": "ON_DEMAND", "modelId": "cohere.command-r"},
        "chatRequest": request,
    }
    body.update(changes)
    return body


def refused_code(call: Any, *args: Any) -> str:
    with pytest.raises(Refused) as caught:
        call(*args)
    return caught.value.message


# Email: what is carried.


def test_a_plain_email_is_read_as_one_email() -> None:
    mail = oracle_mail.parse(mail_body())
    assert mail.sender == "Ops <ops@example.org>"
    assert mail.address == "ops@example.org"
    assert mail.to == "Ann <ann@example.net>"
    assert mail.subject == "Hello"
    assert mail.text == "Text."


def test_a_name_is_optional_and_unset_fields_are_not_refused() -> None:
    body = mail_body(
        bodyHtml="",
        replyTo=[],
        headerFields={},
        messageId=None,
        recipients={"to": [{"email": "ann@example.net"}], "cc": [], "bcc": None},
        sender={"senderAddress": {"email": "ops@example.org"}, "compartmentId": COMPARTMENT},
    )
    mail = oracle_mail.parse(body)
    assert mail.sender == "ops@example.org"
    assert mail.to == "ann@example.net"


# Email: what is refused, each with its sentence.


@pytest.mark.parametrize(
    ("changes", "sentence"),
    [
        ({"messageId": "a@b"}, oracle_mail.NOT_CARRIED["messageId"]),
        ({"bodyHtml": "<p>x</p>"}, oracle_mail.NOT_CARRIED["bodyHtml"]),
        ({"replyTo": [{"email": "r@example.net"}]}, oracle_mail.NOT_CARRIED["replyTo"]),
        ({"headerFields": {"x-a": "b"}}, oracle_mail.NOT_CARRIED["headerFields"]),
        (
            {"recipients": {"to": [{"email": "a@example.net"}], "cc": [{"email": "c@x.net"}]}},
            oracle_mail.NOT_CARRIED_RECIPIENTS["cc"],
        ),
        (
            {"recipients": {"to": [{"email": "a@example.net"}], "bcc": [{"email": "c@x.net"}]}},
            oracle_mail.NOT_CARRIED_RECIPIENTS["bcc"],
        ),
    ],
)
def test_a_field_the_mail_sender_cannot_carry_is_refused(
    changes: dict[str, Any], sentence: str
) -> None:
    assert refused_code(oracle_mail.parse, mail_body(**changes)) == sentence


@pytest.mark.parametrize(
    "changes",
    [
        {"recipients": {"to": []}},
        {"recipients": {"to": [{"email": "a@example.net"}, {"email": "b@example.net"}]}},
        {"recipients": {}},
        {"recipients": {"to": [{"email": "a@example.net", "extra": 1}]}},
        {"recipients": {"to": ["a@example.net"]}},
        {"recipients": {"to": [{"email": "Ann <ann@example.net>"}]}},
        {"recipients": {"to": [{"email": "ann@example.net", "name": 5}]}},
        {"recipients": {"to": [{"email": "ann@example.net", "name": "A\x00"}]}},
        {"recipients": {"to": [{"name": "Ann"}]}},
        {"recipients": {"to": [{"email": "noatsign"}]}},
        {"recipients": {"to": [{"email": "ann@example.net"}], "extra": 1}},
        {"subject": ""},
        {"subject": "a\x00b"},
        {"bodyText": None},
        {"bodyText": "x\x00"},
        {"unknownField": 1},
        {"sender": None},
        {"sender": {"senderAddress": {"email": "ops@example.org"}, "compartmentId": "x"}},
        {"sender": {"senderAddress": {"email": "ops@example.org"}}},
        {"sender": {"senderAddress": {"email": "ops@example.org"}, "compartmentId": "ocid1.x"}},
        {"x": 1},
        {"sender": {"senderAddress": "ops@example.org", "compartmentId": COMPARTMENT}},
        {
            "sender": {
                "senderAddress": {"email": "ops@example.org", "name": "A\x00"},
                "compartmentId": COMPARTMENT,
            }
        },  # noqa: E501
        {
            "sender": {
                "senderAddress": {"email": "ops@example.org\nBcc: x@y.z"},
                "compartmentId": COMPARTMENT,
            }
        },  # noqa: E501
    ],
)
def test_a_bad_mail_body_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(Refused) as caught:
        oracle_mail.parse(mail_body(**changes))
    assert caught.value.status == 400
    assert caught.value.code == values.INVALID


# AI: what is carried.


def test_a_chat_call_becomes_a_prompt_with_the_system_text_apart() -> None:
    body = chat_body(
        chatRequest={
            "apiFormat": "GENERIC",
            "maxTokens": 10,
            "isStream": False,
            "messages": [
                {"role": "SYSTEM", "content": [{"type": "TEXT", "text": "Be brief."}]},
                {
                    "role": "USER",
                    "content": [
                        {"type": "TEXT", "text": "One"},
                        {"type": "TEXT", "text": "Two"},
                    ],
                },
                {"role": "ASSISTANT", "content": [{"type": "TEXT", "text": "Ok"}]},
            ],
        }
    )
    chat = oracle_ai.parse(body, cap=4096)
    assert chat.model == "cohere.command-r"
    assert chat.prompt.system == "Be brief."
    assert chat.prompt.max_tokens == 10
    assert [(m.role, m.content) for m in chat.prompt.messages] == [
        ("user", "One\nTwo"),
        ("assistant", "Ok"),
    ]


def test_max_tokens_defaults_to_the_cap_and_a_larger_one_is_refused() -> None:
    assert oracle_ai.parse(chat_body(), cap=77).prompt.max_tokens == 77
    with pytest.raises(Refused) as caught:
        oracle_ai.parse(chat_body(chatRequest={**chat_body()["chatRequest"], "maxTokens": 78}), 77)
    assert caught.value.status == 400


@pytest.mark.parametrize("value", [0, -1, True, "10", 1.5])
def test_max_tokens_must_be_a_whole_number_in_range(value: Any) -> None:
    request = {**chat_body()["chatRequest"], "maxTokens": value}
    with pytest.raises(Refused):
        oracle_ai.parse(chat_body(chatRequest=request), 100)


# AI: what is refused.


@pytest.mark.parametrize(
    ("changes", "sentence_part"),
    [
        ({"servingMode": {"servingType": "DEDICATED", "modelId": "m"}}, "ON_DEMAND"),
        ({"servingMode": {"servingType": "ON_DEMAND", "modelId": ""}}, "modelId is required"),
        ({"servingMode": {"servingType": "ON_DEMAND", "modelId": "m", "x": 1}}, "x is not served"),
        ({"servingMode": None}, "servingMode is required"),
        ({"chatRequest": {**chat_body()["chatRequest"], "apiFormat": "COHERE"}}, "GENERIC"),
        ({"chatRequest": {"messages": chat_body()["chatRequest"]["messages"]}}, "GENERIC"),
        ({"chatRequest": {**chat_body()["chatRequest"], "isStream": True}}, "Streaming"),
        ({"chatRequest": {**chat_body()["chatRequest"], "temperature": 0}}, "temperature"),
        ({"chatRequest": {**chat_body()["chatRequest"], "tools": [{}]}}, "tools"),
        ({"chatRequest": {**chat_body()["chatRequest"], "zzz": 1}}, "zzz is not served"),
        ({"chatRequest": None}, "chatRequest is required"),
        ({"compartmentId": None}, "compartmentId is required"),
        ({"other": 1}, "other is not served"),
    ],
)
def test_a_chat_field_the_provider_cannot_take_is_refused(
    changes: dict[str, Any], sentence_part: str
) -> None:
    with pytest.raises(Refused) as caught:
        oracle_ai.parse(chat_body(**changes), cap=4096)
    assert sentence_part in caught.value.message


@pytest.mark.parametrize(
    "messages",
    [
        None,
        [],
        ["hi"],
        [{"role": "TOOL", "content": [{"type": "TEXT", "text": "x"}]}],
        [{"role": "USER", "content": []}],
        [{"role": "USER"}],
        [{"role": "USER", "content": [{"type": "IMAGE", "imageUrl": "x"}]}],
        [{"role": "USER", "content": [{"type": "TEXT", "text": "x", "extra": 1}]}],
        [{"role": "USER", "content": [{"type": "TEXT", "text": ""}]}],
        [{"role": "USER", "content": [{"type": "TEXT", "text": "x"}], "extra": 1}],
        [
            {"role": "USER", "content": [{"type": "TEXT", "text": "x"}]},
            {"role": "SYSTEM", "content": [{"type": "TEXT", "text": "late"}]},
        ],
        [{"role": "SYSTEM", "content": [{"type": "TEXT", "text": "only"}]}],
    ],
)
def test_a_bad_message_list_is_refused(messages: Any) -> None:
    request = {**chat_body()["chatRequest"], "messages": messages}
    with pytest.raises(Refused) as caught:
        oracle_ai.parse(chat_body(chatRequest=request), cap=4096)
    assert caught.value.status == 400


def test_a_nul_in_a_message_text_is_refused() -> None:
    messages = [{"role": "USER", "content": [{"type": "TEXT", "text": "a\x00"}]}]
    request = {**chat_body()["chatRequest"], "messages": messages}
    with pytest.raises(Refused):
        oracle_ai.parse(chat_body(chatRequest=request), cap=4096)


# The answers.


def test_a_chat_answer_names_the_model_that_answered_and_counts_tokens() -> None:
    reply = Reply("Hello.", Tokens(input=3, output=2), "end")
    out = oracle_ai.result(reply, "the-real-model", NOW)
    assert out["modelId"] == "the-real-model"
    assert out["modelVersion"] == "the-real-model"
    chat = out["chatResponse"]
    assert chat["apiFormat"] == "GENERIC"
    assert chat["timeCreated"] == "2027-01-01T12:00:00.123Z"
    assert chat["choices"] == [
        {
            "index": 0,
            "message": {"role": "ASSISTANT", "content": [{"type": "TEXT", "text": "Hello."}]},
            "finishReason": "stop",
        }
    ]
    assert chat["usage"] == {"promptTokens": 3, "completionTokens": 2, "totalTokens": 5}


@pytest.mark.parametrize(
    ("stop", "finish"), [("end", "stop"), ("length", "length"), ("other", "other")]
)
def test_the_stop_reason_is_mapped(stop: str, finish: str) -> None:
    out = oracle_ai.result(Reply("x", None, stop), "m", NOW)  # type: ignore[arg-type]
    assert out["chatResponse"]["choices"][0]["finishReason"] == finish
    assert "usage" not in out["chatResponse"]


def test_the_response_shapes_carry_the_request_id() -> None:
    answered = values.answer({"a": 1}, "req-1")
    assert answered.status_code == 200
    assert answered.headers["opc-request-id"] == "req-1"
    assert json.loads(bytes(answered.body)) == {"a": 1}

    refused = values.error(Refused("InvalidParameter", "bad", 400), "req-2")
    assert refused.status_code == 400
    assert refused.headers["opc-request-id"] == "req-2"
    assert json.loads(bytes(refused.body)) == {"code": "InvalidParameter", "message": "bad"}


def test_the_time_is_utc_with_milliseconds() -> None:
    assert values.stamp(NOW) == "2027-01-01T12:00:00.123Z"
