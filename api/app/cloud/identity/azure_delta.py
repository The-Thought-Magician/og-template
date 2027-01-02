"""Delta calls of the Graph collections: `/users/delta`, `/groups/delta`,
`/servicePrincipals/delta`.

The first call gives every object, page by page, and ends with a deltaLink. A later call, with that
deltaLink's token, gives what changed since, from the change log. A token is text,
`phase:mark:cursor`,
and it is read strictly. The change log keeps its numbers in commit order, because each write takes
one advisory lock until its transaction ends; so a number is never seen before an older one.

Two more options follow Graph's own protocol. `$filter=id eq '...' or id eq '...'` (up to 50
objects)
limits the round to those objects. On groups, `$select=members` (or `owners`) adds a `members@delta`
(or `owners@delta`) list of the ids of the members that changed; a membership change alone gives an
item with only the id and that list. Graph takes the other options only in the first request, and
keeps them in the link, so the links this server gives keep them too.
"""

from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode

from sqlalchemy import select, text, tuple_
from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.identity import azure_odata as odata
from app.cloud.identity.azure_lists import BAD, Collection, picked, request_id, root
from app.cloud.identity.tables_azure import EntraChange, EntraGroupMember

PAGE = 100  # objects per page of a delta answer
MAX_FILTER_IDS = 50  # Graph's limit on objects in a delta $filter
CHANGE_LOCK = 7_301_001  # the advisory lock that keeps change numbers in commit order
PHASES = frozenset({"full", "chg", "done"})
REFUSED_OPTIONS = ("$orderby", "$top", "$count", "$search", "$skip")
RELATIONS = {"members": "member", "owners": "owner"}  # the $select name, and the role it stands for
MEMBER_TYPES = {
    "user": "#microsoft.graph.user",
    "group": "#microsoft.graph.group",
    "servicePrincipal": "#microsoft.graph.servicePrincipal",
}
BAD_TOKEN = "The delta token is not valid."


@dataclass(frozen=True)
class Token:
    phase: str  # "full" while listing all, "chg" while reading changes, "done" between rounds
    mark: int  # the change number the round started at (full and done), or its end (chg)
    cursor: str  # the last object id (full), the last change number (chg), or empty


@dataclass(frozen=True)
class Options:
    fields: tuple[str, ...] | None  # None: every field; otherwise the named ones
    relations: tuple[str, ...]  # "members" and/or "owners", groups only
    ids: tuple[str, ...] | None  # None: every object; otherwise only these


def encode(token: Token) -> str:
    return f"{token.phase}:{token.mark}:{token.cursor}"


def decode(raw: str | None) -> Token | None:
    if raw is None:
        return None
    parts = raw.split(":", 2)
    if (
        len(parts) != 3
        or parts[0] not in PHASES
        or not odata.is_number(parts[1])
        or len(parts[2]) > 64
    ):
        raise Refused(BAD, BAD_TOKEN, 400)
    token = Token(parts[0], int(parts[1]), parts[2])
    if token.phase == "chg" and not odata.is_number(token.cursor):
        raise Refused(BAD, BAD_TOKEN, 400)
    return token


def _query(call: Call) -> dict[str, str]:
    return dict(parse_qsl(call.request.query, keep_blank_values=True))


def _ids(raw: str | None) -> tuple[str, ...] | None:
    """Reads `id eq 'a' or id eq 'b'`. Any other filter is refused, as Graph refuses it."""
    if raw is None:
        return None
    found: list[str] = []
    for part in raw.split(" or "):
        left, sep, right = part.strip().partition(" eq ")
        value = right.strip()
        if not sep or left.strip() != "id" or len(value) < 2 or value[0] != "'" or value[-1] != "'":
            raise Refused(BAD, "The delta $filter takes only id eq 'value', joined with or.", 400)
        found.append(value[1:-1].replace("''", "'"))
    if len(found) > MAX_FILTER_IDS:
        raise Refused(BAD, f"The delta $filter takes up to {MAX_FILTER_IDS} objects.", 400)
    return tuple(found)


