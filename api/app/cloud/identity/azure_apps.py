"""Microsoft Graph applications (`/v1.0/applications`): the registrations of this server, their
client secrets (`addPassword`, `removePassword`), their redirect addresses, their extensions, and
the restore of a deleted one.

A secret text is returned once, by addPassword. Only its encrypted form is kept, so the token
address can check a client later. Secrets expire by their own times. Removing an application keeps
it, with its secrets, redirect addresses and extensions, for 30 days, so that restore can bring it
back.
"""

import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from starlette.responses import Response

from app.cloud import auth
from app.cloud.auth import box, server_secret
from app.cloud.call import Call, Refused
from app.cloud.identity import azure_app_parts as parts
from app.cloud.identity import azure_deleted, azure_sp
from app.cloud.identity import azure_odata as odata
from app.cloud.identity.tables_azure import EntraApp, EntraAppSecret, EntraExtensionProperty, new_id
from app.cloud.identity.tables_azure_signin import EntraAppRedirect

AUDIENCES = frozenset(
    {
        "AzureADMyOrg",
        "AzureADMultipleOrgs",
        "AzureADandPersonalMicrosoftAccount",
        "PersonalMicrosoftAccount",
    }
)
# Graph's default life for a new client secret, as this server reads it. Not confirmed from the
# OpenAPI; see the spec's "Not confirmed" list.
SECRET_LIFE = timedelta(days=730)
SECRET_BYTES = 30
CREATE = frozenset({"displayName", "signInAudience", "identifierUris", *parts.REDIRECT_KINDS})
UPDATE = CREATE
ADD_PASSWORD = frozenset({"displayName", "startDateTime", "endDateTime"})
FILTER_FIELDS = frozenset({"displayName", "appId"})
SELECT_FIELDS = frozenset(
    {
        "id",
        "appId",
        "displayName",
        "signInAudience",
        "identifierUris",
        "createdDateTime",
        "passwordCredentials",
        *parts.REDIRECT_KINDS,
    }
)
ORDER_FIELDS = frozenset({"displayName", "createdDateTime"})
COLUMNS = {"displayName": EntraApp.display_name, "appId": EntraApp.app_id}
BAD = odata.BAD_QUERY
NOT_FOUND = "Request_ResourceNotFound"


def _root(call: Call) -> str:
    return f"{auth.public_url(call.settings)}/v1.0"


def _body(call: Call) -> dict[str, Any]:
    try:
        data = json.loads(call.request.body or b"{}")
    except ValueError:
        raise Refused(BAD, "The body is not valid JSON.", 400) from None
    if not isinstance(data, dict):
        raise Refused(BAD, "The body must be a JSON object.", 400)
    # Graph clients send the object's type as an annotation; Graph accepts it, so it is not a field.
    data.pop("@odata.type", None)
    return data


def _only(data: dict[str, Any], allowed: frozenset[str]) -> None:
    for name in data:
        if name not in allowed:
            raise Refused(BAD, f"This server does not set {name}.", 400)


def _text(data: dict[str, Any], name: str, limit: int, required: bool = False) -> str | None:
    value = data.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise Refused(BAD, f"{name} must be text of up to {limit} characters.", 400)
    return value


def _moment(data: dict[str, Any], name: str) -> datetime | None:
    value = _text(data, name, 40)
    if value is None:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Refused(BAD, f"{name} must be a time such as 2030-01-01T00:00:00Z.", 400) from None
    if moment.tzinfo is None:
        raise Refused(BAD, f"{name} must say its time zone, such as Z.", 400)
    return moment.astimezone(UTC)


def _identifier_uris(data: dict[str, Any]) -> list[str] | None:
    if "identifierUris" not in data:
        return None
    uris = data["identifierUris"]
    if not isinstance(uris, list) or len(uris) > 10:
        raise Refused(BAD, "identifierUris must be a list of up to 10 texts.", 400)
    return [_text({"u": uri}, "u", 255, required=True) or "" for uri in uris]


def _audience(data: dict[str, Any]) -> str | None:
    value = _text(data, "signInAudience", 64)
    if value is not None and value not in AUDIENCES:
        raise Refused(BAD, "signInAudience is not one this server knows.", 400)
    return value


def _credential_json(row: EntraAppSecret) -> dict[str, Any]:
    return {
        "keyId": row.key_id,
        "displayName": row.display_name,
        "hint": row.hint,
        "startDateTime": odata.stamp(row.start_at),
        "endDateTime": odata.stamp(row.end_at),
    }


