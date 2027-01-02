"""The chat completions answer and stream of Azure OpenAI, shaped from the AI provider's reply.

The model named in the answer is the one the app's provider is set to, never the deployment name
the client sent. The finish reasons map as the spec lists them; `other` from a provider has no
match in that list, so it becomes `content_filter` (marked in the docs as a guess).
"""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

from app.cloud.mailai.azure_values import UNAVAILABLE, sse_data
from app.cloud.mailai.give_back import Give
from app.platforms import PlatformError
from app.platforms.ai_text import Reply, Tokens

FINISH = {"end": "stop", "length": "length", "other": "content_filter"}


def chat_id() -> str:
    return f"chatcmpl-{uuid.uuid4().hex}"


def usage_of(tokens: Tokens | None) -> dict[str, int] | None:
    """The counts, or nothing when the provider did not say. Zeros would be made up."""
    if tokens is None:
        return None
    return {
        "prompt_tokens": tokens.input,
        "completion_tokens": tokens.output,
        "total_tokens": tokens.input + tokens.output,
    }


def answer_body(reply: Reply, model: str, when: datetime) -> dict[str, Any]:
    """The whole answer of a chat call without stream."""
    body: dict[str, Any] = {
        "id": chat_id(),
        "object": "chat.completion",
        "created": int(when.timestamp()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": reply.text, "refusal": None},
                "finish_reason": FINISH[reply.stop],
                "logprobs": None,
            }
        ],
    }
    usage = usage_of(reply.tokens)
    if usage is not None:
        body["usage"] = usage
    return body


def _chunk(
    response_id: str, created: int, model: str, delta: dict[str, str], finish: str | None
) -> dict[str, Any]:
    choice = {"index": 0, "delta": delta, "finish_reason": finish, "logprobs": None}
    return {
        "id": response_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [choice],
    }


async def frames(
    items: AsyncIterator[str | Reply],
    first: str | Reply,
    model: str,
    when: datetime,
    include_usage: bool,
    give: Give | None = None,
) -> AsyncIterator[bytes]:
    """The stream: an opening chunk with the role, one chunk per piece of text, the last chunk
    with the finish reason, the usage when it was asked for, and the end marker.

    A failure after the first piece ends the stream with an error object, because the status was
    already sent, and the request is given back through `give`.
    """
    response_id = chat_id()
    created = int(when.timestamp())
    yield sse_data(_chunk(response_id, created, model, {"role": "assistant", "content": ""}, None))
    item: str | Reply = first
    try:
        while not isinstance(item, Reply):
            piece = _chunk(response_id, created, model, {"content": item}, None)
            yield sse_data(piece)
            item = await anext(items)
    except (PlatformError, StopAsyncIteration):
        if give is not None:
            await give()
        yield sse_data({"error": {"code": "ServiceUnavailable", "message": UNAVAILABLE}})
        return
    yield sse_data(_chunk(response_id, created, model, {}, FINISH[item.stop]))
    usage = usage_of(item.tokens)
    if include_usage and usage is not None:
        last = {"id": response_id, "object": "chat.completion.chunk", "created": created}
        yield sse_data({**last, "model": model, "choices": [], "usage": usage})
    yield b"data: [DONE]\n\n"
