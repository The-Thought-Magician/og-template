"""Prepare and query calls of the Borneo protocol, over the same query engine as the JSON API.

A prepared statement is the statement text with a keyed tag in front, made with the server secret.
The client sends that blob back with each query, so a query runs only on a statement this machine
prepared; a blob that does not check is refused. The answer is a simple result list, so the client
does not need a query plan of its own.
"""

import hashlib
import hmac
import json
from typing import Any

from app.cloud.auth import server_secret
from app.cloud.data import oracle_query as engine
from app.cloud.data import oracle_rows as rows
from app.cloud.data import oracle_tables as tables
from app.cloud.data.oracle_borneo_codes import (
    ILLEGAL_ARGUMENT,
    OPERATION_NOT_SUPPORTED,
    UNSUPPORTED_QUERY_VERSION,
    BorneoError,
    Frame,
    token_text,
)
from app.cloud.data.oracle_borneo_values import row_to_nson, to_json
from app.cloud.data.oracle_sql import Select, SqlError
from app.cloud.data.tables_oracle import NosqlTable
from app.cloud.secret_store import digest

QUERY_VERSIONS = (3, 4)
SELECT_OPERATION = 5  # the client's number for a SELECT, in a prepare reply
TAG_SIZE = 32


def _tag(secret: str, raw: bytes) -> bytes:
    return hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).digest()


def _blob_of(secret: str, text: str) -> bytes:
    raw = text.encode("utf-8")
    return _tag(secret, raw) + raw


def _text_of(secret: str, blob: bytes) -> str:
    """The statement a blob holds, if this machine made the blob. Refused otherwise."""
    refused = BorneoError(ILLEGAL_ARGUMENT, "The prepared query is not one this machine made.")
    if len(blob) <= TAG_SIZE:
        raise refused
    raw = blob[TAG_SIZE:]
    if not hmac.compare_digest(blob[:TAG_SIZE], _tag(secret, raw)):
        raise refused
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise refused from None


def _parse(text: str, variables: dict[str, Any] | None = None) -> tuple[Select, dict[str, Any]]:
    """The statement as the query engine reads it. Its own syntax errors come back as a sentence."""
    try:
        return engine.parse_query(text, variables)
    except SqlError as error:
        raise BorneoError(ILLEGAL_ARGUMENT, str(error)) from None


def _version_checked(frame: Frame) -> None:
    if frame.payload.get("qv") not in QUERY_VERSIONS:
        raise BorneoError(
            UNSUPPORTED_QUERY_VERSION,
            "Invalid query version: this machine answers queries in version 3 and 4.",
        )


def _bind(frame: Frame) -> dict[str, Any]:
    """The bind variables: a list of {name, value} maps, with each value as the JSON shape."""
    raw = frame.payload.get("bv") or []
    if not isinstance(raw, list):
        raise BorneoError(ILLEGAL_ARGUMENT, "The bind variables are not a list.")
    values: dict[str, Any] = {}
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("m"), str):
            raise BorneoError(ILLEGAL_ARGUMENT, "A bind variable has no name.")
        values[item["m"]] = to_json(item.get("l"))
    return values


async def prepare(frame: Frame) -> dict[str, Any]:
    _version_checked(frame)
    text = frame.payload.get("st")
    if not isinstance(text, str):
        raise BorneoError(ILLEGAL_ARGUMENT, "The statement is missing.")
    statement, _ = _parse(text)
    body: dict[str, Any] = {
        "pq": _blob_of(server_secret(frame.who.call.settings), text),
        "n": statement.table,
        "qo": SELECT_OPERATION,
    }
    if frame.payload.get("gq") is True:
        body["qs"] = json.dumps(engine.prepared(text), sort_keys=True)
    if frame.payload.get("gs") is True:
        raise BorneoError(
            OPERATION_NOT_SUPPORTED, "The result schema of a query is not built here."
        )
    return body


async def query(frame: Frame) -> dict[str, Any]:
    """One page of a query: the rows, the usage, and a token when more rows may follow. A query
    sent as text is prepared here, and its reply holds the prepared blob the client keeps."""
    _version_checked(frame)
    secret = server_secret(frame.who.call.settings)
    prepared = frame.payload.get("is") is True
    if prepared:
        blob = frame.payload.get("pq")
        if not isinstance(blob, bytes | bytearray):
            raise BorneoError(ILLEGAL_ARGUMENT, "The prepared query is missing.")
        text = _text_of(secret, bytes(blob))
    else:
        sent = frame.payload.get("st")
        if not isinstance(sent, str):
            raise BorneoError(ILLEGAL_ARGUMENT, "The statement is missing.")
        text = sent
        blob = _blob_of(secret, text)
    statement, variables = _parse(text, _bind(frame))
    table = await _query_table(frame, statement)
    settings = frame.who.settings
    limit = _limit(frame.payload.get("nl"), settings.oracle_nosql_page_limit)
    kilobytes = frame.payload.get("mr")
    max_bytes = (
        kilobytes * 1024
        if isinstance(kilobytes, int) and kilobytes > 0
        else (settings.oracle_nosql_query_bytes)
    )
    token = frame.payload.get("ck")
    page = token_text(token) if isinstance(token, bytes | bytearray) else None
    items, next_token, read = await engine.run(
        frame.session,
        table,
        statement,
        variables,
        secret,
        settings,
        frame.now,
        page,
        limit,
        max_bytes,
        settings.oracle_nosql_query_seconds,
        digest(text, sorted(variables.items())),
    )
    types = {name: column.type for name, column in rows.columns_of(table).items()}
    body: dict[str, Any] = {
        "qr": [row_to_nson(item, types) for item in items],
        "c": {"ru": read, "rk": read, "wu": 0, "wk": 0},
        "re": next_token is not None,
    }
    if next_token is not None:
        body["ck"] = next_token.encode("utf-8")
    if not prepared:
        # The client keeps these, and sends the blob with the next page instead of the text.
        body |= {"pq": bytes(blob), "n": statement.table, "qo": SELECT_OPERATION}
    return body


def _limit(asked: Any, page_limit: int) -> int:
    """The rows one page may hold: the client's number, never more than this machine's page."""
    if isinstance(asked, int) and 0 < asked < page_limit:
        return asked
    return page_limit


async def _query_table(frame: Frame, statement: Select) -> NosqlTable:
    table = await rows.find_table(frame.session, statement.table, frame.compartment)
    tables._guard(frame.who, table)
    return table
