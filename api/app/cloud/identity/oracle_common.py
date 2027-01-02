"""Shared helpers of the Oracle IAM calls: the answers, the OCIDs, the body, the scope of a key
and the pages of a list.

A row that does not exist and a row the key may not see give the same answer, `HIDDEN`, so a call
cannot tell them apart. That is how the cloud does it for the resources it hides.
"""

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl

from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth, secret_store
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.identity import oracle_shape as shape

INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.")
HIDDEN = Refused(
    "NotAuthorizedOrNotFound",
    "The resource does not exist or you are not authorized to see it.",
    404,
)
OFF = Refused("NotFound", "The identity service is not switched on for this server.", 404)
BODY_MAX = 64 * 1024
ID_DIGITS_MAX = 18  # a BigInteger row number has at most 18 decimal digits here


class Kept(Refused):
    """A refusal whose changes are kept. The transaction is committed, not undone, so that a wrong
    code counted against a device still counts after the refusal."""


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )


def reply(call: Call, body: object, status: int = 200, next_page: str | None = None) -> Response:
    headers = {"opc-request-id": call.request.request_id}
    if next_page is not None:
        headers["opc-next-page"] = next_page
    return Response(json.dumps(body), status, headers=headers, media_type="application/json")


def done(call: Call, status: int = 204) -> Response:
    return Response(status_code=status, headers={"opc-request-id": call.request.request_id})


def tenancy_of(caller: Caller) -> str:
    """The key id is `tenancy/user/fingerprint`, and OCIDs have no slash, so the first part is the
    tenancy."""
    return caller.key_id.split("/", 1)[0]


def ocid(kind: str, row: int) -> str:
    return f"ocid1.{kind}.oc1..{row}"


def row_of(kind: str, text: str) -> int:
    """The row number in an OCID of `kind`. Anything else is a row that is not there."""
    prefix = f"ocid1.{kind}.oc1.."
    digits = text[len(prefix) :] if text.startswith(prefix) else ""
    if not digits.isdecimal() or len(digits) > ID_DIGITS_MAX:
        raise HIDDEN
    return int(digits)


async def saved[T](session: AsyncSession, row: T) -> T:
    """Writes a new row and loads its server defaults, which the answer reads. Without the load, an
    async session would fail on the first attribute that a default set."""
    await session.flush()
    await session.refresh(row)  # type: ignore[arg-type]
    return row


def query_of(call: Call) -> dict[str, str]:
    """The query of the request as a dict. A repeated key keeps its last value."""
    return dict(parse_qsl(call.request.query, keep_blank_values=True))


def scoped(caller: Caller, name: str) -> bool:
    """A key may use only the names that start with its identity prefix. No prefix, no names."""
    prefix = caller.identity_prefix
    return prefix is not None and name.startswith(prefix)


async def body_json(call: Call) -> dict[str, Any]:
    body = call.request.body
    if len(body) > BODY_MAX:
        raise Refused("CannotParseRequest", "The request body is too large.", 400)
    try:
        value = json.loads(body or b"{}")
    except (ValueError, RecursionError):  # a deeply nested body is refused, not a server error
        raise Refused("CannotParseRequest", "The request body is not JSON.", 400) from None
    if not isinstance(value, dict):
        raise Refused("CannotParseRequest", "The request body must be a JSON object.", 400)
    return value


async def page_of[T](
    call: Call,
    query: Mapping[str, str],
    operation: str,
    statement: Select[T],
    order: Any,
) -> tuple[list[T], str | None]:
    """One page of rows, in order of `order`. The next token is sealed for this list and its
    filters only, and it holds the offset, so a token from another list is refused."""
    limit = shape.limit_of(query)
    filters = sorted((key, value) for key, value in query.items() if key not in ("page", "limit"))
    digest = secret_store.digest(operation, filters)
    start = _start(call, query, digest)
    rows = list(
        (await call.session.scalars(statement.order_by(order).offset(start).limit(limit + 1))).all()
    )
    next_token = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_token = secret_store.seal_page(
            auth.server_secret(call.settings), "oracle", digest, {"o": start + limit}
        )
    return rows, next_token


def _start(call: Call, query: Mapping[str, str], digest: str) -> int:
    token = query.get("page")
    if token is None:
        return 0
    try:
        position = secret_store.open_page(
            auth.server_secret(call.settings), token, "oracle", digest
        )
    except secret_store.PageError:
        raise Refused("InvalidParameter", "The page is not valid for this list.", 400) from None
    offset = position.get("o")
    if not isinstance(offset, int) or offset < 0:
        raise Refused("InvalidParameter", "The page is not valid for this list.", 400)
    return offset
