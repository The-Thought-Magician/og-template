"""Cohere's Chat API, version 2.

https://docs.cohere.com/reference/chat and https://docs.cohere.com/reference/chat-stream
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, stream_lines
from app.platforms.ai_text import (
    Prompt,
    Reply,
    Stop,
    Tokens,
    Writer,
    events,
    read,
    request,
    stopped,
    turns,
)

PLATFORM = Platform(
    name="Cohere",
    kind="backend",
    docs="https://docs.cohere.com/reference/chat",
    tested="fake",
)


class Settings(PlatformSettings):
    cohere_api_key: SecretStr
    cohere_model: str


class Counts(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class Usage(BaseModel):
    tokens: Counts | None = None


class Block(BaseModel):
    type: str = "text"
    text: str = ""


class Said(BaseModel):
    content: list[Block] = []


class Answer(BaseModel):
    finish_reason: str
    message: Said
    usage: Usage | None = None


class Piece(BaseModel):
    content: Block | None = None


class Delta(BaseModel):
    message: Piece | None = None
    finish_reason: str | None = None
    usage: Usage | None = None


class Event(BaseModel):
    type: str
    delta: Delta | None = None


def _stop(reason: str) -> Stop:
    return stopped(reason, end=("COMPLETE", "STOP_SEQUENCE"), length=("MAX_TOKENS",))


def _tokens(usage: Usage | None) -> Tokens | None:
    if usage is None or usage.tokens is None:
        return None
    return Tokens(usage.tokens.input_tokens, usage.tokens.output_tokens)


@dataclass(frozen=True)
class Cohere:
    http: httpx.AsyncClient
    settings: Settings

    def _request(self, prompt: Prompt, stream: bool) -> httpx.Request:
        return request(
            self.http,
            "https://api.cohere.com/v2/chat",
            {
                "model": self.settings.cohere_model,
                "messages": [{"role": "system", "content": prompt.system}, *turns(prompt)],
                "max_tokens": prompt.max_tokens,
                "stream": stream,
            },
            {"Authorization": f"Bearer {self.settings.cohere_api_key.get_secret_value()}"},
        )

    async def answer(self, prompt: Prompt) -> Reply:
        response = await call(PLATFORM.name, self.http, self._request(prompt, False))
        answer = read(PLATFORM.name, Answer, response.content)
        text = "".join(block.text for block in answer.message.content if block.type == "text")
        return Reply(text, _tokens(answer.usage), _stop(answer.finish_reason))

    async def stream(self, prompt: Prompt) -> AsyncIterator[str | Reply]:
        lines = stream_lines(PLATFORM.name, self.http, self._request(prompt, True))
        text, reason, usage = "", None, None
        async for data in events(lines):
            event = read(PLATFORM.name, Event, data)
            delta = event.delta or Delta()
            if event.type == "message-end":
                reason, usage = delta.finish_reason, delta.usage
            if event.type == "content-delta" and delta.message and delta.message.content:
                text += delta.message.content.text
                yield delta.message.content.text
        if reason is None:
            raise PlatformError(PLATFORM.name, code="incomplete_stream")
        yield Reply(text, _tokens(usage), _stop(reason))


def connect(http: httpx.AsyncClient) -> Writer:
    return Cohere(http, Settings.read())
