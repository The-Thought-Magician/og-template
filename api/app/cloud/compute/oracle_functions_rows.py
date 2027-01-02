"""Reads and writes of Oracle Functions rows, the replies, and the page tokens of the lists.

Each call is one transaction in `call.session`. A row a key may not use is reported as missing,
so a name outside the key's prefix is never confirmed to exist.
"""

import json
from collections.abc import Callable
from functools import lru_cache
from typing import Any, TypeVar
from urllib.parse import parse_qsl

from sqlalchemy import select
from starlette.responses import Response

from app.cloud import auth, secret_store
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_functions_shape as shape
from app.cloud.compute.access import may_use
from app.cloud.compute.settings_oracle_functions import FunctionsSettings
from app.cloud.compute.tables_oracle_functions import (
    OracleFunction,
    OracleFunctionApp,
    OracleFunctionWork,
)

T = TypeVar("T")
MISSING = Refused(
    "NotAuthorizedOrNotFound", "The resource does not exist, or this key may not use it.", 404
)
NOT_ALLOWED = Refused("NotAuthorized", "This key may not use that name.", 403)
DELETED = "DELETED"
DEFAULT_LIMIT = 20
MAX_LIMIT = 50
SORTS: dict[str, Callable[[Any], Any]] = {
    "timeCreated": lambda row: (row.time_created, row.id),
    "id": lambda row: row.id,
    "displayName": lambda row: (row.display_name, row.id),
}


@lru_cache(maxsize=1)
def settings() -> FunctionsSettings:
    """Read once from the environment. Tests clear it when they change a value."""
    return FunctionsSettings()


def reply(
    call: Call, body: object, *, status: int = 200, headers: dict[str, str] | None = None
) -> Response:
    """A JSON answer with the request id, and any extra headers such as a next page."""
    head = {"opc-request-id": call.request.request_id} | (headers or {})
    return Response(json.dumps(body), status, headers=head, media_type="application/json")


def empty(call: Call, status: int = 200, headers: dict[str, str] | None = None) -> Response:
    return Response(
        status_code=status, headers={"opc-request-id": call.request.request_id} | (headers or {})
    )


def query_of(call: Call) -> dict[str, str]:
    return dict(parse_qsl(call.request.query, keep_blank_values=True))


def limit_of(query: dict[str, str]) -> int:
    raw = query.get("limit", str(DEFAULT_LIMIT))
    try:
        value = int(raw)
    except ValueError:
        raise shape.invalid("limit must be a whole number.") from None
    return shape.whole(value, 1, MAX_LIMIT, "limit")


def sorted_rows[T](rows: list[T], query: dict[str, str]) -> list[T]:
    """Ordered by the cloud's sortBy and sortOrder. Only the three sort names it lists are
    accepted."""
    by = query.get("sortBy", "timeCreated")
    if by not in SORTS:
        raise shape.invalid("sortBy must be timeCreated, id or displayName.")
    order = query.get("sortOrder", "ASC")
    if order not in ("ASC", "DESC"):
        raise shape.invalid("sortOrder must be ASC or DESC.")
    return sorted(rows, key=SORTS[by], reverse=order == "DESC")


def paged[T](
    call: Call, query: dict[str, str], operation: str, items: list[T]
) -> tuple[list[T], str | None]:
    """One page of a list. The next token is sealed for this list and its filters only."""
    limit = limit_of(query)
    filters = sorted((key, value) for key, value in query.items() if key not in ("page", "limit"))
    filter_digest = secret_store.digest(operation, filters)
    start = _start(call, query, filter_digest)
    end = start + limit
    token = None
    if end < len(items):
        server = auth.server_secret(call.settings)
        token = secret_store.seal_page(server, "oracle", filter_digest, {"o": end})
    return items[start:end], token


def _start(call: Call, query: dict[str, str], filter_digest: str) -> int:
    token = query.get("page")
    if token is None:
        return 0
    try:
        position = secret_store.open_page(
            auth.server_secret(call.settings), token, "oracle", filter_digest
        )
    except secret_store.PageError:
        raise shape.invalid("The page token is not valid.") from None
    start = position.get("o")
    if not isinstance(start, int) or start < 0:
        raise shape.invalid("The page token is not valid.")
    return start


def next_headers(token: str | None) -> dict[str, str]:
    return {"opc-next-page": token} if token is not None else {}


async def load_app(
    call: Call, caller: Caller, app_id: str, *, lock: bool = False
) -> OracleFunctionApp:
    """The application an OCID names, if it is there, not deleted, and the key may use it."""
    stmt = select(OracleFunctionApp).where(OracleFunctionApp.id == app_id)
    if lock:
        # A function is made or deleted under the application's lock, so the two cannot race.
        stmt = stmt.with_for_update()
    row = await call.session.scalar(stmt)
    if (
        row is None
        or row.lifecycle_state == DELETED
        or not may_use(caller.function_prefix, row.display_name)
    ):
        raise MISSING
    return row


async def load_function(
    call: Call, caller: Caller, function_id: str, *, lock: bool = False
) -> OracleFunction:
    stmt = select(OracleFunction).where(OracleFunction.id == function_id)
    if lock:
        stmt = stmt.with_for_update()
    row = await call.session.scalar(stmt)
    if (
        row is None
        or row.lifecycle_state == DELETED
        or not may_use(caller.function_prefix, row.display_name)
    ):
        raise MISSING
    return row


def record_work(call: Call, operation: str, compartment_id: str, resource_id: str) -> str:
    """A finished work request for a change this call made. The change has already happened."""
    work = OracleFunctionWork(
        id=shape.new_id(shape.WORK_OCID),
        compartment_id=compartment_id,
        operation=operation,
        resource_id=resource_id,
        status="SUCCEEDED",
        time_accepted=call.now,
        time_finished=call.now,
    )
    call.session.add(work)
    return work.id
