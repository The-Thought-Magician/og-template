"""What the platform files share for reading an answer."""

from collections.abc import AsyncIterator

import httpx
import pytest

from app.platforms import PlatformError, short_code, stream_lines


def test_an_error_code_that_is_a_sentence_is_left_for_the_next_place() -> None:
    answer = httpx.Response(400, json={"error": "Bad key abc for bob", "type": "bad_key"})
    assert short_code(answer, ("error",), ("type",)) == "bad_key"
    assert short_code(answer, ("error",)) is None


class Cut(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"first\n"
        raise httpx.ReadError("private address")


async def test_a_stream_that_breaks_off_is_an_error_without_its_words() -> None:
    network = httpx.MockTransport(lambda _: httpx.Response(200, stream=Cut()))
    lines: list[str] = []
    async with httpx.AsyncClient(transport=network) as http:
        with pytest.raises(PlatformError) as broken:
            async for line in stream_lines(
                "Groq", http, http.build_request("GET", "https://x.test")
            ):
                lines.append(line)
    assert lines == ["first"]
    assert (broken.value.http_status, broken.value.code) == (200, "ReadError")
    assert "private address" not in str(broken.value)
