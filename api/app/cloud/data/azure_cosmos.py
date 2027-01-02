"""The Cosmos DB for NoSQL calls: the account, databases, containers, documents and partition
key ranges. Users and offers are in azure_cosmos_users.

The SDK's paths carry no account name, so a call is Cosmos's when its authorization header has
the `type=` form that Cosmos signs with. Stored procedures, triggers and user functions are
refused by name: they run code on a server that has no script runtime here. The topology lists
the regions of an account, so it is refused too: this server has one region.
"""

from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from app.cloud.auth import public_url
from app.cloud.call import Call
from app.cloud.data import azure_cosmos_auth as auth
from app.cloud.data import azure_cosmos_items as items
from app.cloud.data import azure_cosmos_unique as unique
from app.cloud.data.azure_cosmos_common import (
    _body,
    _container,
    _database,
    _is_query,
    _json,
    _name,
    _new_rid,
    _query_resources,
    _query_text,
    _result_headers,
    _scope,
    _segments,
    offer_header,
    page_rows,
)
from app.cloud.data.azure_cosmos_users import _offers, _users
from app.cloud.data.azure_errors import cosmos
from app.cloud.data.settings_azure import load
from app.cloud.data.tables_azure import (
    AzureContainer,
    AzureDatabase,
    AzureItem,
    AzureUser,
    AzureUserPermission,
)

PARTITION_KIND = "Hash"
# A hierarchical partition key: two or three paths, version 2, as Cosmos documents it.
MULTI_KIND = "MultiHash"
MAX_LEVELS = 3
RUN_CODE = frozenset({"sprocs", "triggers", "udfs"})
RUN_REFUSAL = (
    "Stored procedures, triggers and user functions run code, and are not built on this server."
)


def matches(raw_path: str, headers: Mapping[str, str]) -> bool:
    """Whether a call is Cosmos's: its authorization header has the form Cosmos signs with."""
    header = unquote(headers.get("authorization", ""))
    return header.startswith("type=") and ("x-ms-date" in headers or "x-ms-version" in headers)


async def answer(call: Call, caller: auth.CosmosCaller) -> Response:
    request = call.request
    segments = _segments(request.raw_path)
    method = request.method
    if not segments:
        if method != "GET":
            raise cosmos("MethodNotAllowed", "Only GET is allowed on the account.", 405)
        return _account(call, caller)
    head = segments[0]
    if head == "offers":
        return await _offers(call, caller, segments[1:])
    if head == "topology":
        raise cosmos(
            "BadRequest",
            "Topology lists the regions of an account; this server has one region.",
            400,
        )
    if head != "dbs":
        raise cosmos("BadRequest", "This path is not a Cosmos resource on this server.", 400)
    if len(segments) >= 5 and segments[2] == "colls" and segments[4] in RUN_CODE:
        raise cosmos("BadRequest", RUN_REFUSAL, 400)
    return await _dbs(call, caller, segments[1:])


def _account(call: Call, caller: auth.CosmosCaller) -> Response:
    # The clients go on at the address given here. The account is the first label of the address the
    # client called, so that host is given back, with the scheme of the server's public address.
    scheme = public_url(call.settings).partition("://")[0]
    url = f"{scheme}://{call.request.headers.get('host', '')}"
    body = {
        "id": caller.account,
        "_rid": caller.account,
        "_self": "",
        "media": "//media/",
        "addresses": {"_self": "", "resource": "addresses/"},
        "_dbs": "//dbs/",
        "writableLocations": [{"name": "Local", "databaseAccountEndpoint": url}],
        "readableLocations": [{"name": "Local", "databaseAccountEndpoint": url}],
        "enableMultipleWriteLocations": False,
        "userConsistencyPolicy": {"defaultConsistencyLevel": "Session"},
        "continuousBackupEnabled": False,
    }
    return _json(body, 200, call.request.request_id)


def _db_body(row: AzureDatabase) -> dict[str, Any]:
    return {
        "id": row.id,
        "_rid": row.rid,
        "_self": f"dbs/{row.rid}/",
        "_etag": f'"{row.rid}"',
        "_colls": "colls/",
        "_users": "users/",
        "_ts": int(row.created_at.timestamp()) if row.created_at else 0,
    }


