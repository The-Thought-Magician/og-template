"""Ollama, a model server you run yourself. No key; OLLAMA_URL is this machine unless set.

https://github.com/ollama/ollama/blob/main/docs/api.md
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, field_validator

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    call,
    secure_address,
    stream_lines,
)
from app.platforms.ai_text import (
    Prompt,
    Reply,
    Stop,
    Tokens,
    Writer,
    filled,
    read,
    request,
    stopped,
    turns,
)

PLATFORM = Platform(
    name="Ollama",
    kind="backend",
    docs="https://github.com/ollama/ollama/blob/main/docs/api.md",
    tested="fake",
)


class Settings(PlatformSettings):
    ollama_url: str = "http://localhost:11434"
    ollama_model: str

    @field_validator("ollama_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


class Said(BaseModel):
    content: str = ""


class Answer(BaseModel):
    message: Said = Said()
    done: bool = False
    done_reason: str | None = None
    prompt_eval_count: int | None = None
    eval_count: int | None = None
    error: str | None = None


def _stop(reason: str) -> Stop:
    return stopped(reason, end=("stop",), length=("length",))


def _reply(text: str, last: Answer) -> Reply:
    tokens = None
    if last.prompt_eval_count is not None and last.eval_count is not None:
        tokens = Tokens(last.prompt_eval_count, last.eval_count)
    return Reply(text, tokens, _stop(last.done_reason or "stop"))


@dataclass(frozen=True)
class Ollama:
    http: httpx.AsyncClient
    settings: Settings

    def _request(self, prompt: Prompt, stream: bool) -> httpx.Request:
        return request(
            self.http,
            f"{self.settings.ollama_url}/api/chat",
            {
                "model": self.settings.ollama_model,
                "messages": [{"role": "system", "content": prompt.system}, *turns(prompt)],
                "options": {"num_predict": prompt.max_tokens},
                "stream": stream,
            },
            {},
        )

    async def answer(self, prompt: Prompt) -> Reply:
        response = await call(PLATFORM.name, self.http, self._request(prompt, False))
        answer = read(PLATFORM.name, Answer, response.content)
        if not answer.done:
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        return _reply(answer.message.content, answer)

    async def stream(self, prompt: Prompt) -> AsyncIterator[str | Reply]:
        lines = stream_lines(PLATFORM.name, self.http, self._request(prompt, True))
        text, last = "", None
        async for line in filled(lines):
            chunk = read(PLATFORM.name, Answer, line)
            if chunk.error is not None:
                raise PlatformError(PLATFORM.name, code="stream_error")
            if chunk.message.content:
                text += chunk.message.content
                yield chunk.message.content
            last = chunk if chunk.done else last
        if last is None:
            raise PlatformError(PLATFORM.name, code="incomplete_stream")
        yield _reply(text, last)


def connect(http: httpx.AsyncClient) -> Writer:
    return Ollama(http, Settings.read())
