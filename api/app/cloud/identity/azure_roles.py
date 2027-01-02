"""Directory roles of Microsoft Graph: the built-in roles a tenant activates, their members, and the
list of
role templates they come from.

A role must be activated from its template (POST /directoryRoles) before it can hold members, as
Graph
asks. Only users and service principals may hold a role here: this server keeps no role-assignable
groups,
so a group is refused with a plain sentence. The list calls take no query options; a query is
refused.

A role is named by its object id, or by `roleTemplateId=<template id>` in the path, as Graph allows.
"""

import re
import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.identity import azure_checks
from app.cloud.identity import azure_odata as odata
from app.cloud.identity.azure_lists import BAD, NOT_FOUND, body, only, request_id
from app.cloud.identity.azure_objects import sp_json, user_json
from app.cloud.identity.tables_azure import (
    EntraDirectoryRole,
    EntraRoleMember,
    EntraServicePrincipal,
    EntraUser,
)

TEMPLATE_KEY = "roleTemplateId="
NOT_BUILT = "NotImplemented"
# The built-in templates this server knows. Only the User Administrator entry was read from the
# official
# page (see the docs, "Not confirmed"); the other ids are listed there as well.
TEMPLATES: dict[str, tuple[str, str]] = {
    "fe930be7-5e62-47db-91af-98c3a49a38b1": (
        "User Administrator",
        "Can manage all aspects of users and groups, including resetting passwords for limited "
        "admins.",
    ),
    "62e90394-69f5-4237-9190-012177145e10": ("Global Administrator", ""),
}
REF = re.compile(r"/directoryObjects/([^/]+)$")
MEMBER_ROW_KINDS = ("user", "servicePrincipal")


def _role_json(row: EntraDirectoryRole) -> dict[str, Any]:
    return {
        "@odata.type": "#microsoft.graph.directoryRole",
        "id": row.id,
        "deletedDateTime": None,
        "description": row.description,
        "displayName": row.display_name,
        "roleTemplateId": row.role_template_id,
    }


def _template_json(template_id: str) -> dict[str, Any]:
    name, description = TEMPLATES[template_id]
    return {
        "@odata.type": "#microsoft.graph.directoryRoleTemplate",
        "id": template_id,
        "description": description,
        "displayName": name,
    }


def _no_query(call: Call) -> None:
    if call.request.query:
        raise Refused(BAD, "The directory role lists take no query options on this server.", 400)


async def _role(call: Call, key: str) -> EntraDirectoryRole:
    """The activated role named by its id, or by `roleTemplateId=`. Not found is a 404."""
    if key.startswith(TEMPLATE_KEY):
        row = (
            await call.session.execute(
                select(EntraDirectoryRole).where(
                    EntraDirectoryRole.role_template_id == key[len(TEMPLATE_KEY) :]
                )
            )
        ).scalar_one_or_none()
    else:
        row = await call.session.get(EntraDirectoryRole, key)
    if row is None:
        raise Refused(NOT_FOUND, "The directory role does not exist, or it is not activated.", 404)
    return row


async def _list(call: Call) -> Response:
    _no_query(call)
    rows = await call.session.execute(
        select(EntraDirectoryRole).order_by(EntraDirectoryRole.created_at, EntraDirectoryRole.id)
    )
    values = [_role_json(row) for row in rows.scalars()]
    return odata.json_response(200, {"value": values}, request_id(call))


async def _activate(call: Call) -> Response:
    data = body(call)
    only(data, frozenset({"roleTemplateId"}))
    template_id = data.get("roleTemplateId")
    if not isinstance(template_id, str) or template_id not in TEMPLATES:
        raise Refused(BAD, "This server does not know that role template.", 400)
    taken = (
        await call.session.execute(
            select(EntraDirectoryRole.id).where(EntraDirectoryRole.role_template_id == template_id)
        )
    ).scalar_one_or_none()
    if taken is not None:
        raise Refused(BAD, "The directory role is already activated.", 400)
    name, description = TEMPLATES[template_id]
    row = EntraDirectoryRole(
        id=str(uuid.uuid4()),
        role_template_id=template_id,
        display_name=name,
        description=description,
        created_at=call.now,
    )
    await _write(call, row)
    return odata.json_response(201, _role_json(row), request_id(call))


