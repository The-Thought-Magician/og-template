"""Amazon's answer streams when the provider fails in the middle, or never gives its last reply:
each sends one exception frame, and gives the request back once. A stream that answers gives
nothing back."""

import base64
import json
from collections.abc import AsyncIterator

from app.cloud.mailai import amazon_stream
from app.platforms import PlatformError
from app.platforms.ai_text import Reply, Tokens

from .test_mailai_amazon_units import parse_frame

REPLY = Reply("hello", Tokens(1, 2), "end")


class Counter:
    """A give-back that counts the requests it gives back."""

    def __init__(self) -> None:
        self.given = 0

    async def __call__(self) -> None:
        self.given += 1


async def pieces(*items: str | Reply | PlatformError) -> AsyncIterator[str | Reply]:
    for item in items:
        if isinstance(item, PlatformError):
            raise item
        yield item


async def frames_of(stream: AsyncIterator[bytes]) -> list[bytes]:
    return [frame async for frame in stream]


def anthropic_type(frame: bytes) -> str:
    """The type of one Anthropic chunk of InvokeModelWithResponseStream."""
    _, payload = parse_frame(frame)
    inner = json.loads(base64.b64decode(json.loads(payload)["bytes"]))
    return str(inner["type"])


async def test_a_converse_stream_that_fails_mid_answer_gives_the_request_back() -> None:
    give = Counter()
    stream = amazon_stream.converse_frames(pieces("he", PlatformError("down")), lambda: 0, give)
    frames = await frames_of(stream)
    headers, _ = parse_frame(frames[-1])
    assert headers[":exception-type"] == "modelStreamErrorException"
    assert give.given == 1


async def test_a_converse_stream_with_no_reply_gives_the_request_back() -> None:
    give = Counter()
    frames = await frames_of(amazon_stream.converse_frames(pieces("he"), lambda: 0, give))
    headers, _ = parse_frame(frames[-1])
    assert headers[":exception-type"] == "modelStreamErrorException"
    assert give.given == 1


async def test_a_converse_stream_that_answers_gives_nothing_back() -> None:
    give = Counter()
    frames = await frames_of(amazon_stream.converse_frames(pieces("he", REPLY), lambda: 0, give))
    headers, _ = parse_frame(frames[-1])
    assert headers[":event-type"] == "metadata"
    assert give.given == 0


async def test_an_anthropic_stream_that_fails_mid_answer_gives_the_request_back() -> None:
    give = Counter()
    stream = amazon_stream.anthropic_frames(pieces("he", PlatformError("down")), "m", "msg-1", give)
    frames = await frames_of(stream)
    headers, _ = parse_frame(frames[-1])
    assert headers[":exception-type"] == "modelStreamErrorException"
    assert give.given == 1


async def test_an_anthropic_stream_with_no_reply_gives_the_request_back() -> None:
    give = Counter()
    frames = await frames_of(amazon_stream.anthropic_frames(pieces("he"), "m", "msg-1", give))
    headers, _ = parse_frame(frames[-1])
    assert headers[":exception-type"] == "modelStreamErrorException"
    assert give.given == 1


async def test_an_anthropic_stream_that_answers_ends_with_message_stop() -> None:
    give = Counter()
    frames = await frames_of(
        amazon_stream.anthropic_frames(pieces("he", REPLY), "m", "msg-1", give)
    )
    assert anthropic_type(frames[-1]) == "message_stop"
    assert give.given == 0
