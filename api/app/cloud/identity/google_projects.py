"""Projects of Identity Platform on our server, and who may use them.

The app's client names its project by the API key in `?key=`. An admin names it in the path, and
its Google key, from `--identity PREFIX` in the keys step, may use only the projects whose names
begin with that prefix. A project exists once `initializeAuth` has been called for it.
"""

import secrets
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.identity.google_routes import Route
from app.cloud.identity.tables_google import CloudIdentityProject
from app.models import CloudKey

# A key of the Identity Platform's web shape: the prefix and 35 more characters.
API_KEY_PREFIX = "AIza"
API_KEY_TAIL = 35


@dataclass(frozen=True)
class Ctx:
    """What a handler gets besides the call: its route, the body, the query and the project."""

    route: Route
    body: dict[str, Any]
    query: dict[str, str]
    # None for the calls that have no project yet (initializeAuth does, and the certificates).
    project: CloudIdentityProject | None
    raw: bytes


def new_api_key() -> str:
    return API_KEY_PREFIX + secrets.token_urlsafe(API_KEY_TAIL)[:API_KEY_TAIL]


async def by_api_key(session: AsyncSession, key: str | None) -> CloudIdentityProject:
    if not key:
        raise Refused("API_KEY_NOT_VALID", "Send the project's API key as ?key=.", 400)
    row = (
        await session.execute(
            select(CloudIdentityProject).where(CloudIdentityProject.api_key == key)
        )
    ).scalar_one_or_none()
    if row is None:
        raise Refused("API_KEY_NOT_VALID", "The API key is not valid for any project here.", 400)
    return row


async def admin_key(call: Call) -> CloudKey:
    """The Google key of the admin call. Raises Refused when the token is not ours or not a Google
    key; google_caller checks both, so the key it names is read back here."""
    caller = await auth.google_caller(call, api="identitytoolkit")
    key = await call.session.get(CloudKey, caller.key_id)
    assert key is not None
    return key


def may_use(key: CloudKey, project: str) -> bool:
    """Whether the key's prefix covers the project. A key with no prefix covers none; an empty
    prefix covers every project, as for the other clouds' names."""
    prefix = key.identity_prefix
    return prefix is not None and project.startswith(prefix)


def check_project(key: CloudKey, project: str) -> None:
    if not may_use(key, project):
        raise Refused("PERMISSION_DENIED", "This key may not use that project.", 403)


async def admin_project(call: Call, route: Route) -> CloudIdentityProject:
    """The project of an admin call. It must be set up, and the key must cover it."""
    key = await admin_key(call)
    project = route.project or ""
    check_project(key, project)
    row = await call.session.get(CloudIdentityProject, project)
    if row is None:
        raise Refused(
            "CONFIGURATION_NOT_FOUND",
            "Identity Platform is not set up for this project: call initializeAuth first.",
            400,
        )
    return row
