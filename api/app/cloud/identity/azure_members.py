"""Group members and owners, and the memberOf calls of users, groups and service principals.

A member is a user, a group or a service principal; an owner is a user or a service principal. A
Microsoft 365 group (`Unified`) takes only users, and a group can be a member of a security group
only. Adding an object is one insert that does nothing when the row is there, so two parallel adds
cannot both succeed. Membership changes are not written to the change log, because Graph's delta
for groups is not confirmed to report them (see docs/cloud/identity-azure.md).
"""

from dataclasses import replace
from typing import Any
from urllib.parse import parse_qsl

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.identity import azure_delta
from app.cloud.identity import azure_odata as odata
from app.cloud.identity.azure_lists import (
    BAD,
    NOT_FOUND,
    body,
    check_query_rules,
    conditions,
    consistency_eventual,
    fetch,
    no_content,
    only,
    picked,
    request_id,
    root,
    text,
)
from app.cloud.identity.azure_objects import BY_KIND, GROUPS, MEMBER_KINDS
from app.cloud.identity.tables_azure import EntraGroup, EntraGroupMember, EntraRoleMember

OWNER_KINDS = ("user", "servicePrincipal")
CAST = {
    "microsoft.graph.user": "user",
    "microsoft.graph.group": "group",
    "microsoft.graph.servicePrincipal": "servicePrincipal",
}
NO_CAST_KINDS = ("microsoft.graph.device", "microsoft.graph.orgContact")
REF_PREFIX = "https://graph.microsoft.com/v1.0/"
REF_KINDS: dict[str, str | None] = {
    "directoryObjects": None,
    "users": "user",
    "groups": "group",
    "servicePrincipals": "servicePrincipal",
    "servicePrincipal": "servicePrincipal",
}
MEMBER_PAGE = 100  # Graph's default page for members; the largest is 999
MAX_DEPTH = 20  # how deep a transitive memberOf walks
FILTER_FIELDS = frozenset().union(*(coll.columns for coll in BY_KIND.values()))
SELECT_FIELDS = frozenset().union(*(coll.select_fields for coll in BY_KIND.values()))
NOT_BUILT = "NotImplemented"


def _read(call: Call, fields: frozenset[str], selects: frozenset[str]) -> odata.Page:
    """Reads the options of a list. $orderby is refused here: the members list keeps no sort
    order."""
    page = odata.read_page(call, fields, selects, frozenset())
    check_query_rules(call, page)
    if "$top" not in dict(parse_qsl(call.request.query, keep_blank_values=True)):
        page = replace(page, top=MEMBER_PAGE)
    return page


def _shape(rest: list[str], group: EntraGroup, role: str) -> tuple[tuple[str, ...], bool, str]:
    """Reads the part after `members` or `owners`: an optional cast, and an optional $count."""
    count = bool(rest) and rest[-1] == "$count"
    names = rest[:-1] if count else rest
    if not names:
        kinds = MEMBER_KINDS if role == "member" else OWNER_KINDS
        return kinds, count, ""
    if len(names) > 1:
        raise Refused(NOT_BUILT, "This members call is not built on this server.", 501)
    name = names[0]
    if name in NO_CAST_KINDS:
        raise Refused(BAD, "This server has no devices or organizational contacts.", 400)
    if name not in CAST:
        raise Refused(NOT_BUILT, "This members call is not built on this server.", 501)
    if CAST[name] == "group" and "Unified" in group.group_types:
        raise Refused(
            "Request_UnsupportedQuery", "A Microsoft 365 group has no group members.", 400
        )
    return (CAST[name],), count, f"/{name}"


async def _objects(
    call: Call, kind: str, ids: list[str], clauses: tuple[odata.Clause, ...]
) -> list[dict[str, Any]]:
    coll = BY_KIND[kind]
    if any(clause.field not in coll.columns for clause in clauses):
        return []
    rows = await call.session.execute(
        select(coll.model)
        .where(coll.model.id.in_(ids), *conditions(coll, clauses))
        .order_by(coll.model.created_at, coll.model.id)
    )
    return [coll.to_json(row) for row in rows.scalars()]