def _options(call: Call, coll: Collection) -> Options:
    query = _query(call)
    for name in REFUSED_OPTIONS:
        if name in query:
            raise Refused(BAD, f"This server's delta call takes no {name}.", 400)
    names = tuple(part.strip() for part in query.get("$select", "").split(",") if part.strip())
    relations = tuple(name for name in names if name in RELATIONS)
    if relations and coll.name != "groups":
        raise Refused(BAD, "Only groups have members and owners in delta.", 400)
    fields = tuple(name for name in names if name not in RELATIONS) if "$select" in query else None
    unknown = [name for name in fields or () if name not in coll.select_fields]
    if unknown:
        raise Refused(BAD, f"This server cannot select {unknown[0]}.", 400)
    return Options(fields, relations, _ids(query.get("$filter")))


def _link(call: Call, coll: Collection, token: Token, key: str) -> str:
    query = [
        (name, value)
        for name, value in parse_qsl(call.request.query, keep_blank_values=True)
        if name not in ("$skiptoken", "$deltatoken")
    ]
    query.append((key, encode(token)))
    return f"{root(call)}/{coll.name}/delta?{urlencode(query, safe='$')}"


def _answer(
    call: Call, coll: Collection, items: list[dict[str, Any]], token: Token, *, more: bool
) -> Response:
    """A page of the answer: a nextLink to the rest of the round, or the deltaLink that ends it."""
    data: dict[str, Any] = {"@odata.context": f"{root(call)}/$metadata#{coll.name}", "value": items}
    if more:
        data["@odata.nextLink"] = _link(call, coll, token, "$skiptoken")
    else:
        data["@odata.deltaLink"] = _link(call, coll, token, "$deltatoken")
    return odata.json_response(200, data, request_id(call))


async def latest_mark(call: Call) -> int:
    """The last change number that is committed. Writers hold the lock until they commit."""
    found = await call.session.execute(text("SELECT COALESCE(MAX(seq), 0) FROM entra_changes"))
    return int(found.scalar_one())


async def log_change(
    call: Call,
    kind: str,
    object_id: str,
    removed: bool = False,
    member_id: str | None = None,
    role: str | None = None,
) -> None:
    """Writes one change. The lock is held until the transaction ends, so numbers follow commit
    order.

    A membership change is logged on the group (`object_id`), with the member and its role."""
    await call.session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": CHANGE_LOCK})
    call.session.add(
        EntraChange(
            kind=kind,
            object_id=object_id,
            removed=removed,
            at=call.now,
            member_id=member_id,
            role=role,
        )
    )
    await call.session.flush()


def _removed(object_id: str) -> dict[str, Any]:
    return {"id": object_id, "@removed": {"reason": "deleted"}}