async def _dbs(call: Call, caller: auth.CosmosCaller, rest: list[str]) -> Response:
    rid = call.request.request_id
    method = call.request.method
    session = call.session
    if not rest:
        if method == "GET":
            stmt = select(AzureDatabase).where(
                AzureDatabase.account == caller.account,
                AzureDatabase.id.startswith(caller.prefix, autoescape=True),
            )
            rows, headers = await page_rows(
                session, stmt, AzureDatabase.id, lambda row: row.id, call
            )
            bodies = [_db_body(row) for row in rows]
            return _json(
                {"_rid": "", "Databases": bodies, "_count": len(bodies)}, 200, rid, headers
            )
        if method == "POST" and _is_query(call):
            return await _query_resources(
                call, caller, [_db_body(row) for row in await _all_dbs(session, caller)]
            )
        if method == "POST":
            return await _create_database(call, caller)
        raise cosmos("MethodNotAllowed", "Databases take GET, POST or a query.", 405)
    database = rest[0]
    if len(rest) == 1:
        if method == "GET":
            return _json(_db_body(await _database(call, caller, database)), 200, rid)
        if method == "DELETE":
            await _drop_database(call, caller, await _database(call, caller, database))
            return _json(None, 204, rid)
        raise cosmos("MethodNotAllowed", "A database takes GET or DELETE.", 405)
    kind = rest[1]
    if kind == "colls":
        return await _colls(call, caller, database, rest[2:])
    if kind == "users":
        return await _users(call, caller, database, rest[2:])
    raise cosmos("BadRequest", "This path is not a Cosmos resource on this server.", 400)


async def _all_dbs(session: Any, caller: auth.CosmosCaller) -> list[AzureDatabase]:
    """Every database a query over databases may read. Past the scan limit the query is refused."""
    limit = load().azure_data_scan_rows
    stmt = (
        select(AzureDatabase)
        .where(
            AzureDatabase.account == caller.account,
            AzureDatabase.id.startswith(caller.prefix, autoescape=True),
        )
        .order_by(AzureDatabase.id)
        .limit(limit + 1)
    )
    rows = list((await session.scalars(stmt)).all())
    if len(rows) > limit:
        raise cosmos("BadRequest", "This query reads more databases than one call allows.", 400)
    return rows


async def _create_database(call: Call, caller: auth.CosmosCaller) -> Response:
    body = _body(call)
    name = _name(body.get("id") if isinstance(body, dict) else None)
    if not name.startswith(caller.prefix):
        raise cosmos("Forbidden", "This key may not make a database with that name.", 403)
    row = AzureDatabase(account=caller.account, id=name, rid=_new_rid(), created_at=call.now)
    try:
        async with call.session.begin_nested():
            call.session.add(row)
            await call.session.flush()
    except IntegrityError:
        raise cosmos(
            "Conflict", "Resource with specified id or name already exists.", 409
        ) from None
    return _json(_db_body(row), 201, call.request.request_id)


async def _drop_database(call: Call, caller: auth.CosmosCaller, row: AzureDatabase) -> None:
    session = call.session
    scoped = (caller.account, row.id)
    for model in (AzureItem, AzureUserPermission, AzureUser, AzureContainer):
        await session.execute(
            delete(model).where(model.account == scoped[0], model.database == scoped[1])
        )
    await session.delete(row)
    await session.flush()


async def _colls(call: Call, caller: auth.CosmosCaller, database: str, rest: list[str]) -> Response:
    """The containers of a database: list and create; then one container's read, replace and
    delete, its partition key ranges, and its documents."""
    rid = call.request.request_id
    method = call.request.method
    await _database(call, caller, database)
    if not rest:
        if method == "GET":
            stmt = select(AzureContainer).where(
                AzureContainer.account == caller.account, AzureContainer.database == database
            )
            rows, headers = await page_rows(
                call.session, stmt, AzureContainer.id, lambda row: row.id, call
            )
            bodies = [_container_body(row, database) for row in rows]
            return _json(
                {"_rid": "", "DocumentCollections": bodies, "_count": len(bodies)},
                200,
                rid,
                headers,
            )
        if method == "POST":
            return await _create_container(call, caller, database)
        raise cosmos("MethodNotAllowed", "Containers take GET or POST.", 405)
    name = rest[0]
    if len(rest) == 1:
        if method == "GET":
            row = await _container(call, caller, database, name, False)
            return _json(_container_body(row, database), 200, rid)
        if method == "PUT":
            return await _replace_container(call, caller, database, name)
        if method == "DELETE":
            row = await _container(call, caller, database, name, True)
            await _drop_container(call, caller, database, row)
            return _json(None, 204, rid)
        raise cosmos("MethodNotAllowed", "A container takes GET, PUT or DELETE.", 405)
    if rest[1] == "docs":
        return await _docs(call, caller, database, name, rest[2:])
    if rest[1] == "pkranges" and len(rest) == 2 and method == "GET":
        await _container(call, caller, database, name, False)
        return _json(_pkranges_body(), 200, rid)
    raise cosmos("BadRequest", "This path is not a Cosmos resource on this server.", 400)


