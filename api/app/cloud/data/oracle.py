"""Oracle NoSQL Database calls on our own server: the SDK's JSON API at `/20190828`, and the Borneo
client's binary protocol (NSON) at `/V2/nosql/data`, answered by oracle_borneo.py.

The JSON API is answered in the SDK's shapes and checked with the OCI signature, as the secrets
and queue calls are. Tables live in Postgres (tables_oracle.py); each call is one transaction. A
key whose `oracle_nosql` settings are off is refused before anything else.
"""

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, unquote

from starlette.responses import Response

from app.cloud import auth, secret_store
from app.cloud.auth import server_secret
from app.cloud.call import Call, Refused
from app.cloud.data import oracle_borneo as borneo
from app.cloud.data import oracle_query as query
from app.cloud.data import oracle_rows as rows
from app.cloud.data import oracle_shape as shape
from app.cloud.data import oracle_tables as tables
from app.cloud.data.oracle_sql import SqlError
from app.cloud.data.oracle_tables import Who, reply
from app.cloud.data.settings_oracle import NosqlSettings
from app.models import CloudKey

PREFIX = "/20190828/"
BORNEO_PATH = "/V2/nosql/data"
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)
OFF = Refused(
    "OperationNotSupported",
    "Oracle NoSQL is off on this machine; set ORACLE_NOSQL_ENABLED=true to turn it on.",
    400,
)
BODY_METHODS = frozenset({"POST", "PUT"})


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return raw_path.startswith(PREFIX) or raw_path == BORNEO_PATH


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )


async def answer(call: Call) -> Response:
    settings = NosqlSettings()
    if not settings.oracle_nosql_enabled:
        raise OFF
    # The Borneo client leaves a data call's body out of its signature (it signs the body only for
    # table and replica changes), so the body headers are optional here.
    caller = await auth.oracle_caller(call, body_signed=False)
    key = await call.session.get(CloudKey, caller.key_id)
    prefix = (key.settings or {}).get("table_prefix") if key is not None else None
    # A prefix that is not text gives no table at all, rather than a failed comparison.
    who = Who(call, prefix if isinstance(prefix, str) else None, settings)
    if call.request.raw_path == BORNEO_PATH:
        if call.request.method != "POST":
            raise Refused("MethodNotAllowed", "The Borneo protocol takes POST only.", 405)
        return await borneo.answer(call, who)
    segments = [unquote(part) for part in call.request.raw_path.split("/")[2:]]
    pairs = parse_qsl(call.request.query, keep_blank_values=True)
    q = {name: value for name, value in pairs if name != "key"}
    keys = [value for name, value in pairs if name == "key"]
    body = shape.body_of(call.request.body) if call.request.method in BODY_METHODS else {}
    return await _route(who, call.request.method, segments, q, keys, body)


def _limit(q: dict[str, str], default: int) -> int:
    text = q.get("limit")
    if text is None:
        return default
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= default:
        raise shape.invalid(f"limit must be a whole number from 1 to {default}.")
    return int(text)


def _flag(q: dict[str, str], name: str) -> bool:
    return q.get(name, "false").lower() == "true"


def _no(kind: str) -> Refused:
    return tables.refuse_not_built(kind)


async def _route(
    who: Who, method: str, seg: list[str], q: dict[str, str], keys: list[str], body: dict[str, Any]
) -> Response:
    now = who.call.now
    compartment = q.get("compartmentId")
    if seg == ["tables"]:
        if method == "POST":
            return await tables.create_table(who, body, now)
        if method == "GET":
            limit = _limit(q, who.settings.oracle_nosql_page_limit)
            return await tables.list_tables(who, compartment, q.get("name"), limit, q.get("page"))
    if len(seg) >= 2 and seg[0] == "tables":
        name, rest = seg[1], seg[2:]
        if not rest:
            return await _table(who, method, name, q, body, now)
        if rest == ["actions", "changeCompartment"] and method == "POST":
            return await tables.change_compartment(who, name, body, now)
        if rest == ["indexes"]:
            if method == "POST":
                return await tables.create_index(who, name, body, now)
            if method == "GET":
                return await tables.list_indexes(who, name, compartment)
        if len(rest) == 2 and rest[0] == "indexes":
            if method == "GET":
                return await tables.get_index(who, name, rest[1], compartment)
            if method == "DELETE":
                return await tables.delete_index(
                    who, name, rest[1], compartment, _flag(q, "isIfExists"), now
                )
        if rest == ["rows"]:
            return await _row(who, method, name, q, keys, body, now)
        if rest == ["usage"] and method == "GET":
            return reply(who.call, tables.usage_list())
        if rest[:1] == ["replicas"]:
            raise _no("replicas")
    if seg == ["workRequests"] and method == "GET":
        return await tables.list_work(
            who, compartment, _limit(q, who.settings.oracle_nosql_page_limit), q.get("page")
        )
    if len(seg) >= 2 and seg[0] == "workRequests":
        return await _work(who, method, seg[1:], now)
    if seg == ["configuration"]:
        if method == "GET":
            return reply(who.call, tables.configuration())
        if method == "PUT":
            return reply(who.call, tables.configuration_update(body))
    if seg == ["configuration", "actions", "unassignkmskey"]:
        raise _no("kms")
    if seg == ["query"] and method == "POST":
        return await _query(who, body, q, now)
    if seg in (["query", "prepare"], ["query", "summarize"]) and method == "GET":
        return _query_info(who, seg[1], q)
    raise Refused("NotFound", "There is no operation at that path and method.", 404)


