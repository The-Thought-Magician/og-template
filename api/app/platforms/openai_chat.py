"""The chat completions request that OpenAI started and many vendors copy.

Each vendor's file in app/platforms/ai_text/ gives its address and the two points that differ.
This file is outside that folder so that it is never taken for a platform.

https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
from pydantic import BaseModel

from app.platforms import PlatformError, call, short_code, stream_lines
from app.platforms.ai_text import (
    Prompt,
    Reply,
    Stop,
    Tokens,
    events,
    read,
    request,
    stopped,
    turns,
)


class Usage(BaseModel):
    prompt_tokens: int
    completion_tokens: int


class Said(BaseModel):
    content: str | None = None


class Choice(BaseModel):
    message: Said
    finish_reason: str


class Answer(BaseModel):
    choices: list[Choice]
    usage: Usage | None = None


class Part(BaseModel):
    delta: Said = Said()
    finish_reason: str | None = None


class Refusal(BaseModel):
    code: str | int | None = None
    type: str | None = None


class Chunk(BaseModel):
    choices: list[Part] = []
    usage: Usage | None = None
    error: Refusal | None = None


def code_in(response: httpx.Response) -> str | None:
    # Most put the code under "error". Mistral puts it at the top.
    return short_code(response, ("error", "code"), ("error", "type"), ("code",))


def _stop(reason: str) -> Stop:
    return stopped(reason, end=("stop",), length=("length",))


def _tokens(usage: Usage | None) -> Tokens | None:
    return Tokens(usage.prompt_tokens, usage.completion_tokens) if usage else None


@dataclass(frozen=True)
class OpenAiChat:
    http: httpx.AsyncClient
    name: str
    url: str
    key: str
    model: str
    # What the vendor calls the limit on the answer's length.
    limit_field: str
    # Whether the vendor documents asking for the token counts of a stream.
    stream_usage: bool = False

    def _request(self, prompt: Prompt, more: dict[str, object]) -> httpx.Request:
        messages = [{"role": "system", "content": prompt.system}, *turns(prompt)]
        body = {"model": self.model, "messages": messages, self.limit_field: prompt.max_tokens}
        return request(self.http, self.url, body | more, {"Authorization": f"Bearer {self.key}"})

    async def answer(self, prompt: Prompt) -> Reply:
        response = await call(self.name, self.http, self._request(prompt, {}), code_in)
        answer = read(self.name, Answer, response.content)
        if not answer.choices:
            raise PlatformError(self.name, response.status_code, "unexpected_answer")
        choice = answer.choices[0]
        return Reply(
            choice.message.content or "", _tokens(answer.usage), _stop(choice.finish_reason)
        )

    async def stream(self, prompt: Prompt) -> AsyncIterator[str | Reply]:
        more: dict[str, object] = {"stream": True}
        if self.stream_usage:
            more["stream_options"] = {"include_usage": True}
        lines = stream_lines(self.name, self.http, self._request(prompt, more), code_in)
        text = ""
        reason = None
        usage = None
        async for data in events(lines):
            chunk = read(self.name, Chunk, data)
            if chunk.error:
                raise PlatformError(self.name, code="stream_error")
            usage = chunk.usage or usage
            for part in chunk.choices[:1]:
                reason = part.finish_reason or reason
                if part.delta.content:
                    text += part.delta.content
                    yield part.delta.content
        if reason is None:
            raise PlatformError(self.name, code="incomplete_stream")
        yield Reply(text, _tokens(usage), _stop(reason))