def _pkranges_body() -> dict[str, Any]:
    """One partition key range covers the whole key space. The shape is not checked against the
    client source."""
    one = {
        "id": "0",
        "_rid": "",
        "_self": "",
        "_etag": "",
        "_ts": 0,
        "minInclusive": "",
        "maxExclusive": "FF",
        "throughputFraction": 1.0,
        "status": "online",
        "parents": [],
    }
    return {"_rid": "", "PartitionKeyRanges": [one], "_count": 1}


def _container_body(row: AzureContainer, database: str) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": row.id,
        "_rid": row.rid,
        "_self": f"dbs/{database}/colls/{row.id}/",
        "_etag": f'"{row.rid}"',
        "_ts": int(row.created_at.timestamp()) if row.created_at else 0,
        "_docs": "docs/",
        "_sprocs": "sprocs/",
        "_triggers": "triggers/",
        "_udfs": "udfs/",
        "_conflicts": "conflicts/",
        "partitionKey": {
            "paths": row.paths,
            "kind": MULTI_KIND if len(row.paths) > 1 else PARTITION_KIND,
            "version": 2,
        },
        "indexingPolicy": row.indexing or {},
    }
    if row.default_ttl is not None:
        body["defaultTtl"] = row.default_ttl
    if row.unique_keys:
        body["uniqueKeyPolicy"] = unique.body_of(row.unique_keys)
    return body


def _container_paths(body: dict[str, Any]) -> list[str]:
    partition = body.get("partitionKey")
    if not isinstance(partition, dict):
        raise cosmos("BadRequest", "A container needs a partitionKey.", 400)
    paths = partition.get("paths")
    kind = partition.get("kind", PARTITION_KIND)
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        raise cosmos("BadRequest", "A partition key has a list of paths.", 400)
    if kind == MULTI_KIND:
        if partition.get("version", 2) != 2:
            raise cosmos("BadRequest", "Hierarchical partition keys are version 2 only.", 400)
        if not 2 <= len(paths) <= MAX_LEVELS:
            raise cosmos("BadRequest", "A hierarchical partition key has two or three paths.", 400)
    elif kind != PARTITION_KIND or len(paths) != 1:
        raise cosmos(
            "BadRequest", "A Hash partition key is one path; hierarchical keys use MultiHash.", 400
        )
    for path in paths:
        if not path.startswith("/") or path.endswith("/*") or path == "/":
            raise cosmos(
                "BadRequest", "A partition key path starts with / and names one field.", 400
            )
    if len(set(paths)) != len(paths):
        raise cosmos("BadRequest", "Each partition key path is named once.", 400)
    return list(paths)


async def _create_container(call: Call, caller: auth.CosmosCaller, database: str) -> Response:
    body = _body(call)
    if not isinstance(body, dict):
        raise cosmos("BadRequest", "A container is a JSON object.", 400)
    name = _name(body.get("id"))
    if name.startswith("_"):
        raise cosmos("BadRequest", "A container name cannot start with an underscore.", 400)
    paths = _container_paths(body)
    constraints = unique.parse_policy(body)
    offer = offer_header(call.request.headers.get("x-ms-offer-throughput"))
    row = AzureContainer(
        account=caller.account,
        database=database,
        id=name,
        rid=_new_rid(),
        paths=paths,
        indexing=body.get("indexingPolicy") or {},
        default_ttl=body.get("defaultTtl"),
        unique_keys=constraints,
        offer=offer,
        offer_rid=_new_rid(),
        lsn=0,
        created_at=call.now,
    )
    try:
        async with call.session.begin_nested():
            call.session.add(row)
            await call.session.flush()
    except IntegrityError:
        raise cosmos(
            "Conflict", "Resource with specified id or name already exists.", 409
        ) from None
    return _json(_container_body(row, database), 201, call.request.request_id)


async def _replace_container(
    call: Call, caller: auth.CosmosCaller, database: str, name: str
) -> Response:
    row = await _container(call, caller, database, name, True)
    body = _body(call)
    if not isinstance(body, dict) or body.get("id") != name:
        raise cosmos("BadRequest", "The id in the body does not match the container.", 400)
    if _container_paths(body) != row.paths:
        raise cosmos("BadRequest", "The partition key of a container cannot change.", 400)
    # A container's unique keys are fixed at creation, as Cosmos fixes them.
    if unique.parse_policy(body) != row.unique_keys:
        raise cosmos("BadRequest", "The unique keys of a container cannot change.", 400)
    row.indexing = body.get("indexingPolicy") or {}
    row.default_ttl = body.get("defaultTtl")
    await call.session.flush()
    return _json(_container_body(row, database), 200, call.request.request_id)