async def _matching(
    call: Call, group_id: str, role: str, kinds: tuple[str, ...], clauses: tuple[odata.Clause, ...]
) -> list[dict[str, Any]]:
    rows = await call.session.execute(
        select(EntraGroupMember.member_id, EntraGroupMember.kind)
        .where(
            EntraGroupMember.group_id == group_id,
            EntraGroupMember.role == role,
            EntraGroupMember.kind.in_(kinds),
        )
        .order_by(EntraGroupMember.added_at, EntraGroupMember.member_id)
    )
    by_kind: dict[str, list[str]] = {}
    for member_id, kind in rows.all():
        by_kind.setdefault(kind, []).append(member_id)
    out: list[dict[str, Any]] = []
    for kind in MEMBER_KINDS:  # a fixed order, so that paging stays the same between calls
        if kind in by_kind:
            out += await _objects(call, kind, by_kind[kind], clauses)
    return out


def _paged(
    call: Call, base: str, objects: list[dict[str, Any]], page: odata.Page, context: str
) -> Response:
    total = len(objects)
    items = [picked(item, page.select) for item in objects[page.skip : page.skip + page.top]]
    data: dict[str, Any] = {"@odata.context": f"{root(call)}/$metadata#{context}", "value": items}
    if page.count:
        data["@odata.count"] = total
    data |= odata.next_link(call, base, page, total)
    return odata.json_response(200, data, request_id(call))


def _count(call: Call, total: int) -> Response:
    if not consistency_eventual(call):
        raise Refused(BAD, "The $count path needs the header ConsistencyLevel: eventual.", 400)
    return Response(
        str(total), 200, headers={"request-id": request_id(call)}, media_type="text/plain"
    )


async def list_members(call: Call, group: EntraGroup, role: str, rest: list[str]) -> Response:
    kinds, count_only, cast = _shape(rest, group, role)
    page = _read(call, FILTER_FIELDS, SELECT_FIELDS)
    objects = await _matching(call, group.id, role, kinds, page.clauses)
    if count_only:
        return _count(call, len(objects))
    base = f"{root(call)}/groups/{group.id}/{role}s{cast}"
    return _paged(call, base, objects, page, "directoryObjects")


async def resolve_ref(call: Call, raw: str) -> tuple[str, str]:
    """Reads an `@odata.id` of an object of this server, and says which kind it is."""
    if not raw.startswith(REF_PREFIX):
        raise Refused(BAD, f"The reference must start with {REF_PREFIX}.", 400)
    parts = raw[len(REF_PREFIX) :].split("/")
    if len(parts) != 2 or not parts[1] or len(parts[1]) > 64:
        raise Refused(BAD, "The reference must name one object by its id.", 400)
    if parts[0] not in REF_KINDS:
        raise Refused(BAD, "This server adds users, groups and service principals only.", 400)
    object_id, kind = parts[1], REF_KINDS[parts[0]]
    if kind is not None:
        await fetch(call, BY_KIND[kind].model, object_id, "object to add")
        return kind, object_id
    for candidate in MEMBER_KINDS:
        if await call.session.get(BY_KIND[candidate].model, object_id) is not None:
            return candidate, object_id
    raise Refused(NOT_FOUND, "The object to add does not exist.", 404)


async def add_member(call: Call, group: EntraGroup, role: str, kind: str, member_id: str) -> None:
    unified = "Unified" in group.group_types
    if unified and kind != "user":
        raise Refused(BAD, "A Microsoft 365 group takes only users.", 400)
    if role == "owner" and kind not in OWNER_KINDS:
        raise Refused(BAD, "An owner must be a user or a service principal.", 400)
    if kind == "group":
        if member_id == group.id:
            raise Refused(BAD, "A group cannot be its own member.", 400)
        other = await fetch(call, EntraGroup, member_id, "object to add", share=True)
        if not other.security_enabled or "Unified" in other.group_types:
            raise Refused(BAD, "Only a security group can be a member of a group.", 400)
    else:
        await fetch(call, BY_KIND[kind].model, member_id, "object to add", share=True)
    stmt = (
        insert(EntraGroupMember)
        .values(group_id=group.id, member_id=member_id, role=role, kind=kind, added_at=call.now)
        .on_conflict_do_nothing()
        .returning(EntraGroupMember.member_id)
    )
    try:
        # The row comes back only when it was inserted: the row count of this insert is not known.
        added = (await call.session.execute(stmt)).scalar_one_or_none()
    except IntegrityError:
        raise Refused(NOT_FOUND, "The group or the object to add does not exist.", 404) from None
    if added is None:
        raise Refused(BAD, "The object already has this role in the group.", 400)
    await azure_delta.log_change(call, "groups", group.id, member_id=member_id, role=role)