async def _table(
    who: Who, method: str, name: str, q: dict[str, str], body: dict[str, Any], now: datetime
) -> Response:
    compartment = q.get("compartmentId")
    if method == "GET":
        return await tables.get_table(who, name, compartment)
    if method == "PUT":
        if_match = who.call.request.headers.get("if-match")
        return await tables.update_table(who, name, body, now, if_match)
    if method == "DELETE":
        return await tables.delete_table(who, name, compartment, _flag(q, "isIfExists"), now)
    raise Refused("MethodNotAllowed", "This operation does not take that method.", 405)


async def _row(
    who: Who,
    method: str,
    name: str,
    q: dict[str, str],
    keys: list[str],
    body: dict[str, Any],
    now: datetime,
) -> Response:
    table = await rows.find_table(who.session, name.lower(), q.get("compartmentId"))
    tables._guard(who, table)
    columns = {c.name: c.type for c in rows.columns_of(table).values()}
    if method == "GET":
        key = shape.key_values(keys, columns)
        outcome = await rows.get(who.session, table, key, now)
        return reply(who.call, rows.get_json(outcome))
    if method == "PUT":
        if body.get("isExactMatch"):
            raise Refused("OperationNotSupported", "isExactMatch is not built; use if-match.", 400)
        if_match = who.call.request.headers.get("if-match")
        outcome = await rows.put(who.session, table, body, now, if_match)
        return reply(who.call, rows.row_json(outcome))
    if method == "DELETE":
        key = shape.key_values(keys, columns)
        if_match = who.call.request.headers.get("if-match")
        outcome = await rows.delete(who.session, table, key, now, if_match)
        return reply(who.call, {"isSuccess": outcome.ok, "usage": {"writeUnitsConsumed": 1}})
    raise Refused("MethodNotAllowed", "This operation does not take that method.", 405)


async def _work(who: Who, method: str, rest: list[str], now: datetime) -> Response:
    work_id = rest[0]
    if len(rest) == 1:
        if method == "GET":
            return await tables.get_work(who, work_id)
        if method == "DELETE":
            return await tables.delete_work(who, work_id)
    if len(rest) == 2 and method == "GET":
        if rest[1] == "errors":
            return await tables.work_errors(who, work_id)
        if rest[1] == "logs":
            return await tables.work_logs(who, work_id)
    raise Refused("NotFound", "There is no operation at that path and method.", 404)


async def _query(who: Who, body: dict[str, Any], q: dict[str, str], now: datetime) -> Response:
    text = shape.text_of(body, "statement") or ""
    try:
        statement, variables = query.parse_query(text, body.get("variables"))
    except SqlError as error:
        raise shape.invalid(str(error)) from None
    table = await rows.find_table(
        who.session, statement.table, shape.text_of(body, "compartmentId")
    )
    tables._guard(who, table)
    settings = who.settings
    limit = _limit(q, settings.oracle_nosql_page_limit)
    millis = shape.whole_of(body, "timeoutInMs", 1, 60_000)
    seconds = (millis or settings.oracle_nosql_query_seconds * 1000) / 1000
    kilobytes = shape.whole_of(body, "maxReadInKBs", 1, 1 << 20)
    max_bytes = kilobytes * 1024 if kilobytes else settings.oracle_nosql_query_bytes
    digest = secret_store.digest(text, sorted(variables.items()))
    items, token, read = await query.run(
        who.session, table, statement, variables, server_secret(who.call.settings),
        settings, now, q.get("page"), limit, max_bytes, seconds, digest,
    )  # fmt: skip
    usage = {"readUnitsConsumed": read, "writeUnitsConsumed": 0}
    extra = {"opc-next-page": token} if token else None
    return reply(who.call, {"items": items, "usage": usage}, extra=extra)


def _query_info(who: Who, kind: str, q: dict[str, str]) -> Response:
    text = q.get("statement") or ""
    if kind == "summarize":
        return reply(who.call, query.summary(text))
    try:
        return reply(who.call, query.prepared(text))
    except SqlError as error:
        raise shape.invalid(str(error)) from None
