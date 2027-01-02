"""Microsoft Graph service principals (`/v1.0/servicePrincipals`): the tenant's copy of an
application.

A service principal is made for an application of this tenant (its `appId`), once. Its name and its
sign-in audience come from the application. Deleting the application removes its service principal
(azure_apps.delete_app calls `remove_for_app`).
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.identity import azure_checks, azure_deleted, azure_delta, azure_members
from app.cloud.identity import azure_odata as odata
from app.cloud.identity.azure_lists import (
    BAD,
    body,
    count_rows,
    fetch,
    flag,
    list_rows,
    no_content,
    one,
    only,
    request_id,
    text,
)
from app.cloud.identity.azure_objects import SERVICE_PRINCIPALS, sp_json
from app.cloud.identity.tables_azure import EntraApp, EntraServicePrincipal, new_id

CREATE = frozenset({"appId", "accountEnabled"})
UPDATE = frozenset({"accountEnabled"})
TAKEN = "A service principal for this application already exists."
NOT_BUILT = "NotImplemented"


def _enabled(data: dict[str, Any]) -> bool:
    value = flag(data, "accountEnabled")
    return True if value is None else value


async def create(call: Call) -> Response:
    data = body(call)
    only(data, CREATE)
    app_id = text(data, "appId", 64, required=True) or ""
    app = (
        await call.session.execute(select(EntraApp).where(EntraApp.app_id == app_id))
    ).scalar_one_or_none()
    if app is None:
        raise Refused(BAD, "No application of this tenant has that appId.", 400)
    taken = (
        await call.session.execute(
            select(EntraServicePrincipal.id).where(EntraServicePrincipal.app_id == app_id)
        )
    ).scalar_one_or_none()
    if taken is not None:
        raise Refused(BAD, TAKEN, 400)
    row = EntraServicePrincipal(
        id=new_id(),
        app_id=app.app_id,
        display_name=app.display_name,
        account_enabled=_enabled(data),
        sign_in_audience=app.sign_in_audience,
        created_at=call.now,
    )
    call.session.add(row)
    try:
        await call.session.flush()
    except IntegrityError:
        raise Refused(BAD, TAKEN, 400) from None
    await azure_delta.log_change(call, "servicePrincipals", row.id)
    return odata.json_response(201, sp_json(row), request_id(call))


async def update(call: Call, sp_id: str) -> Response:
    data = body(call)
    only(data, UPDATE)
    row = await fetch(call, EntraServicePrincipal, sp_id, "service principal")
    if (enabled := flag(data, "accountEnabled")) is not None:
        row.account_enabled = enabled
    await azure_delta.log_change(call, "servicePrincipals", row.id)
    return no_content(call)


async def delete(call: Call, sp_id: str) -> Response:
    row = await fetch(call, EntraServicePrincipal, sp_id, "service principal")
    await _remove(call, row)
    return no_content(call)


async def _remove(call: Call, row: EntraServicePrincipal) -> None:
    """Keeps the row as a deleted item, then deletes it and forgets its memberships."""
    await azure_deleted.keep(call, "servicePrincipals", row)
    await call.session.delete(row)
    await call.session.flush()
    await azure_members.forget(call, row.id)
    await azure_delta.log_change(call, "servicePrincipals", row.id, removed=True)


async def remove_for_app(call: Call, app_id: str) -> None:
    """Removes the service principal of an application that is being deleted, if it has one."""
    row = (
        await call.session.execute(
            select(EntraServicePrincipal).where(EntraServicePrincipal.app_id == app_id)
        )
    ).scalar_one_or_none()
    if row is None:
        return
    await _remove(call, row)


async def run(call: Call, parts: list[str]) -> Response:
    """Answers the calls under /servicePrincipals. `parts` is the path after it, already
    unquoted."""
    match (call.request.method, parts):
        case ("GET", []):
            return await list_rows(call, SERVICE_PRINCIPALS)
        case ("GET", ["$count"]):
            return await count_rows(call, SERVICE_PRINCIPALS)
        case ("GET", ["delta"] | ["delta()"]):
            return await azure_delta.delta(call, SERVICE_PRINCIPALS)
        case ("POST", []):
            return await create(call)
        case ("GET", [sp_id]):
            return await one(
                call,
                SERVICE_PRINCIPALS,
                await fetch(call, EntraServicePrincipal, sp_id, "service principal"),
            )
        case ("PATCH", [sp_id]):
            return await update(call, sp_id)
        case ("DELETE", [sp_id]):
            return await delete(call, sp_id)
        case ("GET", [sp_id, "memberOf"]):
            return await azure_members.member_of(call, sp_id, "servicePrincipal", transitive=False)
        case ("GET", [sp_id, "transitiveMemberOf"]):
            return await azure_members.member_of(call, sp_id, "servicePrincipal", transitive=True)
        case ("POST", [sp_id, action]) if action in azure_checks.ACTIONS:
            return await azure_checks.answer(call, sp_id, "servicePrincipal", action)
    raise Refused(NOT_BUILT, "This servicePrincipals call is not built on this server.", 501)
