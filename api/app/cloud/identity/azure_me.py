"""The `/me` calls of Microsoft Graph: a signed-in person reads and changes their own account.

Only the token of a person reaches these calls (the sign-in's access token, with an `scp` claim);
the
dispatcher in azure.py refuses every other token here. A person may change only their display name
and
their own password; every other property is refused with a plain sentence, not ignored.

The password change counts wrong tries with the sign-in's lock (azure_login), so a stolen token
cannot
guess the current password without limit.
"""

import asyncio
import json
from typing import Any

from starlette.responses import Response

from app.auth import passwords
from app.cloud.call import Call, Refused
from app.cloud.identity import azure_checks, azure_members
from app.cloud.identity import azure_odata as odata
from app.cloud.identity.azure_lists import BAD, body, only, request_id, text
from app.cloud.identity.azure_login import _clear, _locked_now, _row, _wrong
from app.cloud.identity.azure_objects import user_json
from app.cloud.identity.tables_azure import EntraUser

PROFILE_FIELDS = frozenset({"displayName"})
PASSWORD_FIELDS = frozenset({"currentPassword", "newPassword"})
PASSWORD_LIMIT = 256
CHECK_ACTIONS = frozenset({"checkMemberGroups", "checkMemberObjects", "getMemberGroups"})
NOT_BUILT = "NotImplemented"
WRONG_CURRENT = "The current password is not right."
LOCKED = "Too many wrong passwords. Try again later."


async def _me(call: Call, user_id: str) -> EntraUser:
    row = await call.session.get(EntraUser, user_id)
    if row is None or not row.account_enabled:
        raise Refused(
            "InvalidAuthenticationToken", "The person of this token is gone or disabled.", 401
        )
    return row


async def _get(call: Call, user_id: str) -> Response:
    row = await _me(call, user_id)
    return odata.json_response(200, user_json(row), request_id(call))


async def _patch(call: Call, user_id: str) -> Response:
    data = body(call)
    only(data, PROFILE_FIELDS)
    row = await _me(call, user_id)
    if "displayName" in data:
        row.display_name = text(data, "displayName", 256, required=True) or ""
    await call.session.flush()
    return _no_content(call)


def _no_content(call: Call) -> Response:
    return odata.no_content(request_id(call))


def _failed(call: Call, code: str, message: str, status: int) -> Response:
    """A plain error answer, not a raise: the handler's transaction is undone on a raise, and a
    wrong
    try has to be counted. So a failed check answers with this body and the count is kept."""
    rid = request_id(call)
    body_json = {"error": {"code": code, "message": message, "innerError": {"request-id": rid}}}
    return Response(
        json.dumps(body_json), status, headers={"request-id": rid}, media_type="application/json"
    )


async def _check_current(call: Call, row: EntraUser, current: str) -> Response | None:
    """Checks the current password with the sign-in's lock. Returns the error answer, or None when
    the
    password is right. A wrong try is counted, and the count is kept because the answer is not a
    raise."""
    state = await _row(call, row)
    if _locked_now(state, call):
        return _failed(call, "Authorization_RequestDenied", LOCKED, 403)
    if row.password_hash is None:
        return _failed(call, BAD, WRONG_CURRENT, 400)
    matches = await asyncio.to_thread(passwords.verify, current, row.password_hash)
    if not matches:
        if _wrong(call, state):
            return _failed(call, "Authorization_RequestDenied", LOCKED, 403)
        return _failed(call, BAD, WRONG_CURRENT, 400)
    _clear(state)
    return None


async def _change_password(call: Call, user_id: str) -> Response:
    data: dict[str, Any] = body(call)
    only(data, PASSWORD_FIELDS)
    current = text(data, "currentPassword", PASSWORD_LIMIT, required=True) or ""
    new = text(data, "newPassword", PASSWORD_LIMIT, required=True) or ""
    row = await _me(call, user_id)
    failed = await _check_current(call, row, current)
    if failed is not None:
        return failed
    row.password_hash = await asyncio.to_thread(passwords.hash, new)
    row.force_change = False
    await call.session.flush()
    return _no_content(call)


async def run(call: Call, user_id: str, parts: list[str]) -> Response:
    """Answers the calls under /me. `parts` is the path after it, already unquoted."""
    match (call.request.method, parts):
        case ("GET", []):
            return await _get(call, user_id)
        case ("PATCH", []):
            return await _patch(call, user_id)
        case ("POST", ["changePassword"]):
            return await _change_password(call, user_id)
        case ("GET", ["memberOf"]):
            return await azure_members.member_of(
                call, await _object(call, user_id), "user", transitive=False
            )
        case ("GET", ["transitiveMemberOf"]):
            return await azure_members.member_of(
                call, await _object(call, user_id), "user", transitive=True
            )
        case ("POST", [action]) if action in CHECK_ACTIONS:
            return await azure_checks.answer(call, await _object(call, user_id), "user", action)
    raise Refused(NOT_BUILT, "This /me call is not built on this server.", 501)


async def _object(call: Call, user_id: str) -> str:
    await _me(call, user_id)
    return user_id
