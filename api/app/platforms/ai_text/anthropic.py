"""Anthropic's Messages API over HTTP. Insights and the assistant use Anthropic on their own.

https://platform.claude.com/docs/en/api/messages/create
https://platform.claude.com/docs/en/build-with-claude/streaming
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, short_code, stream_lines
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
    name="Anthropic",
    kind="backend",
    docs="https://platform.claude.com/docs/en/api/messages/create",
    tested="fake",
)


class Settings(PlatformSettings):
    anthropic_api_key: SecretStr
    anthropic_model: str


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class Block(BaseModel):
    type: str
    text: str = ""


class Answer(BaseModel):
    content: list[Block]
    stop_reason: str
    usage: Usage


class Delta(BaseModel):
    text: str = ""
    stop_reason: str | None = None


class Started(BaseModel):
    usage: Usage


class Refusal(BaseModel):
    type: str


class Event(BaseModel):
    type: str
    message: Started | None = None
    delta: Delta = Delta()
    usage: Usage | None = None
    error: Refusal | None = None


def code_in(response: httpx.Response) -> str | None:
    return short_code(response, ("error", "type"))


def _stop(reason: str) -> Stop:
    return stopped(reason, end=("end_turn", "stop_sequence"), length=("max_tokens",))


@dataclass(frozen=True)
class Anthropic:
    http: httpx.AsyncClient
    settings: Settings

    def _request(self, prompt: Prompt, more: dict[str, object]) -> httpx.Request:
        return request(
            self.http,
            "https://api.anthropic.com/v1/messages",
            {
                "model": self.settings.anthropic_model,
                "max_tokens": prompt.max_tokens,
                "system": prompt.system,
                "messages": turns(prompt),
            }
            | more,
            {
                "x-api-key": self.settings.anthropic_api_key.get_secret_value(),
                "anthropic-version": "2023-06-01",
            },
        )

    async def answer(self, prompt: Prompt) -> Reply:
        response = await call(PLATFORM.name, self.http, self._request(prompt, {}), code_in)
        answer = read(PLATFORM.name, Answer, response.content)
        text = "".join(block.text for block in answer.content if block.type == "text")
        tokens = Tokens(answer.usage.input_tokens, answer.usage.output_tokens)
        return Reply(text, tokens, _stop(answer.stop_reason))

    async def stream(self, prompt: Prompt) -> AsyncIterator[str | Reply]:
        lines = stream_lines(
            PLATFORM.name, self.http, self._request(prompt, {"stream": True}), code_in
        )
        text, reason, read_tokens, written = "", None, 0, 0
        finished = False
        async for data in events(lines):
            event = read(PLATFORM.name, Event, data)
            if event.error:
                raise PlatformError(PLATFORM.name, code=event.error.type)
            if event.message:
                read_tokens = event.message.usage.input_tokens
            if event.usage:
                written = event.usage.output_tokens
            reason = event.delta.stop_reason or reason
            finished = finished or event.type == "message_stop"
            if event.delta.text:
                text += event.delta.text
                yield event.delta.text
        if not finished or reason is None:
            raise PlatformError(PLATFORM.name, code="incomplete_stream")
        yield Reply(text, Tokens(read_tokens, written), _stop(reason))


def connect(http: httpx.AsyncClient) -> Writer:
    return Anthropic(http, Settings.read())