async def _memberships(
    call: Call, group_ids: list[str], roles: list[str]
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """The members of each group for each role, in the order a members list keeps."""
    rows = await call.session.execute(
        select(
            EntraGroupMember.group_id,
            EntraGroupMember.role,
            EntraGroupMember.member_id,
            EntraGroupMember.kind,
        )
        .where(EntraGroupMember.group_id.in_(group_ids), EntraGroupMember.role.in_(roles))
        .order_by(EntraGroupMember.added_at, EntraGroupMember.member_id)
    )
    found: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for group_id, role, member_id, kind in rows.all():
        found.setdefault((group_id, role), []).append(
            {"@odata.type": MEMBER_TYPES[kind], "id": member_id}
        )
    return found


def _with_relations(
    item: dict[str, Any], object_id: str, relations: tuple[str, ...], found: dict[Any, Any]
) -> None:
    for relation in relations:
        item[f"{relation}@delta"] = list(found.get((object_id, RELATIONS[relation]), []))


async def _full_page(call: Call, coll: Collection, token: Token, opts: Options) -> Response:
    where = [coll.model.id > token.cursor]
    if opts.ids is not None:
        where.append(coll.model.id.in_(opts.ids))
    rows = list(
        (
            await call.session.execute(
                select(coll.model).where(*where).order_by(coll.model.id).limit(PAGE + 1)
            )
        ).scalars()
    )
    page = rows[:PAGE]
    roles = [RELATIONS[name] for name in opts.relations]
    found = await _memberships(call, [row.id for row in page], roles) if roles else {}
    items = []
    for row in page:
        item = picked(coll.to_json(row), opts.fields)
        _with_relations(item, row.id, opts.relations, found)
        items.append(item)
    if len(rows) > PAGE:
        return _answer(call, coll, items, Token("full", token.mark, page[-1].id), more=True)
    return _answer(call, coll, items, Token("done", token.mark, ""), more=False)


async def _current_kinds(
    call: Call, pairs: list[tuple[str, str, str]]
) -> dict[tuple[str, str, str], str]:
    """The kind of each membership that still exists, by (group, member, role)."""
    if not pairs:
        return {}
    rows = await call.session.execute(
        select(
            EntraGroupMember.group_id,
            EntraGroupMember.member_id,
            EntraGroupMember.role,
            EntraGroupMember.kind,
        ).where(
            tuple_(
                EntraGroupMember.group_id, EntraGroupMember.member_id, EntraGroupMember.role
            ).in_(pairs)
        )
    )
    return {(group, member, role): kind for group, member, role, kind in rows.all()}


async def _changes_page(call: Call, coll: Collection, token: Token, opts: Options) -> Response:
    where = [
        EntraChange.kind == coll.name,
        EntraChange.seq > int(token.cursor),
        EntraChange.seq <= token.mark,
    ]
    if opts.ids is not None:
        where.append(EntraChange.object_id.in_(opts.ids))
    rows = list(
        (
            await call.session.execute(
                select(EntraChange).where(*where).order_by(EntraChange.seq).limit(PAGE + 1)
            )
        ).scalars()
    )
    batch = rows[:PAGE]
    if not batch:
        return _answer(call, coll, [], Token("done", token.mark, ""), more=False)
    wanted_roles = {RELATIONS[name]: name for name in opts.relations}
    group_level: set[str] = set()
    order: list[str] = []
    member_changes = []
    for change in batch:
        if change.member_id is None:
            group_level.add(change.object_id)
        elif change.role in wanted_roles:
            member_changes.append(change)
        else:
            continue
        if change.object_id not in order:
            order.append(change.object_id)
    objects = (
        {
            row.id: row
            for row in (
                await call.session.execute(select(coll.model).where(coll.model.id.in_(order)))
            ).scalars()
        }
        if order
        else {}
    )
    kinds = await _current_kinds(
        call,
        list(
            {
                (change.object_id, change.member_id, change.role)
                for change in member_changes
                if change.member_id
            }
        ),
    )
    deltas: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for change in member_changes:
        relation = wanted_roles[change.role]
        kind = kinds.get((change.object_id, change.member_id, change.role))
        entry = (
            {"@odata.type": MEMBER_TYPES[kind], "id": change.member_id}
            if kind
            else _removed(change.member_id)
        )
        deltas.setdefault((change.object_id, relation), {})[change.member_id] = entry
    items: list[dict[str, Any]] = []
    for object_id in order:
        row = objects.get(object_id)
        if row is None:
            items.append(_removed(object_id))
            continue
        item: dict[str, Any] = (
            picked(coll.to_json(row), opts.fields)
            if object_id in group_level
            else {"id": object_id}
        )
        for relation in opts.relations:
            item[f"{relation}@delta"] = list(deltas.get((object_id, relation), {}).values())
        items.append(item)
    if len(rows) > PAGE:
        return _answer(call, coll, items, Token("chg", token.mark, str(batch[-1].seq)), more=True)
    return _answer(call, coll, items, Token("done", token.mark, ""), more=False)


async def delta(call: Call, coll: Collection) -> Response:
    opts = _options(call, coll)
    query = _query(call)
    token = decode(query.get("$deltatoken") or query.get("$skiptoken"))
    if token is None:
        return await _full_page(call, coll, Token("full", await latest_mark(call), ""), opts)
    if token.phase == "full":
        return await _full_page(call, coll, token, opts)
    if token.phase == "done":
        # A new round: the changes after the last mark, up to the mark taken now.
        round_token = Token("chg", await latest_mark(call), str(token.mark))
        return await _changes_page(call, coll, round_token, opts)
    return await _changes_page(call, coll, token, opts)
