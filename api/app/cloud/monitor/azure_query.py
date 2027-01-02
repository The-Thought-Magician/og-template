"""Azure's log queries: a KQL query over a workspace or a resource, a batch of those, and a
workspace's table metadata.

A scope is a workspace, a resource or a Logs Ingestion rule, named in lower case. Its tables are the
log groups of this server with that scope, and a table's name is its group's name. A query reads the
rows of the table its first name names, within its timespan, and runs its operators over them. The
scope of a resource is the resource's own ID, which is a choice of this server (see the docs).
"""

import re
import time
from collections.abc import Mapping, Sequence
from contextlib import AsyncExitStack
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request
from app.cloud.monitor import logs
from app.cloud.monitor.azure_auth import allow
from app.cloud.monitor.azure_common import (
    MAX_BATCH,
    QUERY_ERROR,
    error_body,
    first,
    list_of,
    object_body,
    refusal,
)
from app.cloud.monitor.azure_kql import expressions_of, match_nodes, parse
from app.cloud.monitor.azure_kql_eval import (
    Env,
    cell,
    columns_of,
    flags,
    pipeline,
    split_leading_where,
    type_of,
)
from app.cloud.monitor.azure_time import span_of
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import LIST_LIMIT, Problem, Reply
from app.cloud.monitor.patterns import Matcher
from app.models import CloudLogEntry, CloudLogGroup

NAME = "azure"
# Facts: 500,000 records and about 100 MiB of data in one query; 100 workspaces a query.
MAX_ROWS = 500_000
MAX_BYTES = 100 * 1024 * 1024
MAX_SCOPES = 100
# Prefer wait: the service default is 3 minutes and the most is 10 minutes.
DEFAULT_WAIT = 180
MAX_WAIT = 600
FIRST_TABLE = "PrimaryResult"
# The rows read to name the columns of a table in the metadata.
META_SAMPLE = 200

Row = dict[str, Any]


def _row(entry: CloudLogEntry) -> Row:
    """An entry as a row: its fields, and its time as TimeGenerated."""
    return {**(entry.fields or {}), "TimeGenerated": entry.at}


def _prefer_text(text: str) -> dict[str, str]:
    """The Prefer header's options, such as wait=30 and include-statistics=true, in lower case."""
    found: dict[str, str] = {}
    for part in text.split(","):
        key, _, value = part.strip().partition("=")
        if key.strip():
            found[key.strip().lower()] = value.strip().lower()
    return found


def _wait(prefer: Mapping[str, str]) -> int:
    text = prefer.get("wait")
    if text is None:
        return DEFAULT_WAIT
    if not text.isdigit() or len(text) > 4 or not 1 <= int(text) <= MAX_WAIT:
        raise Problem("invalid", f"The wait must be 1 to {MAX_WAIT} seconds.")
    return int(text)


def _scopes(values: Sequence[str]) -> list[str]:
    """Lower-case scopes without repeats, in the order given. Refused when there are too many."""
    found = list(dict.fromkeys(value.lower() for value in values))
    if not found or len(found) > MAX_SCOPES:
        raise Problem("invalid", f"A query names 1 to {MAX_SCOPES} workspaces or resources.")
    return found


def _from_object(body: Mapping[str, Any]) -> tuple[str, str | None, list[str]]:
    """The query text, the timespan and the extra workspaces of a query body. Refused in the log
    API's words, as a bad query is."""
    text = body.get("query")
    if not isinstance(text, str) or not text.strip():
        raise Refused(QUERY_ERROR, "The query is required, and it must be text.", 400)
    timespan = body.get("timespan")
    if timespan is not None and not isinstance(timespan, str):
        raise Refused(QUERY_ERROR, "The timespan must be text.", 400)
    extra = body.get("workspaces") or []
    if not isinstance(extra, list) or not all(isinstance(item, str) and item for item in extra):
        raise Refused(QUERY_ERROR, "The workspaces must be a list of names.", 400)
    return text, timespan, extra


def _post_object(request: Request) -> dict[str, Any] | None:
    """The JSON object of a POST query. None, which Azure answers with 200 and no body, when the
    body
    is missing or is not sent as JSON."""
    if not request.body or not request.headers.get("content-type", "").lower().startswith(
        "application/json"
    ):
        return None
    return object_body(request)


def _keeper(where: tuple[Any, ...] | None, env: Env, budget: Budget) -> logs.Keep:
    """The scan's test for a chunk of entries: the leading `where`, or every entry when there is
    none."""

    async def keep(entries: list[CloudLogEntry]) -> list[bool]:
        if where is None:
            return [True] * len(entries)
        return await flags(where, [_row(entry) for entry in entries], env, budget)

    return keep


