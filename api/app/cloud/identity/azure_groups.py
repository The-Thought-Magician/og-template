"""Microsoft Graph groups (`/v1.0/groups`): create, read, list, change, delete, members, owners and
delta.

A group is a security group or a Microsoft 365 group (`groupTypes` holds `Unified`). Members and
owners
are kept by azure_members; this module reads the bind lists of a PATCH and hands them over.
"""

from typing import Any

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
from app.cloud.identity.azure_objects import GROUPS
from app.cloud.identity.tables_azure import EntraGroup, new_id

CREATE = frozenset(
    {"displayName", "description", "mailNickname", "mailEnabled", "securityEnabled", "groupTypes"}
)
UPDATE = frozenset(
    {"displayName", "description", "mailNickname", "members@odata.bind", "owners@odata.bind"}
)
BIND_LIMIT = 20  # Graph takes up to 20 members in one request
NOT_BUILT = "NotImplemented"


def _types(data: dict[str, Any]) -> list[str]:
    value = data.get("groupTypes", [])
    if not isinstance(value, list) or any(item != "Unified" for item in value) or len(value) > 1:
        raise Refused(BAD, 'groupTypes takes either nothing or ["Unified"].', 400)
    return list(value)


async def create(call: Call) -> Response:
    data = body(call)
    only(data, CREATE)
    name = text(data, "displayName", 256, required=True) or ""
    types = _types(data)
    unified = "Unified" in types
    mail_on = flag(data, "mailEnabled")
    security_on = flag(data, "securityEnabled")
    if unified and security_on:
        raise Refused(BAD, "A Microsoft 365 group cannot also be a security group.", 400)
    row = EntraGroup(
        id=new_id(),
        display_name=name,
        description=text(data, "description", 1024),
        mail_nickname=text(data, "mailNickname", 64) or "",
        mail_enabled=unified if mail_on is None else mail_on,
        security_enabled=not unified if security_on is None else security_on,
        group_types=types,
        created_at=call.now,
    )
    call.session.add(row)
    await call.session.flush()
    await azure_delta.log_change(call, "groups", row.id)
    return odata.json_response(201, GROUPS.to_json(row), request_id(call))


async def update(call: Call, group: EntraGroup) -> Response:
    data = body(call)
    only(data, UPDATE)
    if (name := text(data, "displayName", 256)) is not None:
        group.display_name = name
    if "description" in data:
        group.description = text(data, "description", 1024)
    if (nick := text(data, "mailNickname", 64)) is not None:
        group.mail_nickname = nick
    for role, key in (("member", "members@odata.bind"), ("owner", "owners@odata.bind")):
        if key in data:
            await _bind(call, group, role, data[key])
    await azure_delta.log_change(call, "groups", group.id)
    return no_content(call)


async def _bind(call: Call, group: EntraGroup, role: str, refs: Any) -> None:
    """Adds the objects of a bind list, one by one. Any refusal stops the whole request."""
    if not isinstance(refs, list) or len(refs) > BIND_LIMIT:
        raise Refused(
            BAD, f"{role}s@odata.bind must be a list of up to {BIND_LIMIT} references.", 400
        )
    for raw in refs:
        if not isinstance(raw, str):
            raise Refused(BAD, "Each bind reference must be text.", 400)
        kind, member_id = await azure_members.resolve_ref(call, raw)
        await azure_members.add_member(call, group, role, kind, member_id)


async def delete(call: Call, group_id: str) -> Response:
    """Deletes the group into the deleted items. Its memberships are not kept: Graph's restore of a
    group is not read in this round, so a restored group starts with no members (see the spec)."""
    row = await fetch(call, EntraGroup, group_id, "group")
    await azure_deleted.keep(call, "groups", row)
    await call.session.delete(row)
    await call.session.flush()
    await azure_members.forget(call, row.id)
    await azure_delta.log_change(call, "groups", row.id, removed=True)
    return no_content(call)


async def run(call: Call, parts: list[str]) -> Response:
    """Answers the calls under /groups. `parts` is the path after it, already unquoted."""
    match (call.request.method, parts):
        case ("GET", []):
            return await list_rows(call, GROUPS)
        case ("GET", ["$count"]):
            return await count_rows(call, GROUPS)
        case ("GET", ["delta"] | ["delta()"]):
            return await azure_delta.delta(call, GROUPS)
        case ("POST", []):
            return await create(call)
        case ("GET", [group_id]):
            return await one(call, GROUPS, await fetch(call, EntraGroup, group_id, "group"))
        case ("PATCH", [group_id]):
            return await update(call, await fetch(call, EntraGroup, group_id, "group"))
        case ("DELETE", [group_id]):
            return await delete(call, group_id)
        case ("GET", [group_id, "memberOf"]):
            return await azure_members.member_of(call, group_id, "group", transitive=False)
        case ("GET", [group_id, "transitiveMemberOf"]):
            return await azure_members.member_of(call, group_id, "group", transitive=True)
        case ("POST", [group_id, action]) if action in azure_checks.ACTIONS:
            return await azure_checks.answer(call, group_id, "group", action)
        case ("GET" | "POST" | "DELETE", [group_id, *rest]) if rest[:1] in (
            ["members"],
            ["owners"],
        ):
            # A shared lock: a member added now keeps this group from being deleted until it is
            # committed.
            group = await fetch(call, EntraGroup, group_id, "group", share=True)
            return await azure_members.route(call, group, rest)
    raise Refused(NOT_BUILT, "This groups call is not built on this server.", 501)