async def add_ref(call: Call, group: EntraGroup, role: str) -> Response:
    data = body(call)
    only(data, frozenset({"@odata.id"}))
    kind, member_id = await resolve_ref(call, text(data, "@odata.id", 300, required=True) or "")
    await add_member(call, group, role, kind, member_id)
    return no_content(call)


async def remove_ref(call: Call, group: EntraGroup, role: str, member_id: str) -> Response:
    removed = await call.session.execute(
        delete(EntraGroupMember)
        .where(
            EntraGroupMember.group_id == group.id,
            EntraGroupMember.member_id == member_id,
            EntraGroupMember.role == role,
        )
        .returning(EntraGroupMember.member_id)
    )
    if removed.first() is None:
        raise Refused(NOT_FOUND, "The object is not a member of the group with this role.", 404)
    await azure_delta.log_change(
        call, "groups", group.id, removed=True, member_id=member_id, role=role
    )
    return no_content(call)


async def route(call: Call, group: EntraGroup, parts: list[str]) -> Response:
    """Answers `/groups/{id}/members...` and `/groups/{id}/owners...`. `parts` starts at members or
    owners."""
    if not parts or parts[0] not in ("members", "owners"):
        raise Refused(NOT_BUILT, "This group call is not built on this server.", 501)
    role = "member" if parts[0] == "members" else "owner"
    rest = parts[1:]
    match (call.request.method, rest):
        case ("GET", _):
            return await list_members(call, group, role, rest)
        case ("POST", ["$ref"]):
            return await add_ref(call, group, role)
        case ("DELETE", [member_id, "$ref"]):
            return await remove_ref(call, group, role, member_id)
    raise Refused(NOT_BUILT, "This members call is not built on this server.", 501)


async def groups_of(call: Call, object_id: str, transitive: bool) -> set[str]:
    """The ids of the groups an object is a member of. A transitive walk follows groups inside
    groups,
    up to MAX_DEPTH steps, so a loop of groups ends."""
    found: set[str] = set()
    frontier = {object_id}
    for _ in range(MAX_DEPTH if transitive else 1):
        if not frontier:
            break
        rows = await call.session.execute(
            select(EntraGroupMember.group_id).where(
                EntraGroupMember.member_id.in_(frontier), EntraGroupMember.role == "member"
            )
        )
        new = set(rows.scalars()) - found
        found |= new
        frontier = new
    return found


async def member_of(call: Call, object_id: str, kind: str, transitive: bool) -> Response:
    """The groups an object belongs to. A transitive call follows groups inside groups."""
    await fetch(call, BY_KIND[kind].model, object_id, "object")
    found = await groups_of(call, object_id, transitive)
    page = _read(call, frozenset(GROUPS.columns), GROUPS.select_fields)
    rows = await call.session.execute(
        select(EntraGroup)
        .where(EntraGroup.id.in_(found), *conditions(GROUPS, page.clauses))
        .order_by(EntraGroup.created_at, EntraGroup.id)
    )
    objects = [GROUPS.to_json(row) for row in rows.scalars()]
    plural = "transitiveMemberOf" if transitive else "memberOf"
    base = f"{root(call)}/{BY_KIND[kind].name}/{object_id}/{plural}"
    return _paged(call, base, objects, page, "directoryObjects")


async def forget(call: Call, object_id: str) -> None:
    """Removes the memberships of an object that is deleted, and logs each removal for the delta
    calls.
    The caller deletes the object first and flushes, so a membership added at the same time waits
    for it."""
    rows = (
        await call.session.execute(
            select(EntraGroupMember.group_id, EntraGroupMember.role).where(
                EntraGroupMember.member_id == object_id
            )
        )
    ).all()
    await call.session.execute(
        delete(EntraGroupMember).where(EntraGroupMember.member_id == object_id)
    )
    # A directory role the object held goes with it; a restore does not bring it back (see the
    # docs).
    await call.session.execute(
        delete(EntraRoleMember).where(EntraRoleMember.member_id == object_id)
    )
    for group_id, role in rows:
        await azure_delta.log_change(
            call, "groups", group_id, removed=True, member_id=object_id, role=role
        )
