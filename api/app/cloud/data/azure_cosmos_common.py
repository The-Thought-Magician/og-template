"""Helpers shared by the Cosmos calls: the bodies, the paths, the scopes and the query answers."""

import base64
import json
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.call import Call
from app.cloud.data import azure_cosmos_auth as auth
from app.cloud.data import azure_cosmos_eval as evaluate
from app.cloud.data import azure_cosmos_items as items
from app.cloud.data import azure_cosmos_sql as sql
from app.cloud.data.azure_errors import cosmos
from app.cloud.data.settings_azure import load
from app.cloud.data.tables_azure import AzureContainer, AzureDatabase

NAME_LIMIT = 255
QUERY_TYPES = frozenset({"application/query+json", "application/sql"})


def _json(
    body: Any, status: int, request_id: str, headers: dict[str, str] | None = None
) -> Response:
    extra = {"x-ms-activity-id": request_id, "x-ms-request-charge": "1.0"} | (headers or {})
    if body is None:
        return Response(status_code=status, headers=extra)
    return Response(json.dumps(body), status, headers=extra, media_type="application/json")


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > NAME_LIMIT:
        raise cosmos("BadRequest", "An id is text of 1 to 255 characters.", 400)
    return value


def _body(call: Call) -> Any:
    try:
        return json.loads(call.request.body or b"null")
    except ValueError:
        raise cosmos("BadRequest", "The request body is not JSON.", 400) from None


def _segments(raw_path: str) -> list[str]:
    return [unquote(part) for part in raw_path.split("/") if part]


async def _database(call: Call, caller: auth.CosmosCaller, name: str) -> AzureDatabase:
    if not name.startswith(caller.prefix):
        raise cosmos("NotFound", "Resource Not Found.", 404)
    row = await call.session.get(AzureDatabase, (caller.account, name))
    if row is None:
        raise cosmos("NotFound", "Resource Not Found.", 404)
    return row


async def _container(
    call: Call, caller: auth.CosmosCaller, database: str, name: str, lock: bool
) -> AzureContainer:
    await _database(call, caller, database)
    row = await call.session.get(
        AzureContainer, (caller.account, database, name), with_for_update=lock
    )
    if row is None:
        raise cosmos("NotFound", "Resource Not Found.", 404)
    return row


def _scope(
    call: Call, caller: auth.CosmosCaller, database: str, container: AzureContainer
) -> items.Scope:
    settings = load()
    return items.Scope(
        session=call.session,
        account=caller.account,
        database=database,
        container=container,
        now=call.now,
        item_bytes=settings.azure_cosmos_item_bytes,
        scan_rows=settings.azure_data_scan_rows,
        seconds=settings.azure_data_query_seconds,
        sql_bytes=settings.azure_cosmos_sql_bytes,
    )


def _result_headers(call: Call, lsn: int | None, etag: str | None) -> dict[str, str]:
    headers: dict[str, str] = {}
    if etag is not None:
        headers["etag"] = etag
    if lsn is not None:
        headers["x-ms-session-token"] = f"0:{lsn}"
    return headers


def _is_query(call: Call) -> bool:
    return call.request.headers.get("content-type", "").split(";")[0].strip() in QUERY_TYPES or (
        call.request.headers.get("x-ms-documentdb-isquery", "").lower() == "true"
    )


async def _query_resources(
    call: Call, caller: auth.CosmosCaller, docs: list[dict[str, Any]]
) -> Response:
    settings = load()
    text, params = _query_text(call)
    parsed = sql.parse_query(text, settings.azure_cosmos_sql_bytes)
    results = evaluate.run(parsed, docs, params, settings.azure_data_query_seconds)
    return _json(
        {"_rid": caller.account, "Documents": results, "_count": len(results)},
        200,
        call.request.request_id,
    )


def _query_text(call: Call) -> tuple[str, dict[str, Any]]:
    if call.request.headers.get("content-type", "").startswith("application/sql"):
        return call.request.body.decode("utf-8", "replace"), {}
    body = _body(call)
    if not isinstance(body, dict) or not isinstance(body.get("query"), str):
        raise cosmos("BadRequest", "A query needs a query text.", 400)
    values = {
        str(item["name"]).lstrip("@"): item.get("value")
        for item in body.get("parameters") or []
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    return body["query"], values


def _new_rid() -> str:
    return base64.urlsafe_b64encode(uuid.uuid4().bytes[:12]).decode()


LIST_DEFAULT = 100
LIST_MAX = 1000
OFFER_MIN = 400
# The largest throughput a container may be given. The docs are not read here, so this is
# unconfirmed.
OFFER_MAX = 1_000_000


def offer_value(value: object) -> int:
    """A container's throughput, checked: a whole number from 400 to 1,000,000."""
    if isinstance(value, bool) or not isinstance(value, int) or not OFFER_MIN <= value <= OFFER_MAX:
        raise cosmos("BadRequest", "The throughput is a whole number from 400 to 1000000.", 400)
    return value


def offer_header(text: str | None) -> int:
    """The x-ms-offer-throughput header of a create. No header means the minimum."""
    if not text:
        return OFFER_MIN
    try:
        value = int(text)
    except ValueError:
        raise cosmos("BadRequest", "The throughput header is not a whole number.", 400) from None
    return offer_value(value)


def list_size(call: Call) -> int:
    """The page size a list asks for with x-ms-max-item-count, kept within LIST_MAX."""
    text = call.request.headers.get("x-ms-max-item-count", "")
    if not text:
        return LIST_DEFAULT
    try:
        value = int(text)
    except ValueError:
        raise cosmos("BadRequest", "x-ms-max-item-count is not a whole number.", 400) from None
    return min(value, LIST_MAX) if value > 0 else LIST_DEFAULT


def after_of(call: Call) -> str | None:
    """The last id of the previous page, read from x-ms-continuation. The client treats the token as
    opaque."""
    text = call.request.headers.get("x-ms-continuation", "")
    if not text:
        return None
    try:
        return base64.urlsafe_b64decode(text).decode()
    except (ValueError, UnicodeDecodeError):
        raise cosmos(
            "BadRequest", "The continuation token is not one the server gave out.", 400
        ) from None


async def page_rows(
    session: AsyncSession, stmt: Any, column: Any, key: Callable[[Any], str], call: Call
) -> tuple[list[Any], dict[str, str]]:
    """One page of a list, in `column` order, after the continuation. One more row is read, to
    know whether a next page exists, so a list never reads the whole table."""
    size = list_size(call)
    after = after_of(call)
    if after is not None:
        stmt = stmt.where(column > after)
    rows = list((await session.scalars(stmt.order_by(column).limit(size + 1))).all())
    page = rows[:size]
    if len(rows) > size and page:
        token = base64.urlsafe_b64encode(key(page[-1]).encode()).decode()
        return page, {"x-ms-continuation": token}
    return page, {}
