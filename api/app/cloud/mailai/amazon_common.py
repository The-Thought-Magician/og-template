"""What the Amazon mail and AI calls share: a JSON body read and checked, the JSON error shape,
and the lock that keeps two calls of one key from both using the last unit of a limit."""

import json
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Call, Refused

JSON_TYPE = "application/json"


def json_body(call: Call, code: str) -> dict[str, Any]:
    """The body as a JSON object. `code` is the cloud's error name for a body that is not one."""
    try:
        value = json.loads(call.request.body or b"{}")
    except ValueError:
        raise Refused(code, "The request body is not JSON.", 400) from None
    if not isinstance(value, dict):
        raise Refused(code, "The request body is not a JSON object.", 400)
    return value


def refuse_keys(body: Mapping[str, Any], sentences: Mapping[str, str], code: str) -> None:
    """Refuses a field that is set, with its sentence. Null, false, "", [] and {} count as not
    set; 0 does count, because a temperature of 0 is still a setting."""
    for name, sentence in sentences.items():
        if name in body and not _unset(body[name]):
            raise Refused(code, sentence, 400)


def _unset(value: object) -> bool:
    return value is None or value is False or value in ("", [], {})


def unknown_keys(body: Mapping[str, Any], known: Iterable[str], code: str) -> None:
    """Refuses a field this server does not know, so that nothing is ignored by accident."""
    allowed = set(known)
    for name in body:
        if name not in allowed:
            raise Refused(code, f"{name} is not served here.", 400)


def text_of(value: object, name: str, code: str) -> str:
    """A required text value with no NUL character in it."""
    if not isinstance(value, str) or not value:
        raise Refused(code, f"{name} is required.", 400)
    if "\x00" in value:
        raise Refused(code, f"{name} holds a character that cannot be stored.", 400)
    return value


def header_text(value: object, name: str, code: str) -> str:
    """A text value that becomes a mail header (a subject or a name). A line break in it would
    let the text add a header of its own, so it is refused."""
    text = text_of(value, name, code)
    if "\r" in text or "\n" in text:
        raise Refused(code, f"{name} holds a line break, which a mail header cannot carry.", 400)
    return text


def json_error(code: str, message: str, status: int, request_id: str) -> Response:
    """The JSON error of the REST services: the message, and the error name in a header."""
    headers = {"x-amzn-errortype": code, "x-amzn-requestid": request_id}
    return Response(json.dumps({"message": message}), status, headers=headers, media_type=JSON_TYPE)


async def lock(session: AsyncSession, key_id: str) -> None:
    """Holds one key's lock until the transaction ends, so its counts do not race."""
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key_id})