async def _drop_container(
    call: Call, caller: auth.CosmosCaller, database: str, row: AzureContainer
) -> None:
    await unique.drop(call.session, row)
    await call.session.execute(
        delete(AzureItem).where(
            AzureItem.account == caller.account,
            AzureItem.database == database,
            AzureItem.container == row.id,
        )
    )
    await call.session.delete(row)
    await call.session.flush()


async def _docs(
    call: Call, caller: auth.CosmosCaller, database: str, name: str, rest: list[str]
) -> Response:
    request = call.request
    rid = request.request_id
    method = request.method
    headers = request.headers
    writing = method in ("POST", "PUT", "PATCH", "DELETE") and not _is_query(call)
    container = await _container(call, caller, database, name, writing)
    scope = _scope(call, caller, database, container)
    partition_text = headers.get("x-ms-documentdb-partitionkey")
    key = items.header_key(partition_text, len(container.paths)) if partition_text else None
    if not rest:
        if method == "GET" and headers.get("a-im", "").lower() == "incremental feed":
            result = await items.change_feed(
                scope,
                headers.get("x-ms-max-item-count"),
                headers.get("x-ms-continuation"),
                headers.get("if-none-match"),
            )
            return _result_response(call, result)
        if method == "GET":
            return _result_response(
                call,
                await items.read_feed(
                    scope, headers.get("x-ms-max-item-count"), headers.get("x-ms-continuation")
                ),
            )
        if method == "POST" and _is_query(call):
            return await _query_docs(call, scope)
        if method == "POST" and headers.get("x-ms-cosmos-is-batch-request", "").lower() == "true":
            operations = _body(call)
            atomic = headers.get("x-ms-cosmos-batch-atomic", "true").lower() != "false"
            return _json(await items.batch(scope, operations, atomic), 200, rid)
        if (
            method == "POST"
            and headers.get("x-ms-cosmos-is-query-plan-request", "").lower() == "true"
        ):
            return _json(_plan(), 200, rid)
        if method == "POST":
            doc = _body(call)
            upsert = headers.get("x-ms-documentdb-is-upsert", "").lower() == "true"
            partition = key or items.key_of(doc if isinstance(doc, dict) else {}, container.paths)
            return _result_response(call, await items.create(scope, doc, partition, upsert))
        raise cosmos("MethodNotAllowed", "Documents take GET, POST or a query here.", 405)
    item_id = rest[0]
    if len(rest) != 1:
        raise cosmos("BadRequest", "This path is not a Cosmos resource on this server.", 400)
    partition = key if key is not None else items.key_of({}, container.paths)
    if method == "GET":
        return _result_response(
            call, await items.read(scope, item_id, partition, headers.get("if-none-match"))
        )
    if method == "PUT":
        return _result_response(
            call,
            await items.replace(scope, item_id, _body(call), partition, headers.get("if-match")),
        )
    if method == "PATCH":
        return _result_response(
            call, await items.patch(scope, item_id, partition, _body(call), headers.get("if-match"))
        )
    if method == "DELETE":
        return _result_response(
            call, await items.delete(scope, item_id, partition, headers.get("if-match"))
        )
    raise cosmos("MethodNotAllowed", "A document takes GET, PUT, PATCH or DELETE.", 405)


async def _query_docs(call: Call, scope: items.Scope) -> Response:
    text, params = _query_text(call)
    headers = call.request.headers
    result = await items.query(
        scope,
        text,
        [{"name": k, "value": v} for k, v in params.items()],
        headers.get("x-ms-max-item-count"),
        headers.get("x-ms-continuation"),
    )
    return _result_response(call, result)


def _result_response(call: Call, result: items.Result) -> Response:
    rid = call.request.request_id
    headers = _result_headers(call, result.lsn, result.etag)
    if result.token is not None:
        headers["x-ms-continuation"] = result.token
    if result.status == 304:
        return Response(status_code=304, headers=headers | {"x-ms-activity-id": rid})
    if result.status == 204:
        return _json(None, 204, rid, headers)
    return _json(result.body, result.status, rid, headers)


def _plan() -> dict[str, Any]:
    """A query plan with one partition range: the whole key space is read in one call."""
    return {
        "partitionedQueryExecutionInfoVersion": 2,
        "queryInfo": {
            "distinctType": "None",
            "top": None,
            "offset": None,
            "limit": None,
            "orderBy": [],
            "orderByExpressions": [],
            "groupByExpressions": [],
            "aggregates": [],
            "groupByAliasToAggregateType": {},
            "rewrittenQuery": "",
            "hasSelectValue": False,
        },
        "queryRanges": [{"min": "", "max": "FF", "isMinInclusive": True, "isMaxInclusive": False}],
    }
