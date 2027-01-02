"""A stream that fails after it has started gives its counted AI request back, once."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime

from app.cloud.mailai import azure_ai_chat, azure_ai_responses
from app.cloud.mailai import google_ai as calls
from app.platforms import PlatformError
from app.platforms.ai_text import Reply, Tokens

WHEN = datetime(2027, 1, 1, tzinfo=UTC)
REPLY = Reply("done", Tokens(1, 1), "end")


class Counter:
    """A give-back that counts its calls."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self) -> None:
        self.calls += 1


async def broken() -> AsyncIterator[str | Reply]:
    """One piece, then the provider fails."""
    yield "he"
    raise PlatformError("test", code="down")


async def finished() -> AsyncIterator[str | Reply]:
    yield "llo"
    yield REPLY


async def collect(stream: AsyncIterator[bytes]) -> list[bytes]:
    return [chunk async for chunk in stream]


async def test_google_stream_that_fails_later_gives_the_request_back() -> None:
    counter = Counter()
    chunks = await collect(calls.frames(broken(), "he", "m", "r", WHEN, counter))
    assert counter.calls == 1
    assert b"UNAVAILABLE" in chunks[-1]


async def test_google_stream_that_finishes_gives_nothing_back() -> None:
    counter = Counter()
    await collect(calls.frames(finished(), "he", "m", "r", WHEN, counter))
    assert counter.calls == 0


async def test_google_stream_without_a_give_back_still_ends_with_an_error() -> None:
    chunks = await collect(calls.frames(broken(), "he", "m", "r", WHEN))
    assert b"UNAVAILABLE" in chunks[-1]


async def test_azure_chat_stream_that_fails_later_gives_the_request_back() -> None:
    counter = Counter()
    chunks = await collect(azure_ai_chat.frames(broken(), "he", "m", WHEN, False, counter))
    assert counter.calls == 1
    assert b"ServiceUnavailable" in chunks[-1]


async def test_azure_chat_stream_that_finishes_gives_nothing_back() -> None:
    counter = Counter()
    await collect(azure_ai_chat.frames(finished(), "he", "m", WHEN, False, counter))
    assert counter.calls == 0


async def test_azure_responses_stream_that_fails_later_gives_the_request_back() -> None:
    counter = Counter()
    chunks = await collect(azure_ai_responses.frames(broken(), "he", "m", None, WHEN, counter))
    assert counter.calls == 1
    assert b"response.failed" in chunks[-1]


async def test_azure_responses_stream_that_finishes_gives_nothing_back() -> None:
    counter = Counter()
    await collect(azure_ai_responses.frames(finished(), "he", "m", None, WHEN, counter))
    assert counter.calls == 0