def _app_json(
    app: EntraApp, credentials: list[EntraAppSecret], redirects: dict[str, list[str]]
) -> dict[str, Any]:
    return {
        "@odata.type": "#microsoft.graph.application",
        "id": app.id,
        "appId": app.app_id,
        "displayName": app.display_name,
        "signInAudience": app.sign_in_audience,
        "identifierUris": list(app.identifier_uris),
        "createdDateTime": odata.stamp(app.created_at),
        "passwordCredentials": [_credential_json(row) for row in credentials],
    } | parts.redirect_json(redirects)


def _picked(item: dict[str, Any], select_names: tuple[str, ...] | None) -> dict[str, Any]:
    if select_names is None:
        return item
    return {name: item[name] for name in ("id", *select_names) if name in item}


async def _app(call: Call, app_id: str) -> EntraApp:
    app = await call.session.get(EntraApp, app_id)
    if app is None:
        raise Refused(NOT_FOUND, "The application does not exist.", 404)
    return app


async def _credentials(call: Call, app_ids: list[str]) -> dict[str, list[EntraAppSecret]]:
    if not app_ids:
        return {}
    rows = await call.session.execute(
        select(EntraAppSecret)
        .where(EntraAppSecret.app_object_id.in_(app_ids))
        .order_by(EntraAppSecret.start_at, EntraAppSecret.key_id)
    )
    grouped: dict[str, list[EntraAppSecret]] = {}
    for row in rows.scalars():
        grouped.setdefault(row.app_object_id, []).append(row)
    return grouped


async def json_of(call: Call, apps: list[EntraApp]) -> list[dict[str, Any]]:
    """The Graph objects of some applications, with their secrets and redirect addresses."""
    credentials = await _credentials(call, [app.id for app in apps])
    redirects = await parts.redirects_of(call, apps)
    return [_app_json(app, credentials.get(app.id, []), redirects[app.id]) for app in apps]


async def list_apps(call: Call) -> Response:
    page = odata.read_page(call, FILTER_FIELDS, SELECT_FIELDS, ORDER_FIELDS)
    conditions = [
        COLUMNS[clause.field] == clause.value
        if clause.op == "eq"
        else COLUMNS[clause.field].startswith(clause.value, autoescape=True)
        for clause in page.clauses
    ]
    total = (
        await call.session.execute(select(func.count()).select_from(EntraApp).where(*conditions))
    ).scalar_one()
    order = EntraApp.created_at
    if page.orderby is not None:
        name, descending = page.orderby
        column = EntraApp.display_name if name == "displayName" else EntraApp.created_at
        order = column.desc() if descending else column.asc()
    rows = await call.session.execute(
        select(EntraApp)
        .where(*conditions)
        .order_by(order, EntraApp.id)
        .offset(page.skip)
        .limit(page.top)
    )
    apps = list(rows.scalars())
    items = [_picked(item, page.select) for item in await json_of(call, apps)]
    data: dict[str, Any] = {
        "@odata.context": f"{_root(call)}/$metadata#applications",
        "value": items,
    }
    if page.count:
        data["@odata.count"] = total
    data |= odata.next_link(call, f"{_root(call)}/applications", page, total)
    return odata.json_response(200, data, call.request.request_id)


async def create_app(call: Call) -> Response:
    data = _body(call)
    _only(data, CREATE)
    app = EntraApp(
        id=new_id(),
        app_id=str(uuid.uuid4()),
        display_name=_text(data, "displayName", 256, required=True) or "",
        sign_in_audience=_audience(data) or "AzureADMyOrg",
        identifier_uris=_identifier_uris(data) or [],
        created_at=call.now,
    )
    call.session.add(app)
    await call.session.flush()
    await parts.store_redirects(call, app.id, parts.redirect_input(data))
    body = (await json_of(call, [app]))[0]
    return odata.json_response(201, body, call.request.request_id)


async def get_app(call: Call, app_id: str) -> Response:
    app = await _app(call, app_id)
    body = (await json_of(call, [app]))[0]
    return odata.json_response(200, body, call.request.request_id)


async def update_app(call: Call, app_id: str) -> Response:
    data = _body(call)
    _only(data, UPDATE)
    app = await _app(call, app_id)
    if (name := _text(data, "displayName", 256)) is not None:
        app.display_name = name
    if (audience := _audience(data)) is not None:
        app.sign_in_audience = audience
    if (uris := _identifier_uris(data)) is not None:
        app.identifier_uris = uris
    await parts.store_redirects(call, app.id, parts.redirect_input(data))
    return odata.no_content(call.request.request_id)


