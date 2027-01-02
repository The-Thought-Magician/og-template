"""The request body and headers as the services read them: the body is read once and kept for the
next service, and a body over the limit is refused with 413; a header sent twice is one header
with both values, in lower case."""

from typing import Any

import pytest
from starlette.requests import Request as HttpRequest

from app.cloud import call


def _http(chunks: list[bytes], headers: list[tuple[bytes, bytes]] | None = None) -> HttpRequest:
    messages: list[dict[str, Any]] = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]

    async def receive() -> dict[str, Any]:
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "query_string": b"",
        "headers": headers or [],
    }
    return HttpRequest(scope, receive)


async def test_a_body_is_read_whole_and_kept_for_the_next_service() -> None:
    http = _http([b"ab", b"cd"])
    assert await call.body_of(http) == b"abcd"
    # The stream is read once; the next service gets the kept body.
    assert await call.body_of(http) == b"abcd"
    assert http.scope["cloud.body"] == b"abcd"


async def test_a_body_over_the_limit_is_refused_with_413(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(call, "MAX_BODY", 3)
    with pytest.raises(call.Refused) as refused:
        await call.body_of(_http([b"ab", b"cd"]))
    assert refused.value.status == 413


def test_headers_are_lower_case_and_a_repeated_one_keeps_both_values() -> None:
    http = _http(
        [],
        [(b"X-Amz-Date", b"first"), (b"x-amz-date", b"second"), (b"Host", b"example.test")],
    )
    assert call.headers_of(http) == {"x-amz-date": "first,second", "host": "example.test"}
