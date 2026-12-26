"""Text from a language model. A platform file has PLATFORM and `connect(http) -> Writer`.

Nothing here or in a platform file may log or raise the prompt or the answer.
"""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from app.platforms import PlatformError

# A model can think for a while before the first word.
TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class Prompt:
    system: str
    messages: list[Message]
    max_tokens: int


@dataclass(frozen=True)
class Tokens:
    input: int
    output: int


Stop = Literal["end", "length", "other"]


@dataclass(frozen=True)
class Reply:
    text: str
    # None when the platform did not say.
    tokens: Tokens | None
    stop: Stop


class Writer(Protocol):
    """Every method raises PlatformError."""

    async def answer(self, prompt: Prompt) -> Reply: ...

    def stream(self, prompt: Prompt) -> AsyncIterator[str | Reply]:
        """The text in pieces, then the whole Reply once."""
        ...


def stopped(reason: str, *, end: tuple[str, ...], length: tuple[str, ...]) -> Stop:
    """A platform's own word for why it stopped, as one of ours."""
    if reason in end:
        return "end"
    return "length" if reason in length else "other"


def turns(prompt: Prompt) -> list[dict[str, str]]:
    return [{"role": item.role, "content": item.content} for item in prompt.messages]


def read[T: BaseModel](platform: str, shape: type[T], data: str | bytes) -> T:
    try:
        return TypeAdapter(shape).validate_json(data)
    except ValidationError:
        # The validation error quotes the answer, so it is not passed on.
        raise PlatformError(platform, code="unexpected_answer") from None


async def events(lines: AsyncIterator[str]) -> AsyncIterator[str]:
    """The data of each server-sent event, without the OpenAI end marker."""
    async for line in lines:
        data = line.removeprefix("data:").strip()
        if line.startswith("data:") and data != "[DONE]":
            yield data


async def filled(lines: AsyncIterator[str]) -> AsyncIterator[str]:
    """The lines of a stream of one JSON value each."""
    async for line in lines:
        if line.strip():
            yield line


def request(
    http: httpx.AsyncClient, url: str, body: object, headers: dict[str, str]
) -> httpx.Request:
    return http.build_request(
        "POST",
        url,
        content=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"} | headers,
        timeout=TIMEOUT_SECONDS,
    )
