"""What a cloud's handler gets, and what it raises to refuse."""

import asyncio
from collections.abc import Callable, Hashable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest

from app.config import Settings
from app.platforms.ai_text import Writer
from app.platforms.email import Sender

# The largest request body of a cloud call, as for the queue server.
MAX_BODY = 8 * 1024 * 1024


@dataclass(frozen=True)
class Request:
    method: str
    # As sent, still percent-encoded, and without the query.
    raw_path: str
    # As sent, still percent-encoded.
    query: str
    # Names in lower case.
    headers: Mapping[str, str]
    body: bytes
    request_id: str


@dataclass(frozen=True)
class Call:
    request: Request
    # One transaction: committed when the handler answers, undone when it refuses.
    session: AsyncSession
    settings: Settings
    now: datetime
    # For a long poll, which ends the transaction before it waits: the sessions its looks open,
    # and the server's watch of its signals. None where a call cannot wait.
    sessions: async_sessionmaker[AsyncSession] | None = None
    watch: Callable[[Hashable], AbstractContextManager[asyncio.Event]] | None = None
    # The app's AI provider and mail sender, for the mail and AI calls. None where they are off.
    writer: Writer | None = None
    mailer: Sender | None = None


class Refused(Exception):
    """A refusal in the cloud's own words. `code` is that cloud's error name."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(code, message, status)
        self.code = code
        self.message = message
        self.status = status


async def body_of(http: HttpRequest) -> bytes:
    """The whole body, refused when it is larger than MAX_BODY. Read once per request: a service
    that gives the call on to the next one has already read it, and a stream can be read once."""
    cached: bytes | None = http.scope.get("cloud.body")
    if cached is not None:
        return cached
    body = bytearray()
    async for chunk in http.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise Refused("RequestEntityTooLarge", "The request is too large.", 413)
    data = bytes(body)
    http.scope["cloud.body"] = data
    return data


def headers_of(http: HttpRequest) -> dict[str, str]:
    """Lower-case names. A name sent twice is one header with both values, comma-joined as
    Amazon's signature reads it, so a signature that covered one value does not match."""
    headers: dict[str, str] = {}
    for name, value in http.headers.items():
        key = name.lower()
        headers[key] = f"{headers[key]},{value}" if key in headers else value
    return headers
