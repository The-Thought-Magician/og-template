"""Cosmos users, their permissions (made into resource tokens) and the offers of containers."""

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from app.cloud.call import Call
from app.cloud.data import azure_cosmos_auth as auth
from app.cloud.data.azure_cosmos_common import (
    _body,
    _database,
    _json,
    _name,
    _new_rid,
    offer_value,
    page_rows,
)
from app.cloud.data.azure_errors import cosmos
from app.cloud.data.tables_azure import AzureContainer, AzureUser, AzureUserPermission


async def _users(call: Call, caller: auth.CosmosCaller, database: str, rest: list[str]) -> Response:
    rid = call.request.request_id
    method = call.request.method
    session = call.session
    await _database(call, caller, database)
    if not rest:
        if method == "GET":
            stmt = select(AzureUser).where(
                AzureUser.account == caller.account, AzureUser.database == database
            )
            rows, headers = await page_rows(session, stmt, AzureUser.id, lambda row: row.id, call)
            bodies = [_user_body(row) for row in rows]
            return _json(
                {"_rid": database, "Users": bodies, "_count": len(bodies)}, 200, rid, headers
            )
        if method == "POST":
            body = _body(call)
            name = _name(body.get("id") if isinstance(body, dict) else None)
            row = AzureUser(account=caller.account, database=database, id=name, rid=_new_rid())
            try:
                async with session.begin_nested():
                    session.add(row)
                    await session.flush()
            except IntegrityError:
                raise cosmos(
                    "Conflict", "Resource with specified id or name already exists.", 409
                ) from None
            return _json(_user_body(row), 201, rid)
        raise cosmos("MethodNotAllowed", "Users take GET or POST.", 405)
    user = await session.get(AzureUser, (caller.account, database, rest[0]))
    if user is None:
        raise cosmos("NotFound", "Resource Not Found.", 404)
    if len(rest) == 1:
        if method == "GET":
            return _json(_user_body(user), 200, rid)
        if method == "DELETE":
            await session.execute(
                delete(AzureUserPermission).where(
                    AzureUserPermission.account == caller.account,
                    AzureUserPermission.database == database,
                    AzureUserPermission.user_id == user.id,
                )
            )
            await session.delete(user)
            await session.flush()
            return _json(None, 204, rid)
        raise cosmos("MethodNotAllowed", "A user takes GET or DELETE.", 405)
    if rest[1] != "permissions":
        raise cosmos("BadRequest", "This path is not a Cosmos resource on this server.", 400)
    return await _permissions(call, caller, database, user, rest[2:])


def _user_body(row: AzureUser) -> dict[str, Any]:
    return {
        "id": row.id,
        "_rid": row.rid,
        "_self": f"users/{row.rid}/",
        "_etag": f'"{row.rid}"',
        "_permissions": "permissions/",
    }


async def _permissions(
    call: Call, caller: auth.CosmosCaller, database: str, user: AzureUser, rest: list[str]
) -> Response:
    rid = call.request.request_id
    method = call.request.method
    session = call.session
    if not rest:
        if method == "GET":
            stmt = select(AzureUserPermission).where(
                AzureUserPermission.account == caller.account,
                AzureUserPermission.database == database,
                AzureUserPermission.user_id == user.id,
            )
            rows, headers = await page_rows(
                session, stmt, AzureUserPermission.id, lambda row: row.id, call
            )
            bodies = [_permission_body(call, caller, row) for row in rows]
            return _json(
                {"_rid": user.rid, "Permissions": bodies, "_count": len(bodies)}, 200, rid, headers
            )
        if method == "POST":
            body = _body(call)
            if not isinstance(body, dict):
                raise cosmos("BadRequest", "A permission is a JSON object.", 400)
            name = _name(body.get("id"))
            mode = body.get("permissionMode")
            resource = body.get("resource")
            if mode not in ("Read", "All") or not isinstance(resource, str):
                raise cosmos(
                    "BadRequest",
                    "A permission needs a mode of Read or All and a resource link.",
                    400,
                )
            row = AzureUserPermission(
                account=caller.account,
                database=database,
                user_id=user.id,
                id=name,
                rid=_new_rid(),
                mode=mode,
                resource=resource.strip("/"),
            )
            try:
                async with session.begin_nested():
                    session.add(row)
                    await session.flush()
            except IntegrityError:
                raise cosmos(
                    "Conflict", "Resource with specified id or name already exists.", 409
                ) from None
            return _json(_permission_body(call, caller, row), 201, rid)
        raise cosmos("MethodNotAllowed", "Permissions take GET or POST.", 405)
    row = await session.get(AzureUserPermission, (caller.account, database, user.id, rest[0]))
    if row is None:
        raise cosmos("NotFound", "Resource Not Found.", 404)
    if len(rest) == 1 and method == "GET":
        return _json(_permission_body(call, caller, row), 200, rid)
    if len(rest) == 1 and method == "DELETE":
        await session.delete(row)
        await session.flush()
        return _json(None, 204, rid)
    raise cosmos("MethodNotAllowed", "A permission takes GET or DELETE.", 405)


def _permission_body(
    call: Call, caller: auth.CosmosCaller, row: AzureUserPermission
) -> dict[str, Any]:
    seconds = auth.seconds_asked(call.request.headers)
    token = auth.issue_resource(
        call.settings, caller.account, row.resource, row.mode, seconds, call.now
    )
    return {
        "id": row.id,
        "_rid": row.rid,
        "_self": f"permissions/{row.rid}/",
        "_etag": f'"{row.rid}"',
        "permissionMode": row.mode,
        "resource": row.resource,
        "_token": token,
    }


async def _offers(call: Call, caller: auth.CosmosCaller, rest: list[str]) -> Response:
    rid = call.request.request_id
    method = call.request.method
    session = call.session
    # The key's database prefix is part of the query, so no offer of another key is read.
    scoped = select(AzureContainer).where(
        AzureContainer.account == caller.account,
        AzureContainer.database.startswith(caller.prefix, autoescape=True),
    )
    if not rest:
        if method != "GET":
            raise cosmos("MethodNotAllowed", "Offers take GET here.", 405)
        rows, headers = await page_rows(
            session, scoped, AzureContainer.offer_rid, lambda row: row.offer_rid, call
        )
        bodies = [_offer_body(row) for row in rows]
        return _json({"_rid": "", "Offers": bodies, "_count": len(bodies)}, 200, rid, headers)
    found = (await session.scalars(scoped.where(AzureContainer.offer_rid == rest[0]))).first()
    if found is None:
        raise cosmos("NotFound", "Resource Not Found.", 404)
    if method == "GET":
        return _json(_offer_body(found), 200, rid)
    if method == "PUT":
        body = _body(call)
        content = body.get("content") if isinstance(body, dict) else None
        found.offer = offer_value(
            content.get("offerThroughput") if isinstance(content, dict) else None
        )
        await session.flush()
        return _json(_offer_body(found), 200, rid)
    raise cosmos("MethodNotAllowed", "An offer takes GET or PUT.", 405)


def _offer_body(row: AzureContainer) -> dict[str, Any]:
    return {
        "id": row.offer_rid,
        "_rid": row.offer_rid,
        "_self": f"offers/{row.offer_rid}/",
        "_etag": f'"{row.offer_rid}"',
        "offerVersion": "V2",
        "offerType": "Invalid",
        "content": {"offerThroughput": row.offer},
        "resource": f"dbs/{row.database}/colls/{row.id}/",
    }
