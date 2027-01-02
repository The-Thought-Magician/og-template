"""The membership checks of a directory object: `checkMemberGroups`, `checkMemberObjects` and
`getMemberGroups`, on `/directoryObjects/{id}` and on users, groups and service principals.

Each check follows groups inside groups (Graph calls it transitive). `checkMemberGroups` and
`checkMemberObjects` take up to 20 ids and answer with the ones that hold. `getMemberGroups` answers
with every group id, and refuses more than 11,000 the way Graph does. Directory roles are not groups
here, so they are not in any answer. Contacts and devices are not objects on this server.
"""

from typing import Any, NoReturn

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.identity import azure_odata as odata
from app.cloud.identity.azure_lists import BAD, NOT_FOUND, body, fetch, only, request_id
from app.cloud.identity.azure_members import groups_of
from app.cloud.identity.azure_objects import BY_KIND, MEMBER_KINDS
from app.cloud.identity.tables_azure import EntraGroup

ACTIONS = frozenset({"checkMemberGroups", "checkMemberObjects", "getMemberGroups"})
MAX_IDS = 20  # Graph takes up to 20 ids in a check
MAX_RESULTS = 11_000  # Graph answers up to this many group ids
SECURITY_ONLY_KINDS = (
    "user",
    "servicePrincipal",
)  # the only kinds that may ask for security groups only
NOT_BUILT = "NotImplemented"


async def find_kind(call: Call, object_id: str) -> str:
    """The kind of a directory object by its id, for the `directoryObjects` address."""
    for kind in MEMBER_KINDS:
        if await call.session.get(BY_KIND[kind].model, object_id) is not None:
            return kind
    raise Refused(NOT_FOUND, "The directory object does not exist.", 404)


def _ids(data: dict[str, Any], name: str) -> list[str]:
    value = data.get(name)
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_IDS:
        raise Refused(BAD, f"{name} must be a list of 1 to {MAX_IDS} ids.", 400)
    if any(not isinstance(item, str) or not item for item in value):
        raise Refused(BAD, f"Each of {name} must be an id.", 400)
    return list(dict.fromkeys(value))  # the order of the request, without repeats


async def _answer(call: Call, values: list[str]) -> Response:
    return odata.json_response(200, {"value": values}, request_id(call))


async def answer(call: Call, object_id: str, kind: str | None, action: str) -> Response:
    """Answers one check. `kind` is None for the `directoryObjects` address, which looks the kind
    up."""
    if call.request.method != "POST":
        raise Refused(NOT_BUILT, "This check is a POST call.", 501)
    if kind is None:
        kind = await find_kind(call, object_id)
    else:
        await fetch(call, BY_KIND[kind].model, object_id, "object")
    data = body(call)
    if action == "checkMemberGroups":
        only(data, frozenset({"groupIds"}))
        wanted = _ids(data, "groupIds")
        mine = await groups_of(call, object_id, transitive=True)
        return await _answer(call, [group for group in wanted if group in mine])
    if action == "checkMemberObjects":
        only(data, frozenset({"ids"}))
        wanted = _ids(data, "ids")
        mine = await groups_of(call, object_id, transitive=True)
        return await _answer(call, [item for item in wanted if item in mine])
    only(data, frozenset({"securityEnabledOnly"}))
    security = data.get("securityEnabledOnly", False)
    if not isinstance(security, bool):
        raise Refused(BAD, "securityEnabledOnly must be true or false.", 400)
    if security and kind not in SECURITY_ONLY_KINDS:
        raise Refused(
            BAD, "securityEnabledOnly can be true only for users and service principals.", 400
        )
    found = await groups_of(call, object_id, transitive=True)
    if security and found:
        rows = await call.session.execute(
            select(EntraGroup.id).where(
                EntraGroup.id.in_(found), EntraGroup.security_enabled.is_(True)
            )
        )
        found = set(rows.scalars())
    if len(found) > MAX_RESULTS:
        raise Refused(
            "Directory_ResultSizeLimitExceeded", "There are too many groups to list at once.", 400
        )
    return await _answer(call, sorted(found))


async def directory_object(call: Call, parts: list[str]) -> Response:
    """`/directoryObjects/{id}/...`: the three checks, for an object of any kind this server
    keeps."""
    match parts:
        case [object_id, action] if action in ACTIONS:
            return await answer(call, object_id, None, action)
    raise Refused(NOT_BUILT, "This directoryObjects call is not built on this server.", 501)


def refuse_contacts(call: Call) -> NoReturn:
    """Organizational contacts and devices are not kept here; a call on one says so."""
    raise Refused(BAD, "This server has no organizational contacts or devices.", 400)
