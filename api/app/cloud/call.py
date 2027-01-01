"""What a cloud's handler gets, and what it raises to refuse."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings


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


class Refused(Exception):
    """A refusal in the cloud's own words. `code` is that cloud's error name."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(code, message, status)
        self.code = code
        self.message = message
        self.status = status
