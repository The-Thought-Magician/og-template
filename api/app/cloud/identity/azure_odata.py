"""The shared pieces of the Microsoft Graph calls: JSON answers, and the OData query options.

The options are read into plain values and never copied into text that runs. `$filter` is a short
list of `field eq value` and `startswith(field, value)` joined by `and`, so it is parsed, not run.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode

from starlette.responses import Response

from app.cloud.call import Call, Refused

MAX_TOP = 999  # the largest page a list call gives; Graph's own limit for most lists
MAX_CLAUSES = 10
MAX_LITERAL = 256
BAD_QUERY = "Request_BadRequest"


@dataclass(frozen=True)
class Clause:
    field: str
    op: str  # "eq" or "startswith"
    value: str


@dataclass(frozen=True)
class Page:
    top: int
    skip: int
    count: bool
    select: tuple[str, ...] | None
    clauses: tuple[Clause, ...]
    orderby: tuple[str, bool] | None  # field and whether it is descending


def json_response(status: int, data: dict[str, Any], request_id: str) -> Response:
    headers = {"request-id": request_id, "client-request-id": request_id}
    return Response(json.dumps(data), status, headers=headers, media_type="application/json")


def no_content(request_id: str) -> Response:
    return Response(status_code=204, headers={"request-id": request_id})


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _refuse(message: str) -> Refused:
    return Refused(BAD_QUERY, message, 400)


def _literal(raw: str) -> str:
    if len(raw) < 2 or raw[0] != "'" or raw[-1] != "'":
        raise _refuse("A $filter value must be in single quotes.")
    value = raw[1:-1].replace("''", "'")
    if len(value) > MAX_LITERAL:
        raise _refuse("A $filter value is too long.")
    return value


def _clause(text: str, fields: frozenset[str]) -> Clause:
    text = text.strip()
    if text.startswith("startswith(") and text.endswith(")"):
        name, _, value = text[len("startswith(") : -1].partition(",")
        field, op = name.strip(), "startswith"
        literal = value.strip()
    else:
        parts = text.split(" ", 2)
        if len(parts) != 3 or parts[1] != "eq":
            raise _refuse("This server reads only 'eq' and 'startswith' in $filter.")
        field, op, literal = parts[0], "eq", parts[2].strip()
    if field not in fields:
        raise _refuse(f"This server cannot filter on {field}.")
    return Clause(field, op, _literal(literal))


def parse_filter(text: str, fields: frozenset[str]) -> tuple[Clause, ...]:
    """Splits on ' and '. A quoted value that holds ' and ' is cut in two, so its first part has
    no closing quote and is refused, instead of being read wrong."""
    if not text:
        return ()
    pieces = text.split(" and ")
    if len(pieces) > MAX_CLAUSES:
        raise _refuse("The $filter has too many parts.")
    return tuple(_clause(piece, fields) for piece in pieces)


NUMBER = re.compile(
    r"[0-9]{1,18}"
)  # ASCII digits only: str.isdigit() also takes "²", which int() refuses


def is_number(raw: str) -> bool:
    return NUMBER.fullmatch(raw) is not None


def _top(raw: str | None) -> int:
    if raw is None:
        return MAX_TOP
    if not is_number(raw) or not 1 <= int(raw) <= MAX_TOP:
        raise _refuse(f"$top must be a number from 1 to {MAX_TOP}.")
    return int(raw)


def _skip(raw: str | None) -> int:
    if raw is None:
        return 0
    if not is_number(raw) or int(raw) > 10_000_000:
        raise _refuse("$skip must be a number that is not too large.")
    return int(raw)


def _select(raw: str | None, fields: frozenset[str]) -> tuple[str, ...] | None:
    if raw is None:
        return None
    names = tuple(name.strip() for name in raw.split(",") if name.strip())
    unknown = [name for name in names if name not in fields]
    if unknown:
        raise _refuse(f"This server cannot select {unknown[0]}.")
    return names


def _orderby(raw: str | None, fields: frozenset[str]) -> tuple[str, bool] | None:
    if raw is None:
        return None
    parts = raw.split()
    if len(parts) not in (1, 2) or parts[0] not in fields:
        raise _refuse("This server cannot order by that field.")
    descending = len(parts) == 2 and parts[1] == "desc"
    if len(parts) == 2 and parts[1] not in ("asc", "desc"):
        raise _refuse("$orderby takes asc or desc.")
    return parts[0], descending


def read_page(
    call: Call,
    filter_fields: frozenset[str],
    select_fields: frozenset[str],
    order_fields: frozenset[str],
) -> Page:
    query = dict(parse_qsl(call.request.query, keep_blank_values=True))
    if "$search" in query or "$skiptoken" in query:
        raise _refuse("This server does not read $search or $skiptoken.")
    return Page(
        top=_top(query.get("$top")),
        skip=_skip(query.get("$skip")),
        count=query.get("$count", "false").lower() == "true",
        select=_select(query.get("$select"), select_fields),
        clauses=parse_filter(query.get("$filter", ""), filter_fields),
        orderby=_orderby(query.get("$orderby"), order_fields),
    )


def next_link(call: Call, base: str, page: Page, total: int) -> dict[str, Any]:
    """The nextLink of a list answer, with the same query and the next $skip. Empty at the end."""
    if page.skip + page.top >= total:
        return {}
    query = dict(parse_qsl(call.request.query, keep_blank_values=True))
    query["$skip"] = str(page.skip + page.top)
    query["$top"] = str(page.top)
    return {"@odata.nextLink": f"{base}?{urlencode(query)}"}
