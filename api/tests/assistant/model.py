"""A fake model behind the real SDK: it streams whatever the test tells it to."""

import json
from collections.abc import Callable
from typing import Any

import httpx2
from anthropic import AsyncAnthropic

Block = dict[str, Any]
USAGE = {"input_tokens": 100, "cache_creation_input_tokens": 40,
         "cache_read_input_tokens": 60, "output_tokens": 20}  # fmt: skip


def text(words: str) -> Block:
    return {"type": "text", "text": words}


def use(name: str, **arguments: object) -> Block:
    return {"type": "tool_use", "name": name, "input": arguments}


def sse(blocks: list[Block], stop_reason: str | None, ids: int) -> bytes:
    start = {"id": "msg", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
             "content": [], "stop_reason": None, "stop_sequence": None,
             "usage": USAGE | {"output_tokens": 1}}  # fmt: skip
    events: list[tuple[str, dict[str, Any]]] = [("message_start", {"message": start})]
    for index, block in enumerate(blocks):
        if block["type"] == "text":
            empty, delta = text(""), {"type": "text_delta", "text": block["text"]}
        else:
            empty = block | {"id": f"tu_{ids}_{index}", "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        events.append(("content_block_start", {"index": index, "content_block": empty}))
        events.append(("content_block_delta", {"index": index, "delta": delta}))
        events.append(("content_block_stop", {"index": index}))
    end = {"delta": {"stop_reason": stop_reason, "stop_sequence": None},
           "usage": {"output_tokens": USAGE["output_tokens"]}}  # fmt: skip
    events += [("message_delta", end), ("message_stop", {})]
    return "".join(
        f"event: {name}\ndata: {json.dumps({'type': name} | data)}\n\n" for name, data in events
    ).encode()


Answer = list[Block] | httpx2.Response | Exception


class Model:
    """Each call takes the next answer; the last one repeats. A function sees the request."""

    def __init__(self, *answers: Answer | Callable[[dict[str, Any]], Answer]) -> None:
        self.answers = list(answers) or [[text("Fine.")]]
        self.requests: list[dict[str, Any]] = []
        self.counted = 1000
        self.stop_reason: str | None = None
        self.client = AsyncAnthropic(
            api_key="test-key",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle)),
        )

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        if request.url.path.endswith("count_tokens"):
            return httpx2.Response(200, json={"input_tokens": self.counted})
        self.requests.append(body)
        answer = self.answers[min(len(self.requests), len(self.answers)) - 1]
        if callable(answer):
            answer = answer(body)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx2.Response):
            return answer
        calls = any(block["type"] == "tool_use" for block in answer)
        reason = self.stop_reason or ("tool_use" if calls else "end_turn")
        return httpx2.Response(
            200,
            content=sse(answer, reason, len(self.requests)),
            headers={"content-type": "text/event-stream"},
        )
