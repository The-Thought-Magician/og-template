"""The responses answer and stream of Azure OpenAI (v1), shaped from the app's AI provider's reply.

Nothing is stored, so `store` is false in every answer and a stored response cannot be read
again. The provider reports no cached or reasoning tokens, so those two counts are 0 here, which
means "not reported" and not "none". The finish reasons map to the spec's statuses: `end` is
completed, `length` is incomplete with max_output_tokens, and `other` is failed.
"""

import itertools
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

from app.cloud.mailai.azure_values import UNAVAILABLE, sse_event
from app.cloud.mailai.give_back import Give
from app.platforms import PlatformError
from app.platforms.ai_text import Reply, Tokens

STATUS = {"end": "completed", "length": "incomplete", "other": "failed"}
EVENT = {
    "completed": "response.completed",
    "incomplete": "response.incomplete",
    "failed": "response.failed",
}
OTHER_STOP = "The AI provider stopped for another reason."


def response_id() -> str:
    return f"resp_{uuid.uuid4().hex}"


def _usage(tokens: Tokens | None) -> dict[str, Any] | None:
    if tokens is None:
        return None
    return {
        "input_tokens": tokens.input,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens": tokens.output,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": tokens.input + tokens.output,
    }


def _response(
    rid: str,
    model: str,
    when: datetime,
    status: str,
    instructions: str | None,
    output: list[dict[str, Any]],
    usage: dict[str, Any] | None,
    stop: str | None,
) -> dict[str, Any]:
    """The response object. `stop` only sets the reason of an incomplete or failed answer."""
    text = "".join(part["text"] for item in output for part in item["content"])
    body: dict[str, Any] = {
        "id": rid,
        "object": "response",
        "created_at": int(when.timestamp()),
        "status": status,
        "model": model,
        "output": output,
        "output_text": text,
        "instructions": instructions,
        "parallel_tool_calls": False,
        "store": False,
        "error": None,
        "incomplete_details": None,
    }
    if stop == "length":
        body["incomplete_details"] = {"reason": "max_output_tokens"}
    if stop == "other":
        body["error"] = {"code": "server_error", "message": OTHER_STOP}
    if usage is not None:
        body["usage"] = usage
    return body


def _message(item_id: str, text: str, status: str) -> dict[str, Any]:
    part = {"type": "output_text", "text": text, "annotations": []}
    return {
        "id": item_id,
        "type": "message",
        "role": "assistant",
        "status": status,
        "content": [part],
    }


def answer_body(
    reply: Reply, model: str, instructions: str | None, when: datetime
) -> dict[str, Any]:
    """The whole answer of a responses call without stream."""
    status = STATUS[reply.stop]
    output = [] if reply.stop == "other" else [_message(_item_id(), reply.text, "completed")]
    return _response(
        response_id(),
        model,
        when,
        status,
        instructions,
        output,
        _usage(reply.tokens),
        reply.stop,
    )


def _item_id() -> str:
    return f"msg_{uuid.uuid4().hex}"


async def frames(
    items: AsyncIterator[str | Reply],
    first: str | Reply,
    model: str,
    instructions: str | None,
    when: datetime,
    give: Give | None = None,
) -> AsyncIterator[bytes]:
    """The stream of named events, in the order the spec's event names give: the response is
    created and in progress, the message is added, its text comes in deltas, the message is done,
    and the response ends as completed, incomplete or failed.

    A failure after the first piece ends the stream with a failed response, because the status was
    already sent, and the request is given back through `give`.
    """
    rid = response_id()
    item_id = _item_id()
    numbers = itertools.count()

    def event(name: str, **fields: object) -> bytes:
        return sse_event(name, {"type": name, "sequence_number": next(numbers), **fields})

    shell = _response(rid, model, when, "in_progress", instructions, [], None, None)
    yield event("response.created", response=shell)
    yield event("response.in_progress", response=shell)
    added = {"id": item_id, "type": "message", "role": "assistant", "status": "in_progress"}
    yield event("response.output_item.added", output_index=0, item={**added, "content": []})
    empty = {"type": "output_text", "text": "", "annotations": []}
    yield event(
        "response.content_part.added",
        item_id=item_id,
        output_index=0,
        content_index=0,
        part=empty,
    )
    text = ""
    item: str | Reply = first
    try:
        while not isinstance(item, Reply):
            text += item
            yield event(
                "response.output_text.delta",
                item_id=item_id,
                output_index=0,
                content_index=0,
                delta=item,
                logprobs=[],
            )
            item = await anext(items)
    except (PlatformError, StopAsyncIteration):
        if give is not None:
            await give()
        failed = _response(rid, model, when, "failed", instructions, [], None, None)
        failed["error"] = {"code": "ServiceUnavailable", "message": UNAVAILABLE}
        yield event("response.failed", response=failed)
        return
    yield event(
        "response.output_text.done",
        item_id=item_id,
        output_index=0,
        content_index=0,
        text=text,
        logprobs=[],
    )
    part = {"type": "output_text", "text": text, "annotations": []}
    yield event(
        "response.content_part.done",
        item_id=item_id,
        output_index=0,
        content_index=0,
        part=part,
    )
    done = _message(item_id, text, "completed")
    yield event("response.output_item.done", output_index=0, item=done)
    status = STATUS[item.stop]
    usage = _usage(item.tokens)
    final = _response(rid, model, when, status, instructions, [done], usage, item.stop)
    yield event(EVENT[status], response=final)
