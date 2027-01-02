"""What the Azure monitor modules share: the error names and statuses, the refusal a base problem
becomes, and the reading of a JSON body and of query values."""

import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request
from app.cloud.monitor.common import KINDS, Problem
from app.models import CloudMonitorItem

NAME = "azure"
# A list of ARM items is cut at this many (the service pages; the paging is not built here).
MAX_LIST = 1000

# Azure's error names. A kind the part does not name here is sent as an invalid request.
NAMES: dict[str, tuple[str, int]] = {kind: ("InvalidRequestContent", 400) for kind in KINDS}
NAMES["missing"] = ("ResourceNotFound", 404)
NAMES["exists"] = ("Conflict", 409)
NAMES["denied"] = ("AuthorizationFailed", 403)
NAMES["too_large"] = ("RequestEntityTooLarge", 413)
NAMES["too_much"] = ("TooManyRequests", 429)
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidRequestContent", "A value has a character that cannot be stored.", 400)
# A query's own refusals are named as the log query API names them.
QUERY_ERROR = "BadArgumentError"
# A batch of calls, and a list of resources in one metrics call.
MAX_BATCH = 100
MAX_RESOURCES = 50


def refusal(problem: Problem) -> Refused:
    """The Azure error for a base problem."""
    code, status = NAMES[problem.kind]
    return Refused(code, problem.message, status)


def json_body(request: Request) -> Any:
    """The JSON value of a body. An empty body is None. A body that is not JSON is refused."""
    if not request.body:
        return None
    try:
        return json.loads(request.body)
    except ValueError:
        raise Problem("invalid", "The body is not valid JSON.") from None


def object_body(request: Request) -> dict[str, Any]:
    """The body as a JSON object. Refused when it is missing or is another JSON value."""
    value = json_body(request)
    if not isinstance(value, dict):
        raise Problem("invalid", "The body must be a JSON object.")
    return value


def first(query: Mapping[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    return values[0] if values else None


def text_of(value: Any, what: str) -> str:
    """A non-empty text value. Refused when it is missing, empty or not text."""
    if not isinstance(value, str) or not value:
        raise Problem("invalid", f"The {what} must be text.")
    return value


def list_of(value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise Problem("invalid", f"The {what} must be a list.")
    return value


def error_body(code: str, message: str) -> dict[str, Any]:
    """The error object every Azure call sends in a batch item or an ARM answer."""
    return {"error": {"code": code, "message": message}}


def arm_key(arm_id: str, kind: str) -> tuple[str, str]:
    """The scope and the name of an ARM item of `kind` (such as `metricalerts`), from its ID. The
    scope is the resource group's ID; both are in lower case, because ARM names do not match
    case."""
    parts = arm_id.strip("/").lower().split("/")
    shaped = (
        len(parts) == 8
        and parts[0] == "subscriptions"
        and parts[2] == "resourcegroups"
        and parts[4] == "providers"
        and parts[5] == "microsoft.insights"
        and parts[6] == kind
        and bool(parts[7])
    )
    if not shaped:
        raise Problem("invalid", "The ID is not an ID of this kind of item.")
    return "/" + "/".join(parts[:4]), parts[7]


def arm_id(subscription: str, group: str, kind: str, name: str) -> str:
    """The ARM ID of an item, as the service writes it."""
    insights = "providers/Microsoft.Insights"
    return f"/subscriptions/{subscription}/resourceGroups/{group}/{insights}/{kind}/{name}"


async def find_item(
    session: AsyncSession, kind: str, scope: str, name: str
) -> CloudMonitorItem | None:
    """A stored ARM item of this cloud, by kind, scope and name."""
    statement = select(CloudMonitorItem).where(
        CloudMonitorItem.cloud == NAME,
        CloudMonitorItem.kind == kind,
        CloudMonitorItem.scope == scope,
        CloudMonitorItem.name == name,
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def list_items(
    call: Call, caller: Caller, kind: str, scope: str, *, exact: bool
) -> dict[str, Any]:
    """The items of a kind under a scope: exactly that scope (a resource group), or every scope
    under
    it (a subscription). An item the key's monitor prefix does not cover is left out."""
    statement = select(CloudMonitorItem).where(
        CloudMonitorItem.cloud == NAME, CloudMonitorItem.kind == kind
    )
    if exact:
        statement = statement.where(CloudMonitorItem.scope == scope)
    else:
        # autoescape: a _ or % in a resource group's name is a letter, not a wildcard.
        statement = statement.where(CloudMonitorItem.scope.startswith(scope + "/", autoescape=True))
    rows = (
        (
            await call.session.execute(
                statement.order_by(CloudMonitorItem.scope, CloudMonitorItem.name).limit(MAX_LIST)
            )
        )
        .scalars()
        .all()
    )
    visible = [
        row.settings["resource"]
        for row in rows
        if caller.may_use_monitor(str(row.settings["id"]).lower())
    ]
    return {"value": visible}