async def _has_data(session: AsyncSession, scopes: Sequence[str]) -> bool:
    count = await session.scalar(
        select(func.count())
        .select_from(CloudLogGroup)
        .where(CloudLogGroup.cloud == NAME, CloudLogGroup.scope.in_(list(scopes)))
    )
    return bool(count)


async def _groups(session: AsyncSession, scopes: Sequence[str], table: str) -> list[CloudLogGroup]:
    statement = (
        select(CloudLogGroup)
        .where(
            CloudLogGroup.cloud == NAME,
            CloudLogGroup.scope.in_(list(scopes)),
            CloudLogGroup.name == table,
        )
        .order_by(CloudLogGroup.scope)
        .limit(LIST_LIMIT)
    )
    return list((await session.execute(statement)).scalars().all())


def _failed(problem: Problem) -> Refused:
    """A query's refusal: a bad query is BadArgumentError, and a read over a limit is the base's."""
    if problem.kind == "invalid":
        return Refused(QUERY_ERROR, problem.message, 400)
    return refusal(problem)


async def _execute(
    call: Call,
    scopes: list[str],
    text: str,
    timespan: str | None,
    prefer: Mapping[str, str],
) -> dict[str, Any] | Reply:
    started = time.monotonic()
    query = parse(text)
    span = span_of(timespan, call.now) if timespan else None
    budget = Budget(rows=MAX_ROWS, seconds=float(_wait(prefer)), size=MAX_BYTES)
    if not await _has_data(call.session, scopes):
        return Reply(204)
    groups = await _groups(call.session, scopes, query.table)
    if not groups:
        raise Problem("invalid", f"Failed to resolve table expression named '{query.table}'.")
    env = Env(now=call.now)
    async with AsyncExitStack() as stack:
        for expression in expressions_of(query):
            for node in match_nodes(expression):
                env.matchers[id(node)] = await stack.enter_async_context(Matcher(node[2]))
        where, rest = split_leading_where(query.ops)
        rows: list[Row] = []
        for group in groups:
            kept, _ = await logs.scan(
                call.session,
                group,
                _keeper(where, env, budget),
                budget,
                limit=MAX_ROWS,
                start=span[0] if span else None,
                end=span[1] if span else None,
            )
            rows.extend(_row(entry) for entry in kept)
        rows.sort(key=lambda row: row["TimeGenerated"])
        rows, columns = await pipeline(rows, rest, env, budget)
    names = columns_of(rows, columns)
    body: dict[str, Any] = {
        "tables": [
            {
                "name": FIRST_TABLE,
                "columns": [
                    {"name": name, "type": type_of([row.get(name) for row in rows])}
                    for name in names
                ],
                "rows": [[cell(row.get(name)) for name in names] for row in rows],
            }
        ]
    }
    if prefer.get("include-statistics") == "true":
        body["statistics"] = {"query": {"executionTime": round(time.monotonic() - started, 6)}}
    if prefer.get("include-render") == "true":
        body["render"] = {"visualization": None}
    return body


async def _run(
    call: Call, scopes: list[str], text: str, timespan: str | None, prefer: Mapping[str, str]
) -> dict[str, Any] | Reply:
    """A query, with its refusals in the log API's words."""
    try:
        return await _execute(call, _scopes(scopes), text, timespan, prefer)
    except Problem as problem:
        raise _failed(problem) from None


def _object(request: Request, query: Mapping[str, list[str]]) -> dict[str, Any] | None:
    """The query of a call: the URL's parameters for a GET, the JSON object for a POST."""
    if request.method == "GET":
        return {"query": first(query, "query"), "timespan": first(query, "timespan")}
    return _post_object(request)


async def workspace_query(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any] | Reply:
    allow(caller, names["workspace"].lower())
    body = _object(call.request, query)
    if body is None:
        return Reply(200)
    text, timespan, extra = _from_object(body)
    for item in extra:
        allow(caller, item.lower())
    return await _run(
        call,
        [names["workspace"], *extra],
        text,
        timespan,
        _prefer_text(call.request.headers.get("prefer", "")),
    )


async def resource_query(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any] | Reply:
    resource = "/" + names["resource"]
    allow(caller, resource.lower())
    body = _object(call.request, query)
    if body is None:
        return Reply(200)
    text, timespan, extra = _from_object(body)
    for item in extra:
        allow(caller, item.lower())
    return await _run(
        call,
        [resource, *extra],
        text,
        timespan,
        _prefer_text(call.request.headers.get("prefer", "")),
    )


