"""The AWS event stream that Bedrock's streaming calls answer with, and the events of each call.

A frame is a prelude (total length and header length, each with its CRC-32), the headers, the
payload, and a CRC-32 of the whole frame. A header is a name, a type (7 = string) and a value.
The events follow the shapes of Converse and of the Anthropic Messages bodies that InvokeModel
takes. A failure after the first event ends the stream with an exception frame, and gives back
the request that was taken for it.
"""

import base64
import json
import struct
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import uuid4

from app.platforms import PlatformError
from app.platforms.ai_text import Reply

EVENTSTREAM = "application/vnd.amazon.eventstream"
STRING = 7
FAILED = "The AI did not finish the answer. Try again."
Give = Callable[[], Awaitable[None]]
Pieces = AsyncIterator[str | Reply]
# The app's "other" stop has no name in Bedrock, so it is sent as a normal end.
STOPS = {"end": "end_turn", "length": "max_tokens", "other": "end_turn"}


def frame(headers: dict[str, str], payload: bytes) -> bytes:
    """One event stream frame, with its CRCs."""
    names = b"".join(_header(name, value) for name, value in headers.items())
    total = 16 + len(names) + len(payload)
    prelude = struct.pack(">II", total, len(names))
    body = prelude + struct.pack(">I", zlib.crc32(prelude)) + names + payload
    return body + struct.pack(">I", zlib.crc32(body))


def _header(name: str, value: str) -> bytes:
    key = name.encode()
    text = value.encode()
    return bytes([len(key)]) + key + bytes([STRING]) + struct.pack(">H", len(text)) + text


def event(kind: str, payload: dict[str, Any]) -> bytes:
    headers = {":event-type": kind, ":content-type": "application/json", ":message-type": "event"}
    return frame(headers, json.dumps(payload).encode())


def chunk(payload: dict[str, Any]) -> bytes:
    """One chunk of InvokeModelWithResponseStream: the model's own JSON, base64 in `bytes`."""
    return event("chunk", {"bytes": base64.b64encode(json.dumps(payload).encode()).decode()})


def failure(kind: str, message: str) -> bytes:
    headers = {
        ":exception-type": kind,
        ":content-type": "application/json",
        ":message-type": "exception",
    }
    return frame(headers, json.dumps({"message": message}).encode())


async def converse_frames(
    pieces: Pieces, elapsed: Callable[[], int], give: Give
) -> AsyncIterator[bytes]:
    """ConverseStream's events: the start, one text delta per piece, the stop and the metadata."""
    yield event("messageStart", {"role": "assistant"})
    reply: Reply | None = None
    try:
        async for piece in pieces:
            if isinstance(piece, Reply):
                reply = piece
            else:
                yield event("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": piece}})
    except PlatformError:
        await give()
        yield failure("modelStreamErrorException", FAILED)
        return
    if reply is None:
        await give()
        yield failure("modelStreamErrorException", FAILED)
        return
    yield event("contentBlockStop", {"contentBlockIndex": 0})
    yield event("messageStop", {"stopReason": STOPS[reply.stop]})
    yield event("metadata", {**usage_of(reply), "metrics": {"latencyMs": elapsed()}})


def usage_of(reply: Reply) -> dict[str, Any]:
    """The token counts of a reply. Zero when the provider did not say, and the answer notes it."""
    tokens = reply.tokens
    input_tokens = tokens.input if tokens else 0
    output_tokens = tokens.output if tokens else 0
    return {
        "usage": {
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "totalTokens": input_tokens + output_tokens,
        }
    }


async def anthropic_frames(
    pieces: Pieces, model: str, message_id: str, give: Give
) -> AsyncIterator[bytes]:
    """InvokeModelWithResponseStream's chunks, in the Anthropic Messages event order."""
    yield chunk(
        {
            "type": "message_start",
            "message": {
                "id": message_id,
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        }
    )
    yield chunk(
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}
    )
    reply: Reply | None = None
    try:
        async for piece in pieces:
            if isinstance(piece, Reply):
                reply = piece
            else:
                yield chunk(
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": piece},
                    }
                )
    except PlatformError:
        await give()
        yield failure("modelStreamErrorException", FAILED)
        return
    if reply is None:
        await give()
        yield failure("modelStreamErrorException", FAILED)
        return
    yield chunk({"type": "content_block_stop", "index": 0})
    tokens = reply.tokens
    yield chunk(
        {
            "type": "message_delta",
            "delta": {"stop_reason": STOPS[reply.stop], "stop_sequence": None},
            "usage": {
                "input_tokens": tokens.input if tokens else 0,
                "output_tokens": tokens.output if tokens else 0,
            },
        }
    )
    yield chunk({"type": "message_stop"})


def new_message_id() -> str:
    return f"msg_{uuid4().hex}"
