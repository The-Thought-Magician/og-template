"""Bedrock's request bodies, read without a server: each part the app cannot carry is refused with
its own sentence, before any request is taken."""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.mailai import amazon_bedrock, amazon_refused
from app.cloud.mailai.amazon_bedrock import ANTHROPIC_VERSION

CONVERSE_OK: dict[str, Any] = {"messages": [{"role": "user", "content": [{"text": "Hi"}]}]}
INVOKE_OK: dict[str, Any] = {
    "anthropic_version": ANTHROPIC_VERSION,
    "max_tokens": 10,
    "messages": [{"role": "user", "content": "Hi"}],
}


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        ({**CONVERSE_OK, "inferenceConfig": 3}, "inferenceConfig must be an object."),
        ({**CONVERSE_OK, "system": "Be kind."}, "system must be a list of text blocks."),
        ({"messages": [3]}, "Each message is an object with a role and content."),
        ({"messages": [{"role": "user", "content": ""}]}, "content is required."),
        ({"messages": [{"role": "user", "content": [3]}]}, amazon_refused.TEXT_ONLY),
    ],
)
def test_converse_refuses_what_the_app_cannot_carry(body: dict[str, Any], sentence: str) -> None:
    with pytest.raises(Refused) as caught:
        amazon_bedrock.converse_prompt(body)
    assert caught.value.message == sentence


@pytest.mark.parametrize(
    "content",
    [
        [{"type": "image", "text": "x"}],
        [3],
    ],
)
def test_invoke_takes_only_text_blocks(content: list[Any]) -> None:
    body = {**INVOKE_OK, "messages": [{"role": "user", "content": content}]}
    with pytest.raises(Refused) as caught:
        amazon_bedrock.invoke_prompt("anthropic.claude-x", body)
    assert caught.value.message == amazon_refused.TEXT_ONLY


def test_invoke_reads_the_anthropic_body_and_its_limit() -> None:
    prompt = amazon_bedrock.invoke_prompt("anthropic.claude-x", INVOKE_OK)
    assert prompt.max_tokens == 10
    assert prompt.messages[0].content == "Hi"


def test_a_bidirectional_stream_is_refused_by_name() -> None:
    refusal = amazon_refused.bedrock_route(
        "/model/anthropic.claude-x/invoke-with-bidirectional-stream"
    )
    assert refusal.code == "ValidationException"
    assert refusal.message == amazon_refused.BIDI
