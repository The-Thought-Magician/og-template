"""The common test every AI text platform passes. Each one has a sample in samples/ai_text/."""

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from samples import (
    FAULTS,
    Network,
    assert_nothing_private,
    assert_request_matches,
    load_sample,
    platform,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.ai_text import Message, Prompt, Reply, Tokens, Writer, stopped

FEATURE = "ai_text"
PROMPT = Prompt(
    system="Test system",
    messages=[
        Message("user", "Test question"),
        Message("assistant", "Test answer"),
        Message("user", "Test again"),
    ],
    max_tokens=64,
)
PRIVATE = ["Test system", "Test question", "Test answer", "Test again", "Hello"]
NAMES = sample_names(FEATURE)
# Claude Code runs a program instead of calling an address, so it has its own tests.
OWN_TESTS = {"claude_cli"}


def writer(name: str, http: httpx.AsyncClient) -> Writer:
    return platform(FEATURE, name).connect(http)


def expected(reply: dict[str, Any]) -> Reply:
    tokens = Tokens(*reply["tokens"]) if reply["tokens"] else None
    return Reply(reply["text"], tokens, reply["stop"])


def network_for(name: str, response: dict[str, Any], mp: pytest.MonkeyPatch) -> Network:
    sample = load_sample(FEATURE, name)
    use_settings(mp, sample)
    return Network({"response": response}, None, [])


async def streamed(name: str, network: Network) -> tuple[list[str], list[Reply]]:
    pieces: list[str] = []
    replies: list[Reply] = []
    async with network.client() as http:
        async for part in writer(name, http).stream(PROMPT):
            if isinstance(part, str):
                pieces.append(part)
            else:
                replies.append(part)
    return pieces, replies


async def answered(name: str, network: Network) -> Reply:
    async with network.client() as http:
        return await writer(name, http).answer(PROMPT)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert set(NAMES) | OWN_TESTS == set(platform_names(FEATURE))


@pytest.mark.parametrize("name", NAMES)
async def test_answer_sends_the_documented_request(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    network = network_for(name, sample["response"], monkeypatch)
    assert await answered(name, network) == expected(sample["reply"])
    [request] = network.requests
    assert_request_matches(request, sample["request"])


@pytest.mark.parametrize("name", NAMES)
async def test_stream_gives_the_pieces_and_then_the_whole_reply(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = load_sample(FEATURE, name)["stream"]
    network = network_for(name, stream["response"], monkeypatch)
    assert await streamed(name, network) == (stream["pieces"], [expected(stream["reply"])])
    [request] = network.requests
    assert_request_matches(request, stream["request"])


@pytest.mark.parametrize("fault", [*FAULTS, "unreadable"])
@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("call", [answered, streamed])
async def test_failure_is_a_platform_error_with_nothing_private(
    call: Callable[[str, Network], Awaitable[object]],
    name: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    private = [*private_settings(sample), *PRIVATE]
    with pytest.raises(PlatformError) as caught:
        await call(name, Network(sample, fault, private))
    assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)


@pytest.mark.parametrize("name", [name for name in NAMES if "error" in load_sample(FEATURE, name)])
@pytest.mark.parametrize("call", [answered, streamed])
async def test_a_refusal_keeps_the_platforms_error_code_only(
    call: Callable[[str, Network], Awaitable[object]],
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    error = load_sample(FEATURE, name)["error"]
    with pytest.raises(PlatformError) as caught:
        await call(name, network_for(name, error, monkeypatch))
    assert (caught.value.http_status, caught.value.code) == (error["status"], error["code"])
    assert_nothing_private(caught.value, PRIVATE, caplog.text)


@pytest.mark.parametrize("name", NAMES)
async def test_a_stream_that_stops_early_is_an_error(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = load_sample(FEATURE, name)["stream"]
    cut = {"status": 200, "lines": stream["response"]["lines"][:2]}
    with pytest.raises(PlatformError) as caught:
        await streamed(name, network_for(name, cut, monkeypatch))
    assert caught.value.code == "incomplete_stream"


@pytest.mark.parametrize(
    "name", [name for name in NAMES if "stream_error" in load_sample(FEATURE, name)]
)
async def test_an_error_inside_a_stream_is_an_error(
    name: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    error = load_sample(FEATURE, name)["stream_error"]
    response = {"status": 200, "lines": error["lines"]}
    with pytest.raises(PlatformError) as caught:
        await streamed(name, network_for(name, response, monkeypatch))
    assert caught.value.code == error["code"]


@pytest.mark.parametrize("name", ["openai", "cohere", "gemini", "ollama"])
async def test_a_platform_that_did_not_count_says_no_tokens(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = load_sample(FEATURE, name)["response"]
    for key in ("usage", "usageMetadata", "prompt_eval_count"):
        response["body"].pop(key, None)
    reply = await answered(name, network_for(name, response, monkeypatch))
    assert (reply.text, reply.tokens) == ("Hello there", None)


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("openai", {"choices": []}),
        ("gemini", {"promptFeedback": {"blockReason": "SAFETY"}}),
        ("ollama", {"message": {"content": "Hello"}, "done": False}),
    ],
)
async def test_an_answer_that_is_not_finished_is_refused(
    name: str, body: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    network = network_for(name, {"status": 200, "body": body}, monkeypatch)
    with pytest.raises(PlatformError) as caught:
        await answered(name, network)
    assert caught.value.code == "unexpected_answer"


async def test_an_openai_stream_can_carry_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = ['data: {"error": {"code": "server_error", "message": "Test question"}}']
    with pytest.raises(PlatformError) as caught:
        await streamed(
            "openai", network_for("openai", {"status": 200, "lines": lines}, monkeypatch)
        )
    assert caught.value.code == "stream_error"


async def test_a_gemini_thought_is_not_part_of_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lines = [
        'data: {"candidates": [{"content": {"parts": [{"text": "hm", "thought": true}]}}]}',
        'data: {"candidates": [{"content": {"parts": [{"text": "Hi"}]}, "finishReason": "STOP"}]}',
    ]
    network = network_for("gemini", {"status": 200, "lines": lines}, monkeypatch)
    assert await streamed("gemini", network) == (["Hi"], [Reply("Hi", None, "end")])


def test_an_answer_at_the_limit_or_cut_for_another_reason_says_so() -> None:
    assert stopped("length", end=("stop",), length=("length",)) == "length"
    assert stopped("content_filter", end=("stop",), length=("length",)) == "other"


async def test_an_address_of_your_own_must_be_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_MODEL", "test-model")
    monkeypatch.setenv("OLLAMA_URL", "http://models.example.com")
    async with httpx.AsyncClient() as http:
        with pytest.raises(ValueError, match="must use https"):
            writer("ollama", http)
