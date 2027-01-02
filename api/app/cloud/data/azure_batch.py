"""The $batch of Table Storage: one changeset of entity changes, all or nothing.

The batch is a multipart body: a batch part holds one changeset part, and each change in it is
an HTTP message. Every change must name the same table and partition, at most 100 changes, and
each entity once. A change that fails undoes the whole batch, because the refusal leaves the
call's transaction unmade. The answer is 202 with one HTTP response per change, as the service
gives it.
"""

import json
import re
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import unquote, urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.data import azure_codec as codec
from app.cloud.data import azure_entities as entities
from app.cloud.data.azure_errors import Failure, table

MAX_OPERATIONS = 100
MAX_BYTES = 4 * 1024 * 1024
BOUNDARY = re.compile(r"boundary=\"?([^\";\s]+)")
TABLE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{2,62}")
KEY = re.compile(
    r"(?P<table>[A-Za-z][A-Za-z0-9]{2,62})\(PartitionKey='(?P<pk>(?:[^']|'')*)',\s*RowKey='(?P<rk>(?:[^']|'')*)'\)"
)
CHANGES = frozenset({"POST", "PUT", "PATCH", "MERGE", "DELETE"})
PHRASES = {201: "Created", 204: "No Content"}


def _refuse(message: str, status: int = 400) -> Failure:
    return table("InvalidInput", message, status)


def _load(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        raise _refuse("A change body is not JSON.") from None
    if not isinstance(value, dict):
        raise _refuse("A change body is not a JSON object.")
    return value


def _sections(text: str, boundary: str) -> list[str]:
    """The text between the boundary lines of one multipart level."""
    out: list[str] = []
    current: list[str] | None = None
    for line in text.replace("\r\n", "\n").split("\n"):
        if line in (f"--{boundary}", f"--{boundary}--"):
            if current is not None:
                out.append("\n".join(current))
            current = None if line.endswith("--") else []
        elif current is not None:
            current.append(line)
    return out


def _boundary(text: str) -> str | None:
    found = BOUNDARY.search(text)
    return found.group(1) if found else None


def _change(section: str, account: str) -> tuple[str, str, dict[str, str], str]:
    """The verb, the path within the account, the headers and the body of one HTTP change."""
    _, _, http = section.partition("\n\n")
    request_line, _, rest = http.partition("\n")
    head, _, body = rest.partition("\n\n")
    parts = request_line.split(" ")
    if len(parts) < 2 or parts[0] not in CHANGES:
        raise _refuse("Only changes are allowed in a batch: POST, PUT, PATCH, MERGE or DELETE.")
    path = unquote(urlsplit(parts[1]).path).lstrip("/")
    if path.startswith(f"{account}/"):
        path = path[len(account) + 1 :]
    headers: dict[str, str] = {}
    for line in head.split("\n"):
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    return parts[0], path, headers, body


def parse(
    body: bytes, content_type: str, account: str
) -> list[tuple[str, str, dict[str, str], str]]:
    """The changes of a batch, checked for their count, size and shape."""
    if len(body) > MAX_BYTES:
        raise _refuse("The transaction request was too large.", 413)
    outer = _boundary(content_type)
    if outer is None:
        raise _refuse("The batch needs a multipart boundary.")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise _refuse("The batch is not UTF-8 text.") from None
    sections = _sections(text, outer)
    if len(sections) != 1:
        raise _refuse("A batch holds exactly one changeset.")
    inner = _boundary(sections[0])
    if inner is None:
        raise _refuse("The changeset needs a boundary.")
    changes = [_change(section, account) for section in _sections(sections[0], inner)]
    if not changes or len(changes) > MAX_OPERATIONS:
        raise _refuse("A batch holds from 1 to 100 changes.")
    return changes


def address(path: str) -> tuple[str, tuple[str, str] | None]:
    """The table of a change, and its entity key. An insert names only the table."""
    if TABLE_NAME.fullmatch(path):
        return path, None
    found = KEY.fullmatch(path)
    if found is None:
        raise _refuse("A change needs an entity address with PartitionKey and RowKey.")
    return found["table"], (found["pk"].replace("''", "'"), found["rk"].replace("''", "'"))


Planned = tuple[str, str, tuple[str, str], dict[str, str], str]


def planned(changes: list[tuple[str, str, dict[str, str], str]]) -> list[Planned]:
    """Each change with its table and entity key. An insert's key is read from its body, so the
    key a signed link is checked against is the one the insert writes."""
    out: list[Planned] = []
    for verb, path, headers, body in changes:
        if verb == "POST":
            value = _load(body)
            name = address(path)[0]
            key = (str(value.get("PartitionKey", "")), str(value.get("RowKey", "")))
        else:
            name, found = address(path)
            if found is None:
                raise _refuse("A change needs an entity address with PartitionKey and RowKey.")
            key = found
        out.append((verb, name, key, headers, body))
    if len({name for _, name, _, _, _ in out}) != 1:
        raise _refuse("All changes of a batch must name the same table.")
    if len({key[0] for _, _, key, _, _ in out}) > 1:
        raise _refuse("All changes of a batch must share one PartitionKey.")
    if len({key for _, _, key, _, _ in out}) != len(out):
        raise _refuse("An entity may appear only once in a batch.")
    return out


async def run(
    session: AsyncSession,
    account: str,
    changes: list[tuple[str, str, dict[str, str], str]],
    now: datetime,
) -> list[str]:
    """Makes the changes in the caller's transaction. Returns the HTTP message of each one."""
    plan = planned(changes)
    name = plan[0][1]
    replies = []
    for verb, _, key, headers, body in plan:
        replies.append(await _one(session, account, name, verb, key, headers, body, now))
    return replies


async def _one(
    session: AsyncSession,
    account: str,
    name: str,
    verb: str,
    key: tuple[str, str],
    headers: dict[str, str],
    body: str,
    now: datetime,
) -> str:
    if_match = headers.get("if-match")
    if verb == "POST":
        row, wire = await entities.insert(session, account, name, _load(body), now)
        return _reply(201, json.dumps(wire), row.stamp)
    if verb == "DELETE":
        if if_match is None:
            raise _refuse("An If-Match header is needed to delete an entity.")
        await entities.delete(session, account, name, key, if_match)
        return _reply(204, "", None)
    row = await entities.write(
        session,
        account,
        name,
        key,
        _load(body),
        now,
        merge=verb in ("PATCH", "MERGE"),
        if_match=if_match,
        upsert=if_match is None,
    )
    return _reply(204, "", row.stamp)


def _reply(status: int, body: str, stamp: datetime | None) -> str:
    lines = [f"HTTP/1.1 {status} {PHRASES[status]}", "DataServiceVersion: 3.0"]
    if stamp is not None:
        lines.append(f"ETag: {codec.etag_of(stamp)}")
    if body:
        lines += ["Content-Type: application/json;odata=minimalmetadata", "", body]
    return "\n".join(lines)


def answer(replies: list[str]) -> tuple[str, str]:
    """The multipart answer and its Content-Type, with the replies of the changes in order."""
    outer = f"batchresponse_{uuid.uuid4()}"
    inner = f"changesetresponse_{uuid.uuid4()}"
    out = [f"--{outer}", f"Content-Type: multipart/mixed; boundary={inner}", ""]
    for reply in replies:
        out += [
            f"--{inner}",
            "Content-Type: application/http",
            "Content-Transfer-Encoding: binary",
            "",
            reply,
        ]
    out += [f"--{inner}--", f"--{outer}--", ""]
    return "\r\n".join(out), f"multipart/mixed; boundary={outer}"
