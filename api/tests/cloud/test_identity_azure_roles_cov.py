"""The directory roles and role templates of Microsoft Graph, through the server's door: the roles
that are activated are listed; a service principal can hold a role like a person; a member is
named by a directoryObjects address; the templates are read and nothing else is built. Nothing
reaches the network; the tests use the test database.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.identity.tables_azure import EntraRoleMember
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    GRAPH,
    NOW,
    app_token,
    data,
    graph,
    make_app,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture

USER_ADMIN = "fe930be7-5e62-47db-91af-98c3a49a38b1"


async def _owner(session: AsyncSession, settings: Settings) -> str:
    """An application's Graph token, for the calls an application makes."""
    app = await make_app(session, settings)
    return app_token(settings, app["id"], app["appId"])


async def test_activated_roles_are_listed_with_their_template(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _owner(session, settings)
    assert (
        data(await graph(session, settings, "GET", "/v1.0/directoryRoles", token=token))["value"]
        == []
    )
    activated = await graph(
        session,
        settings,
        "POST",
        "/v1.0/directoryRoles",
        body={"roleTemplateId": USER_ADMIN},
        token=token,
    )
    assert activated.status_code == 201
    role = data(activated)
    listed = data(await graph(session, settings, "GET", "/v1.0/directoryRoles", token=token))
    assert [row["id"] for row in listed["value"]] == [role["id"]]
    assert listed["value"][0]["displayName"] == "User Administrator"
    by_template = await graph(
        session,
        settings,
        "GET",
        f"/v1.0/directoryRoles/roleTemplateId={USER_ADMIN}",
        token=token,
    )
    assert data(by_template)["id"] == role["id"]


async def test_a_service_principal_holds_a_role_and_is_listed_as_a_member(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    token = app_token(settings, app["id"], app["appId"])
    role = data(
        await graph(
            session,
            settings,
            "POST",
            "/v1.0/directoryRoles",
            body={"roleTemplateId": USER_ADMIN},
            token=token,
        )
    )
    sp = await graph(
        session,
        settings,
        "POST",
        "/v1.0/servicePrincipals",
        body={"appId": app["appId"]},
        token=token,
    )
    sp_id = data(sp)["id"]
    added = await graph(
        session,
        settings,
        "POST",
        f"/v1.0/directoryRoles/{role['id']}/members/$ref",
        body={"@odata.id": f"{GRAPH}/v1.0/directoryObjects/{sp_id}"},
        token=token,
    )
    assert added.status_code == 204
    members = data(
        await graph(
            session,
            settings,
            "GET",
            f"/v1.0/directoryRoles/{role['id']}/members",
            token=token,
        )
    )
    assert [row["id"] for row in members["value"]] == [sp_id]


async def test_a_role_member_is_named_by_a_directory_object_address(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _owner(session, settings)
    role = data(
        await graph(
            session,
            settings,
            "POST",
            "/v1.0/directoryRoles",
            body={"roleTemplateId": USER_ADMIN},
            token=token,
        )
    )
    with pytest.raises(Refused) as refused:
        await graph(
            session,
            settings,
            "POST",
            f"/v1.0/directoryRoles/{role['id']}/members/$ref",
            body={"@odata.id": "https://graph.microsoft.com/v1.0/users/x"},
            token=token,
        )
    assert refused.value.status == 400
    assert refused.value.message == "The body must give @odata.id as a directoryObjects address."


async def test_the_role_templates_are_read_and_no_other_call_is_built(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _owner(session, settings)
    listed = data(
        await graph(session, settings, "GET", "/v1.0/directoryRoleTemplates", token=token)
    )
    assert USER_ADMIN in [row["id"] for row in listed["value"]]
    with pytest.raises(Refused) as not_built:
        await graph(session, settings, "POST", "/v1.0/directoryRoleTemplates", body={}, token=token)
    assert not_built.value.status == 501
    assert not_built.value.code == "NotImplemented"


async def test_a_member_row_whose_object_is_gone_is_left_out_of_the_list(
    session: AsyncSession, settings: Settings
) -> None:
    """A membership row whose person or service principal no longer exists (a row the delete did
    not clear) is not listed, and the other members are still answered."""
    settings = settings_on(settings)
    token = await _owner(session, settings)
    role = data(
        await graph(
            session,
            settings,
            "POST",
            "/v1.0/directoryRoles",
            body={"roleTemplateId": USER_ADMIN},
            token=token,
        )
    )
    for member_id, kind in (("gone-user", "user"), ("gone-sp", "servicePrincipal")):
        session.add(
            EntraRoleMember(
                role_id=role["id"],
                member_id=member_id,
                kind=kind,
                added_at=NOW,
            )
        )
    await session.flush()
    members = data(
        await graph(
            session,
            settings,
            "GET",
            f"/v1.0/directoryRoles/{role['id']}/members",
            token=token,
        )
    )
    assert members["value"] == []
