"""The parts that the Graph users, groups and service principals share: lists, counts and the body
checks.

A list reads `$filter` (eq and startswith, through azure_odata), `$select`, `$orderby`, `$top` and
`$skip`. Graph asks for the `ConsistencyLevel: eventual` header and `$count=true` when `$filter` is
sorted with `$orderby`; this server asks for the same, so a client that sends less is told so.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.identity import azure_odata as odata

BAD = odata.BAD_QUERY
NOT_FOUND = "Request_ResourceNotFound"
EVENTUAL = "eventual"


@dataclass(frozen=True)
class Collection:
    name: str  # the path part, such as "users"
    model: Any  # the SQLAlchemy table class
    columns: dict[str, Any]  # the fields a $filter may name, with their columns
    select_fields: frozenset[str]
    order_columns: dict[str, Any]  # the fields a $orderby may name, with their columns
    to_json: Callable[[Any], dict[str, Any]]  # one row as Graph writes it, without $select


def root(call: Call) -> str:
    return f"{auth.public_url(call.settings)}/v1.0"


def request_id(call: Call) -> str:
    return call.request.request_id


def headers_lower(call: Call) -> dict[str, str]:
    return {name.lower(): value for name, value in call.request.headers.items()}


def consistency_eventual(call: Call) -> bool:
    return headers_lower(call).get("consistencylevel", "").lower() == EVENTUAL


def body(call: Call) -> dict[str, Any]:
    try:
        data = json.loads(call.request.body or b"{}")
    except ValueError:
        raise Refused(BAD, "The body is not valid JSON.", 400) from None
    if not isinstance(data, dict):
        raise Refused(BAD, "The body must be a JSON object.", 400)
    # Graph clients send the object's type as an annotation; Graph accepts it, so it is not a field.
    data.pop("@odata.type", None)
    return data


def only(data: dict[str, Any], allowed: frozenset[str]) -> None:
    for name in data:
        if name not in allowed:
            raise Refused(BAD, f"This server does not set {name}.", 400)


def text(data: dict[str, Any], name: str, limit: int, required: bool = False) -> str | None:
    value = data.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise Refused(BAD, f"{name} must be text of up to {limit} characters.", 400)
    return value


def flag(data: dict[str, Any], name: str) -> bool | None:
    value = data.get(name)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise Refused(BAD, f"{name} must be true or false.", 400)
    return value


def picked(item: dict[str, Any], select_names: tuple[str, ...] | None) -> dict[str, Any]:
    if select_names is None:
        return item
    return {name: item[name] for name in ("id", *select_names) if name in item}


def check_query_rules(call: Call, page: odata.Page) -> None:
    """A sorted filter needs ConsistencyLevel eventual and $count=true, as Graph asks."""
    if (
        page.clauses
        and page.orderby is not None
        and not (consistency_eventual(call) and page.count)
    ):
        raise Refused(
            BAD, "A $filter with $orderby needs ConsistencyLevel: eventual and $count=true.", 400
        )


def conditions(coll: Collection, clauses: tuple[odata.Clause, ...]) -> list[Any]:
    out = []
    for clause in clauses:
        column = coll.columns[clause.field]
        if clause.op == "eq":
            out.append(column == clause.value)
        else:
            out.append(column.startswith(clause.value, autoescape=True))
    return out


def ordering(coll: Collection, page: odata.Page) -> list[Any]:
    if page.orderby is None:
        return [coll.model.created_at.asc(), coll.model.id.asc()]
    name, descending = page.orderby
    column = coll.order_columns[name]
    return [column.desc() if descending else column.asc(), coll.model.id.asc()]


def _page(call: Call, coll: Collection) -> odata.Page:
    page = odata.read_page(
        call, frozenset(coll.columns), coll.select_fields, frozenset(coll.order_columns)
    )
    check_query_rules(call, page)
    return page


async def list_rows(call: Call, coll: Collection) -> Response:
    page = _page(call, coll)
    where = conditions(coll, page.clauses)
    total = (
        await call.session.execute(select(func.count()).select_from(coll.model).where(*where))
    ).scalar_one()
    rows = await call.session.execute(
        select(coll.model)
        .where(*where)
        .order_by(*ordering(coll, page))
        .offset(page.skip)
        .limit(page.top)
    )
    items = [picked(coll.to_json(row), page.select) for row in rows.scalars()]
    data: dict[str, Any] = {"@odata.context": f"{root(call)}/$metadata#{coll.name}", "value": items}
    if page.count:
        data["@odata.count"] = total
    data |= odata.next_link(call, f"{root(call)}/{coll.name}", page, total)
    return odata.json_response(200, data, request_id(call))


async def count_rows(call: Call, coll: Collection) -> Response:
    """GET .../$count: the number as plain text. It needs ConsistencyLevel: eventual, as Graph
    does."""
    if not consistency_eventual(call):
        raise Refused(BAD, "The $count path needs the header ConsistencyLevel: eventual.", 400)
    page = odata.read_page(call, frozenset(coll.columns), coll.select_fields, frozenset())
    total = (
        await call.session.execute(
            select(func.count()).select_from(coll.model).where(*conditions(coll, page.clauses))
        )
    ).scalar_one()
    return Response(
        str(total), 200, headers={"request-id": request_id(call)}, media_type="text/plain"
    )


async def fetch(call: Call, model: Any, object_id: str, label: str, share: bool = False) -> Any:
    """One row, or a 404. `share` takes a shared row lock until the call ends, so that a delete of
    the
    row waits for a membership that is being added to it, and cannot leave that membership
    behind."""
    row = await call.session.get(
        model, object_id, with_for_update={"read": True} if share else None
    )
    if row is None:
        raise Refused(NOT_FOUND, f"The {label} does not exist.", 404)
    return row


def no_content(call: Call) -> Response:
    return odata.no_content(request_id(call))


async def one(call: Call, coll: Collection, row: Any) -> Response:
    """One object, with the $select of the call."""
    page = odata.read_page(call, frozenset(coll.columns), coll.select_fields, frozenset())
    return odata.json_response(200, picked(coll.to_json(row), page.select), request_id(call))
