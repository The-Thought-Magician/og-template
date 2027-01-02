"""The parts of an application that sit beside its row: the redirect addresses of `web`, `spa` and
`publicClient`, and the directory extensions (`extensionProperties`).

A sign-in accepts only a redirect address the application registered, exactly, so the addresses are
kept in their own table and read by azure_login. An extension is a named slot on the directory: its
full name is `extension_<client id without dashes>_<name>`, as Graph names it.
"""

import re
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.cloud.call import Call, Refused
from app.cloud.identity.azure_lists import BAD, NOT_FOUND
from app.cloud.identity.tables_azure import EntraApp, EntraExtensionProperty, new_id
from app.cloud.identity.tables_azure_signin import EntraAppRedirect

REDIRECT_KINDS = ("web", "spa", "publicClient")
MAX_REDIRECTS = 100  # addresses per kind; this server's own limit
MAX_URI = 256
DATA_TYPES = frozenset({"Binary", "Boolean", "DateTime", "Integer", "LargeInteger", "String"})
TARGETS = frozenset(
    {"User", "Group", "AdministrativeUnit", "Application", "Device", "Organization"}
)
EXTENSION_NAME = re.compile(
    r"[A-Za-z0-9]{1,32}"
)  # the short name, as Graph takes it; the length is not confirmed


def redirect_input(data: dict[str, Any]) -> dict[str, list[str]]:
    """The redirect addresses a create or update body sets, by kind. Only `redirectUris` is set
    here;
    any other property of web, spa or publicClient is refused, not ignored."""
    found: dict[str, list[str]] = {}
    for kind in REDIRECT_KINDS:
        if kind not in data:
            continue
        section = data[kind]
        if not isinstance(section, dict):
            raise Refused(BAD, f"{kind} must be an object.", 400)
        for name in section:
            if name != "redirectUris":
                raise Refused(BAD, f"This server does not set {kind}.{name}.", 400)
        uris = section.get("redirectUris", [])
        if not isinstance(uris, list) or len(uris) > MAX_REDIRECTS:
            raise Refused(
                BAD, f"{kind}.redirectUris must be a list of up to {MAX_REDIRECTS} addresses.", 400
            )
        found[kind] = list(dict.fromkeys(_uri(uri) for uri in uris))
    return found


def _uri(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_URI:
        raise Refused(BAD, f"A redirect address is text of up to {MAX_URI} characters.", 400)
    if not urlsplit(value).scheme or "#" in value or " " in value:
        raise Refused(
            BAD, "A redirect address needs a scheme, and it cannot hold a fragment or a space.", 400
        )
    return value


async def store_redirects(call: Call, app_object_id: str, found: dict[str, list[str]]) -> None:
    """Replaces the addresses of each kind that the body sets; the other kinds stay as they are."""
    for kind, uris in found.items():
        await call.session.execute(
            delete(EntraAppRedirect).where(
                EntraAppRedirect.app_object_id == app_object_id, EntraAppRedirect.kind == kind
            )
        )
        for uri in uris:
            call.session.add(EntraAppRedirect(app_object_id=app_object_id, kind=kind, uri=uri))
    await call.session.flush()


async def redirects_of(call: Call, apps: list[EntraApp]) -> dict[str, dict[str, list[str]]]:
    """The addresses of each application, by kind. Every kind is present, empty when nothing is
    set."""
    out = {app.id: {kind: [] for kind in REDIRECT_KINDS} for app in apps}
    if not apps:
        return out
    rows = await call.session.execute(
        select(EntraAppRedirect)
        .where(EntraAppRedirect.app_object_id.in_([app.id for app in apps]))
        .order_by(EntraAppRedirect.uri)
    )
    for row in rows.scalars():
        out[row.app_object_id][row.kind].append(row.uri)
    return out


def redirect_json(found: dict[str, list[str]]) -> dict[str, Any]:
    """The `web`, `spa` and `publicClient` objects of an application, as Graph writes them."""
    return {kind: {"redirectUris": list(found.get(kind, []))} for kind in REDIRECT_KINDS}


def extension_name(app: EntraApp, name: str) -> str:
    return f"extension_{app.app_id.replace('-', '')}_{name}"


def extension_input(data: dict[str, Any]) -> tuple[str, str, bool, list[str]]:
    name = data.get("name")
    if not isinstance(name, str) or not EXTENSION_NAME.fullmatch(name):
        raise Refused(BAD, "name must be letters and digits, up to 32 characters.", 400)
    data_type = data.get("dataType")
    if data_type not in DATA_TYPES:
        raise Refused(BAD, f"dataType must be one of {', '.join(sorted(DATA_TYPES))}.", 400)
    multi = data.get("isMultiValued", False)
    if not isinstance(multi, bool):
        raise Refused(BAD, "isMultiValued must be true or false.", 400)
    targets = data.get("targetObjects")
    if not isinstance(targets, list) or not targets or any(item not in TARGETS for item in targets):
        raise Refused(BAD, f"targetObjects must be a list of {', '.join(sorted(TARGETS))}.", 400)
    return name, data_type, multi, list(dict.fromkeys(targets))


def extension_json(app: EntraApp, row: EntraExtensionProperty) -> dict[str, Any]:
    return {
        "@odata.type": "#microsoft.graph.extensionProperty",
        "id": row.id,
        "deletedDateTime": None,
        "appDisplayName": app.display_name,
        "dataType": row.data_type,
        "isMultiValued": row.is_multi_valued,
        "isSyncedFromOnPremises": False,
        "name": row.name,
        "targetObjects": list(row.target_objects),
    }


async def create_extension(call: Call, app: EntraApp, data: dict[str, Any]) -> dict[str, Any]:
    name, data_type, multi, targets = extension_input(data)
    row = EntraExtensionProperty(
        id=new_id(),
        app_object_id=app.id,
        name=extension_name(app, name),
        data_type=data_type,
        is_multi_valued=multi,
        target_objects=targets,
        created_at=call.now,
    )
    call.session.add(row)
    try:
        await call.session.flush()
    except IntegrityError:
        raise Refused(
            BAD, "An extension with this name already exists on the application.", 400
        ) from None
    return extension_json(app, row)


async def list_extensions(call: Call, app: EntraApp) -> list[dict[str, Any]]:
    rows = await call.session.execute(
        select(EntraExtensionProperty)
        .where(EntraExtensionProperty.app_object_id == app.id)
        .order_by(EntraExtensionProperty.created_at, EntraExtensionProperty.id)
    )
    return [extension_json(app, row) for row in rows.scalars()]


async def delete_extension(call: Call, app: EntraApp, extension_id: str) -> None:
    row = await call.session.get(EntraExtensionProperty, extension_id)
    if row is None or row.app_object_id != app.id:
        raise Refused(NOT_FOUND, "The extension property does not exist on this application.", 404)
    await call.session.delete(row)