async def _rows_of(call: Call, model: Any, app_object_id: str) -> list[Any]:
    rows = await call.session.execute(select(model).where(model.app_object_id == app_object_id))
    return list(rows.scalars())


async def delete_app(call: Call, app_id: str) -> Response:
    """Deletes the application into the deleted items, with its secrets, addresses and extensions.
    Its service principal is removed for good; Graph does not restore it with the application."""
    app = await _app(call, app_id)
    children = {
        "secrets": await _rows_of(call, EntraAppSecret, app.id),
        "redirects": await _rows_of(call, EntraAppRedirect, app.id),
        "extensions": await _rows_of(call, EntraExtensionProperty, app.id),
    }
    await azure_deleted.keep(call, "applications", app, children)
    await azure_sp.remove_for_app(call, app.app_id)
    await call.session.delete(app)
    return odata.no_content(call.request.request_id)


async def restore_app(call: Call, app_id: str) -> Response:
    row = await azure_deleted.restore(call, app_id, "applications")
    body = (await json_of(call, [row]))[0]
    return odata.json_response(200, body, call.request.request_id)


async def add_password(call: Call, app_id: str) -> Response:
    data = _body(call)
    if not isinstance(data.get("passwordCredential"), dict):
        raise Refused(BAD, "Send the passwordCredential object.", 400)
    cred = data["passwordCredential"]
    _only(cred, ADD_PASSWORD)
    app = await _app(call, app_id)
    start = _moment(cred, "startDateTime") or call.now
    end = _moment(cred, "endDateTime") or start + SECRET_LIFE
    if end <= start:
        raise Refused(BAD, "endDateTime must be after startDateTime.", 400)
    text = secrets.token_urlsafe(SECRET_BYTES)
    row = EntraAppSecret(
        key_id=str(uuid.uuid4()),
        app_object_id=app.id,
        display_name=_text(cred, "displayName", 256) or "",
        hint=text[-3:],  # not confirmed from the OpenAPI; see the spec
        start_at=start,
        end_at=end,
        secret=box(server_secret(call.settings)).encrypt(text.encode()),
    )
    call.session.add(row)
    await call.session.flush()
    body = _credential_json(row) | {"secretText": text}
    return odata.json_response(200, body, call.request.request_id)


async def remove_password(call: Call, app_id: str) -> Response:
    data = _body(call)
    _only(data, frozenset({"keyId"}))
    key_id = _text(data, "keyId", 64, required=True) or ""
    app = await _app(call, app_id)
    row = await call.session.get(EntraAppSecret, key_id)
    if row is None or row.app_object_id != app.id:
        raise Refused(NOT_FOUND, "The client secret does not exist on this application.", 404)
    await call.session.delete(row)
    return odata.no_content(call.request.request_id)


async def run(call: Call, parts_of_path: list[str]) -> Response:
    """Answers the calls under /applications. `parts_of_path` is the path after it, already
    unquoted."""
    match (call.request.method, parts_of_path):
        case ("GET", []):
            return await list_apps(call)
        case ("POST", []):
            return await create_app(call)
        case ("GET", [app_id]):
            return await get_app(call, app_id)
        case ("PATCH", [app_id]):
            return await update_app(call, app_id)
        case ("DELETE", [app_id]):
            return await delete_app(call, app_id)
        case ("POST", [app_id, "addPassword"]):
            return await add_password(call, app_id)
        case ("POST", [app_id, "removePassword"]):
            return await remove_password(call, app_id)
        case ("POST", [app_id, "restore"]):
            return await restore_app(call, app_id)
        case ("GET", [app_id, "extensionProperties"]):
            app = await _app(call, app_id)
            items = await parts.list_extensions(call, app)
            return odata.json_response(200, {"value": items}, call.request.request_id)
        case ("POST", [app_id, "extensionProperties"]):
            app = await _app(call, app_id)
            item = await parts.create_extension(call, app, _body(call))
            return odata.json_response(201, item, call.request.request_id)
        case ("DELETE", [app_id, "extensionProperties", extension_id]):
            await parts.delete_extension(call, await _app(call, app_id), extension_id)
            return odata.no_content(call.request.request_id)
    raise Refused("NotImplemented", "This applications call is not built on this server.", 501)
