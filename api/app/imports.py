"""What every file import shares: taking the file off the request and the rules for names and links.

The file is hostile. The body is refused as soon as it is larger than the limit, before anything
is parsed, and what a name or a link can hold is decided here, once, for every importer.
"""

import unicodedata
from collections import Counter
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

MAX_FILE_BYTES = 20 * 1024 * 1024
URL_LENGTH = 2000
TOO_LARGE = "The file is larger than 20 MB."

Tally = Counter[str]


def cut(text: str, limit: int, tally: Tally) -> str:
    if len(text) <= limit:
        return text
    tally["cut"] += 1
    return text[:limit]


def line(value: object, limit: int, tally: Tally) -> str:
    """A name or a title: one line of ordinary characters."""
    if not isinstance(value, str):
        return ""
    kept = "".join(c for c in value if unicodedata.category(c) not in ("Cc", "Cs"))
    return cut(" ".join(kept.split()), limit, tally)


def web_link(value: object) -> str | None:
    """The address, when it is an http or https address of a length we keep."""
    if not isinstance(value, str):
        return None
    address = value.strip()
    if not address or len(address) > URL_LENGTH:
        return None
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in address):
        return None
    try:
        parts = urlsplit(address)
    except ValueError:
        return None
    return address if parts.scheme in ("http", "https") and parts.netloc else None


async def body_of(request: Request, limit: int = MAX_FILE_BYTES, refusal: str = TOO_LARGE) -> bytes:
    """The whole file, refused as soon as it is larger than the limit: nothing is parsed first."""
    size = 0
    chunks: list[bytes] = []
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, refusal)
        chunks.append(chunk)
    return b"".join(chunks)
