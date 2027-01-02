"""The signed-in person's own Graph calls (/me) that the other tests do not reach: an empty change
keeps the name, a person with no password cannot change it, a person's transitive groups are
listed, and a call for a person who is gone is refused."""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import passwords
from app.cloud.call import Refused
from app.cloud.identity import azure_groups, azure_me
from app.cloud.identity.tables_azure import EntraUser
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    PASSWORD,
    call,
    data,
    graph,
    make_app,
    make_user,
    person_token,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture


async def _person(session: AsyncSession, settings: Settings) -> tuple[str, str, str]:
    """A person and the application the token is for; returns (user id, app id, token)."""
    app = await make_app(session, settings)
    user_id = await make_user(session, settings, "Ada", "ada@example.test")
    return user_id, app["appId"], person_token(settings, user_id, app["appId"])


async def test_a_patch_with_no_fields_changes_nothing_and_keeps_the_name(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    user_id, _, token = await _person(session, settings)
    response = await graph(session, settings, "PATCH", "/v1.0/me", body={}, token=token)
    assert response.status_code == 204
    row = await session.get(EntraUser, user_id)
    assert row is not None and row.display_name == "Ada"


async def test_a_person_with_no_password_cannot_change_it(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    user_id, _, token = await _person(session, settings)
    row = await session.get(EntraUser, user_id)
    assert row is not None
    row.password_hash = None
    await session.flush()
    body = {"currentPassword": PASSWORD, "newPassword": "a new test password, long"}
    response = await graph(
        session, settings, "POST", "/v1.0/me/changePassword", body=body, token=token
    )
    assert response.status_code == 400
    assert b"current password is not right" in bytes(response.body)


async def test_the_transitive_groups_of_a_person_are_listed(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    user_id, _, token = await _person(session, settings)
    made = await azure_groups.run(
        call(
            session,
            settings,
            "POST",
            "/v1.0/groups",
            body={"displayName": "Team", "mailNickname": "team", "securityEnabled": True},
        ),
        [],
    )
    group = data(made)["id"]
    ref: dict[str, Any] = {
        "@odata.id": f"https://graph.microsoft.com/v1.0/directoryObjects/{user_id}"
    }
    await azure_groups.run(
        call(session, settings, "POST", "/v1.0/groups", body=ref), [group, "members", "$ref"]
    )
    response = await graph(session, settings, "GET", "/v1.0/me/transitiveMemberOf", token=token)
    assert response.status_code == 200
    assert [item["id"] for item in data(response)["value"]] == [group]


async def test_a_call_for_a_person_who_is_gone_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    with pytest.raises(Refused) as gone:
        await azure_me.run(call(session, settings, "GET", "/v1.0/me"), "no-such-person", [])
    assert gone.value.status == 401


async def test_the_new_password_replaces_the_old_one(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    user_id, _, token = await _person(session, settings)
    body = {"currentPassword": PASSWORD, "newPassword": "a new test password, long"}
    response = await graph(
        session, settings, "POST", "/v1.0/me/changePassword", body=body, token=token
    )
    assert response.status_code == 204
    row = await session.get(EntraUser, user_id)
    assert row is not None and row.password_hash is not None
    assert passwords.verify("a new test password, long", row.password_hash)
    assert not passwords.verify(PASSWORD, row.password_hash)