async def _write(call: Call, row: object) -> None:
    """Adds a row. A unique value taken by a parallel call is refused as a bad request, not a crash.
    The savepoint holds the write, so a refused one leaves the session usable for the rest of the
    call (a flush before the savepoint would leave the transaction failed)."""
    try:
        async with call.session.begin_nested():
            call.session.add(row)
    except IntegrityError:
        raise Refused(
            BAD, "The directory role is already activated, or the object is already a member.", 400
        ) from None


async def _members(call: Call, role: EntraDirectoryRole) -> Response:
    _no_query(call)
    rows = await call.session.execute(
        select(EntraRoleMember)
        .where(EntraRoleMember.role_id == role.id)
        .order_by(EntraRoleMember.added_at, EntraRoleMember.member_id)
    )
    values = []
    for link in rows.scalars():
        if link.kind == "user":
            person = await call.session.get(EntraUser, link.member_id)
            if person is not None:
                values.append(user_json(person))
        else:
            principal = await call.session.get(EntraServicePrincipal, link.member_id)
            if principal is not None:
                values.append(sp_json(principal))
    return odata.json_response(200, {"value": values}, request_id(call))


def _object_id(data: dict[str, Any]) -> str:
    """The object id named by the body's `@odata.id`, which must be a directoryObjects address."""
    address = data.get("@odata.id")
    match = REF.search(address) if isinstance(address, str) else None
    if match is None:
        raise Refused(BAD, "The body must give @odata.id as a directoryObjects address.", 400)
    return match.group(1)


async def _add_member(call: Call, role: EntraDirectoryRole) -> Response:
    data = body(call)
    only(data, frozenset({"@odata.id"}))
    member_id = _object_id(data)
    kind = await azure_checks.find_kind(call, member_id)
    if kind not in MEMBER_ROW_KINDS:
        raise Refused(
            BAD,
            "This server keeps no role-assignable groups, so a group cannot hold a directory role.",
            400,
        )
    link = EntraRoleMember(role_id=role.id, member_id=member_id, kind=kind, added_at=call.now)
    await _write(call, link)
    return odata.no_content(request_id(call))


async def _remove_member(call: Call, role: EntraDirectoryRole, member_id: str) -> Response:
    removed = await call.session.execute(
        delete(EntraRoleMember)
        .where(EntraRoleMember.role_id == role.id, EntraRoleMember.member_id == member_id)
        .returning(EntraRoleMember.member_id)
    )
    if removed.first() is None:
        raise Refused(NOT_FOUND, "The object is not a member of this directory role.", 404)
    return odata.no_content(request_id(call))


async def run(call: Call, parts: list[str]) -> Response:
    """Answers the calls under /directoryRoles. `parts` is the path after it, already unquoted."""
    match (call.request.method, parts):
        case ("GET", []):
            return await _list(call)
        case ("POST", []):
            return await _activate(call)
        case ("GET", [key]):
            return odata.json_response(200, _role_json(await _role(call, key)), request_id(call))
        case ("GET", [key, "members"]):
            return await _members(call, await _role(call, key))
        case ("POST", [key, "members", "$ref"]):
            return await _add_member(call, await _role(call, key))
        case ("DELETE", [key, "members", member_id, "$ref"]):
            return await _remove_member(call, await _role(call, key), member_id)
    raise Refused(NOT_BUILT, "This directoryRoles call is not built on this server.", 501)


async def templates(call: Call, parts: list[str]) -> Response:
    """Answers the calls under /directoryRoleTemplates: the built-in templates this server knows."""
    _no_query(call)
    match (call.request.method, parts):
        case ("GET", []):
            values = [_template_json(template_id) for template_id in TEMPLATES]
            return odata.json_response(200, {"value": values}, request_id(call))
        case ("GET", [template_id]) if template_id in TEMPLATES:
            return odata.json_response(200, _template_json(template_id), request_id(call))
        case ("GET", [_]):
            raise Refused(NOT_FOUND, "The role template does not exist on this server.", 404)
    raise Refused(NOT_BUILT, "This directoryRoleTemplates call is not built on this server.", 501)