async def _metadata_of(call: Call, scope: str) -> dict[str, Any]:
    """The tables of a scope, with the columns each table's first rows have."""
    groups = list(
        (
            await call.session.execute(
                select(CloudLogGroup)
                .where(CloudLogGroup.cloud == NAME, CloudLogGroup.scope == scope)
                .order_by(CloudLogGroup.name)
                .limit(LIST_LIMIT)
            )
        )
        .scalars()
        .all()
    )
    tables = []
    for group in groups:
        rows = [_row(entry) for entry in await logs.page(call.session, group, limit=META_SAMPLE)]
        columns = [
            {
                "name": name,
                "description": "",
                "type": type_of([row.get(name) for row in rows]),
                "isPreferredFacet": False,
                "source": "",
            }
            for name in columns_of(rows, None)
        ]
        tables.append(
            {
                "id": group.name,
                "name": group.name,
                "description": "",
                "timespanColumn": "TimeGenerated",
                "labels": {},
                "tags": {},
                "properties": {},
                "related": {},
                "columns": columns,
            }
        )
    return {
        "categories": [],
        "resourceTypes": [],
        "solutions": [],
        "tables": tables,
        "functions": [],
        "queries": [],
        "applications": [],
        "workspaces": [],
        "resources": [],
        "permissions": {"workspaces": []},
    }


async def metadata(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    scope = names["workspace"].lower()
    allow(caller, scope)
    return await _metadata_of(call, scope)


async def _one(call: Call, caller: Caller, item: Any) -> dict[str, Any]:
    """One request of a batch, in its own savepoint, so a failed one leaves the others as they
    are."""
    if not isinstance(item, dict):
        return {
            "id": "",
            "status": 400,
            "body": error_body(QUERY_ERROR, "A batch request must be an object."),
            "headers": {},
        }
    item_id = str(item.get("id", ""))
    try:
        async with call.session.begin_nested():
            result = await _batch_item(call, caller, item)
    except Refused as refused:
        return {
            "id": item_id,
            "status": refused.status,
            "body": error_body(refused.code, refused.message),
            "headers": {},
        }
    except Problem as problem:
        failed = _failed(problem)
        return {
            "id": item_id,
            "status": failed.status,
            "body": error_body(failed.code, failed.message),
            "headers": {},
        }
    if isinstance(result, Reply):
        return {"id": item_id, "status": result.status, "body": result.body, "headers": {}}
    return {"id": item_id, "status": 200, "body": result, "headers": {}}


async def _batch_item(call: Call, caller: Caller, item: dict[str, Any]) -> dict[str, Any] | Reply:
    """A batch request: a query of a workspace or of a resource, or a workspace's metadata."""
    method = str(item.get("method", "POST")).upper()
    if method not in ("GET", "POST"):
        raise Problem("invalid", "A batch request is a GET or a POST.")
    body = item.get("body") or {}
    if not isinstance(body, dict):
        raise Problem("invalid", "The body of a batch request must be an object.")
    headers = item.get("headers") or {}
    prefer = _prefer_text(
        str(headers.get("Prefer", headers.get("prefer", ""))) if isinstance(headers, dict) else ""
    )
    relative = str(item.get("path", "")).strip("/")
    resource = re.fullmatch(r"(subscriptions/.+)/query", relative)
    if resource is not None:
        target = "/" + resource.group(1)
        allow(caller, target.lower())
        text, timespan, extra = _from_object(body)
        for name in extra:
            allow(caller, name.lower())
        return await _run(call, [target, *extra], text, timespan, prefer)
    workspace = str(item.get("workspace", ""))
    if not workspace:
        raise Problem("invalid", "A batch request names its workspace.")
    allow(caller, workspace.lower())
    if relative == "query":
        text, timespan, extra = _from_object(body)
        for name in extra:
            allow(caller, name.lower())
        return await _run(call, [workspace, *extra], text, timespan, prefer)
    if relative == "metadata":
        return await _metadata_of(call, workspace.lower())
    raise Problem("invalid", "The batch path is not one this server runs.")


async def batch(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    body = object_body(call.request)
    requests = list_of(body.get("requests"), "requests")
    if not requests or len(requests) > MAX_BATCH:
        raise Problem("invalid", f"A batch has 1 to {MAX_BATCH} requests.")
    answers = []
    for item in requests:
        answers.append(await _one(call, caller, item))
    return {"responses": answers}
