"""Google's Gemini API.

https://ai.google.dev/api/generate-content
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import quote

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
)

PLATFORM = Platform(
    name="Google Gemini",
    kind="backend",
    docs="https://ai.google.dev/api/generate-content",
    tested="fake",
)


class Settings(PlatformSettings):
    gemini_api_key: SecretStr
    gemini_model: str


class Part(BaseModel):
    text: str = ""
    # A thinking model marks its thoughts, which are not the answer.
    thought: bool = False


class Content(BaseModel):
    parts: list[Part] = []


class Candidate(BaseModel):
    content: Content = Content()
    finishReason: str | None = None


class Usage(BaseModel):
    promptTokenCount: int = 0
    candidatesTokenCount: int = 0


class Answer(BaseModel):
    candidates: list[Candidate] = []
    usageMetadata: Usage | None = None


def code_in(response: httpx.Response) -> str | None:
    return short_code(response, ("error", "status"))


def _stop(reason: str) -> Stop:
    return stopped(reason, end=("STOP",), length=("MAX_TOKENS",))


def _tokens(usage: Usage | None) -> Tokens | None:
    return Tokens(usage.promptTokenCount, usage.candidatesTokenCount) if usage else None


def _text(candidate: Candidate) -> str:
    return "".join(part.text for part in candidate.content.parts if not part.thought)


@dataclass(frozen=True)
class Gemini:
    http: httpx.AsyncClient
    settings: Settings

    def _request(self, prompt: Prompt, method: str) -> httpx.Request:
        model = quote(self.settings.gemini_model, safe="")
        contents = [
            {
                "role": "model" if item.role == "assistant" else "user",
                "parts": [{"text": item.content}],
            }
            for item in prompt.messages
        ]
        return request(
            self.http,
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:{method}",
            {
                "systemInstruction": {"parts": [{"text": prompt.system}]},
                "contents": contents,
                "generationConfig": {"maxOutputTokens": prompt.max_tokens},
            },
            {"x-goog-api-key": self.settings.gemini_api_key.get_secret_value()},
        )

    async def answer(self, prompt: Prompt) -> Reply:
        sent = self._request(prompt, "generateContent")
        response = await call(PLATFORM.name, self.http, sent, code_in)
        answer = read(PLATFORM.name, Answer, response.content)
        # A blocked prompt has no candidate.
        first = answer.candidates[0] if answer.candidates else Candidate()
        if first.finishReason is None:
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer")
        return Reply(_text(first), _tokens(answer.usageMetadata), _stop(first.finishReason))

    async def stream(self, prompt: Prompt) -> AsyncIterator[str | Reply]:
        sent = self._request(prompt, "streamGenerateContent?alt=sse")
        text, reason, usage = "", None, None
        async for data in events(stream_lines(PLATFORM.name, self.http, sent, code_in)):
            chunk = read(PLATFORM.name, Answer, data)
            usage = chunk.usageMetadata or usage
            for candidate in chunk.candidates[:1]:
                reason = candidate.finishReason or reason
                piece = _text(candidate)
                if piece:
                    text += piece
                    yield piece
        if reason is None:
            raise PlatformError(PLATFORM.name, code="incomplete_stream")
        yield Reply(text, _tokens(usage), _stop(reason))


def connect(http: httpx.AsyncClient) -> Writer:
    return Gemini(http, Settings.read())
