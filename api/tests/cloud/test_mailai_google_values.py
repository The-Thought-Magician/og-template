"""The JSON of the Vertex AI text calls: what is read, what is refused, and what is answered."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.mailai import google_values as values
from app.platforms.ai_text import Message, Prompt, Tokens

NOW = datetime(2027, 1, 1, 12, 0, 5, 250000, tzinfo=UTC)
CAP = 4096


def refusal(body: Any, cap: int = CAP) -> tuple[str, int, str]:
    with pytest.raises(Refused) as caught:
        values.prompt_of(body, cap)
    return caught.value.code, caught.value.status, caught.value.message


def text(value: str, role: str | None = "user") -> dict[str, Any]:
    item: dict[str, Any] = {"parts": [{"text": value}]}
    if role is not None:
        item["role"] = role
    return item


def test_a_plain_request_becomes_the_prompt_of_the_app() -> None:
    body = {
        "contents": [text("hi"), text("answer", "model"), text("again")],
        "systemInstruction": {"parts": [{"text": "be brief"}]},
        "generationConfig": {"maxOutputTokens": 100},
    }
    assert values.prompt_of(body, CAP) == Prompt(
        "be brief",
        [Message("user", "hi"), Message("assistant", "answer"), Message("user", "again")],
        100,
    )


def test_a_missing_role_is_user_and_text_parts_join_in_order() -> None:
    body = {"contents": [{"parts": [{"text": "a"}, {"text": "b"}]}]}
    prompt = values.prompt_of(body, CAP)
    assert prompt.messages == [Message("user", "ab")]
    assert prompt.system == ""
    assert prompt.max_tokens == CAP


def test_a_system_instruction_with_a_role_is_read_too() -> None:
    system = {"role": "user", "parts": [{"text": "s"}]}
    body = {"contents": [text("x")], "systemInstruction": system}
    assert values.prompt_of(body, CAP).system == "s"


@pytest.mark.parametrize("field", sorted(values.NOT_BUILT))
def test_a_field_that_is_not_built_is_refused_by_name(field: str) -> None:
    body = {"contents": [text("x")], field: {}}
    code, status, message = refusal(body)
    assert (code, status) == ("INVALID_ARGUMENT", 400)
    assert message == f"The field {field} is not built on this server."


def test_an_unknown_field_is_refused_without_its_name() -> None:
    code, _, message = refusal({"contents": [text("x")], "made_up": 1})
    assert code == "INVALID_ARGUMENT"
    assert "made_up" not in message


@pytest.mark.parametrize(
    "body",
    [
        {"contents": []},
        {"contents": "hi"},
        {},
        {"contents": [text("x")], "systemInstruction": {"parts": [{"text": "s"}], "x": 1}},
        {"contents": [text("x")], "systemInstruction": {"role": "tool", "parts": [{"text": "s"}]}},
        {"contents": [text("x")], "systemInstruction": "s"},
    ],
)
def test_a_bad_shape_is_refused(body: Any) -> None:
    assert refusal(body)[0] == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    "content",
    [
        "not an object",
        {"parts": [{"text": "x"}], "extra": 1},
        {"role": "tool", "parts": [{"text": "x"}]},
        {"role": ["user"], "parts": [{"text": "x"}]},
        {"parts": []},
        {"parts": "x"},
        {"parts": [{"inlineData": {"mimeType": "image/png", "data": "AA=="}}]},
        {"parts": [{"text": "x", "thought": True}]},
        {"parts": [{"text": 5}]},
        {"parts": [{"text": ""}]},
    ],
)
def test_a_content_that_is_not_text_is_refused(content: Any) -> None:
    assert refusal({"contents": [content]})[0] == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    "config",
    [
        "not an object",
        {"temperature": 0.2},
        {"maxOutputTokens": 0},
        {"maxOutputTokens": CAP + 1},
        {"maxOutputTokens": True},
        {"maxOutputTokens": "10"},
    ],
)
def test_a_generation_config_that_is_not_built_is_refused(config: Any) -> None:
    assert refusal({"contents": [text("x")], "generationConfig": config})[0] == "INVALID_ARGUMENT"


def test_the_cap_of_output_tokens_is_the_setting_not_a_constant() -> None:
    body = {"contents": [text("x")], "generationConfig": {"maxOutputTokens": 50}}
    assert values.prompt_of(body, 50).max_tokens == 50
    assert refusal(body, cap=49)[0] == "INVALID_ARGUMENT"


def test_a_body_that_is_not_json_is_refused_without_the_parser_message() -> None:
    with pytest.raises(Refused) as caught:
        values.parse(b'{"contents": [secret-value')
    assert caught.value.code == "INVALID_ARGUMENT"
    assert "secret-value" not in caught.value.message


def test_a_body_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(Refused):
        values.parse(b"[1, 2]")


def test_a_body_that_is_deeply_nested_is_refused() -> None:
    with pytest.raises(Refused):
        values.parse(b"[" * 100000)


def test_parse_reads_a_json_object() -> None:
    assert values.parse(b'{"contents": []}') == {"contents": []}


def test_the_time_is_in_google_form() -> None:
    assert values.stamp(NOW) == "2027-01-01T12:00:05.250000Z"


def test_a_last_frame_carries_the_stop_reason_and_the_counts() -> None:
    frame = values.frame("done", "length", Tokens(3, 4), "gemini-x", "req-1", NOW)
    assert frame == {
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": "done"}]},
                "index": 0,
                "finishReason": "MAX_TOKENS",
            }
        ],
        "modelVersion": "gemini-x",
        "responseId": "req-1",
        "createTime": "2027-01-01T12:00:05.250000Z",
        "usageMetadata": {
            "promptTokenCount": 3,
            "candidatesTokenCount": 4,
            "totalTokenCount": 7,
        },
    }


def test_a_piece_has_no_stop_reason_and_no_counts() -> None:
    frame = values.frame("a", None, None, "m", "r", NOW)
    assert "finishReason" not in frame["candidates"][0]
    assert "usageMetadata" not in frame


@pytest.mark.parametrize(
    ("stop", "word"), [("end", "STOP"), ("length", "MAX_TOKENS"), ("other", "OTHER")]
)
def test_each_stop_reason_has_its_google_word(stop: str, word: str) -> None:
    frame = values.frame("", stop, None, "m", "r", NOW)  # type: ignore[arg-type]
    assert frame["candidates"][0]["finishReason"] == word


def test_an_event_is_a_data_line_and_a_blank_line() -> None:
    raw = values.event({"a": 1})
    assert raw == b'data: {"a": 1}\n\n'
    assert json.loads(raw[len(b"data: ") :].strip()) == {"a": 1}


def test_an_error_event_holds_google_s_error_object() -> None:
    raw = values.error_event(503, "UNAVAILABLE", "Try again.")
    assert json.loads(raw[len(b"data: ") :].strip()) == {
        "error": {"code": 503, "message": "Try again.", "status": "UNAVAILABLE"}
    }
