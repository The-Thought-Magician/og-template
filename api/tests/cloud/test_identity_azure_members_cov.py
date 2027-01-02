"""The members and owners of a Graph group: a list pages by $top and counts with $count, a $filter
keeps only the kinds that have the field, a cast that is not built is refused, and each reference
that cannot be added (not of this server, not one object, an owner that is a group, a group that is
not a security group, a group that is gone) is refused with the reason."""

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.identity import azure_members
from app.cloud.identity.tables_azure import EntraGroup
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    GRAPH,
    app_token,
    call,
    data,
    graph,
    make_app,
    make_user,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture

GROUPS = f"{GRAPH}/v1.0/groups"
OBJECTS = f"{GRAPH}/v1.0/directoryObjects"


async def _token(session: AsyncSession, settings: Settings) -> str:
    app = await make_app(session, settings)
    return app_token(settings, app["id"], app["appId"])


async def _group(
    session: AsyncSession, settings: Settings, token: str, name: str, security: bool = True
) -> str:
    body = {"displayName": name, "mailNickname": name.lower(), "securityEnabled": security}
    response = await graph(session, settings, "POST", "/v1.0/groups", body=body, token=token)
    assert response.status_code == 201
    return data(response)["id"]


async def _add(
    session: AsyncSession,
    settings: Settings,
    token: str,
    group: str,
    ref: str,
    role: str = "members",
) -> None:
    body = {"@odata.id": ref}
    await graph(
        session, settings, "POST", f"/v1.0/groups/{group}/{role}/$ref", body=body, token=token
    )


async def test_a_members_list_pages_by_top_and_counts_with_the_count_flag(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group = await _group(session, settings, token, "Team")
    for name in ("Ann", "Ben", "Cara"):
        user = await make_user(session, settings, name, f"{name.lower()}@example.test")
        await _add(session, settings, token, group, f"{OBJECTS}/{user}")
    page = await graph(
        session,
        settings,
        "GET",
        f"/v1.0/groups/{group}/members",
        query="$top=2&$count=true",
        token=token,
    )
    body = data(page)
    assert len(body["value"]) == 2
    assert body["@odata.count"] == 3
    assert "@odata.nextLink" in body


async def test_a_members_filter_on_a_user_field_leaves_out_the_groups(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group = await _group(session, settings, token, "Team")
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    sub = await _group(session, settings, token, "Sub")
    await _add(session, settings, token, group, f"{OBJECTS}/{ann}")
    await _add(session, settings, token, group, f"{GROUPS}/{sub}")
    query = "$filter=userPrincipalName eq 'ann@example.test'"
    found = await graph(
        session, settings, "GET", f"/v1.0/groups/{group}/members", query=query, token=token
    )
    assert [item["id"] for item in data(found)["value"]] == [ann]


async def test_a_member_cast_that_is_not_built_is_refused_with_501(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group = await _group(session, settings, token, "Team")
    with pytest.raises(Refused) as refused:
        await graph(
            session,
            settings,
            "GET",
            f"/v1.0/groups/{group}/members/microsoft.graph.unknownKind",
            token=token,
        )
    assert refused.value.status == 501


async def test_a_reference_that_is_not_under_this_server_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group = await _group(session, settings, token, "Team")
    with pytest.raises(Refused) as refused:
        await _add(session, settings, token, group, "https://evil.test/v1.0/users/x")
    assert refused.value.status == 400
    assert refused.value.message.startswith("The reference must start with")


async def test_a_reference_with_more_than_one_id_after_the_kind_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group = await _group(session, settings, token, "Team")
    with pytest.raises(Refused) as refused:
        await _add(session, settings, token, group, f"{GRAPH}/v1.0/users/a/b")
    assert refused.value.status == 400
    assert refused.value.message == "The reference must name one object by its id."


async def test_an_owner_must_be_a_user_or_a_service_principal(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group = await _group(session, settings, token, "Team")
    sub = await _group(session, settings, token, "Sub")
    with pytest.raises(Refused) as refused:
        await _add(session, settings, token, group, f"{GROUPS}/{sub}", role="owners")
    assert refused.value.status == 400
    assert refused.value.message == "An owner must be a user or a service principal."


async def test_only_a_security_group_can_be_a_member_of_a_group(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group = await _group(session, settings, token, "Team")
    plain = await _group(session, settings, token, "Plain", security=False)
    with pytest.raises(Refused) as refused:
        await _add(session, settings, token, group, f"{GROUPS}/{plain}")
    assert refused.value.status == 400
    assert refused.value.message == "Only a security group can be a member of a group."


async def test_an_add_to_a_group_that_is_gone_is_a_not_found_not_a_database_error(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group_id = await _group(session, settings, token, "Team")
    user = await make_user(session, settings, "Ann", "ann@example.test")
    group = await session.get(EntraGroup, group_id)
    assert group is not None
    await session.execute(delete(EntraGroup).where(EntraGroup.id == group_id))
    with pytest.raises(Refused) as refused:
        await azure_members.add_member(
            call(session, settings, "POST", "/v1.0/x"), group, "member", "user", user
        )
    assert refused.value.status == 404
    assert refused.value.message == "The group or the object to add does not exist."


async def test_a_route_under_a_group_that_is_not_members_or_owners_is_not_built(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group_id = await _group(session, settings, token, "Team")
    group = await session.get(EntraGroup, group_id)
    assert group is not None
    with pytest.raises(Refused) as refused:
        await azure_members.route(call(session, settings, "GET", "/v1.0/x"), group, ["other"])
    assert refused.value.status == 501


async def test_a_post_to_a_members_path_that_is_not_a_reference_is_not_built(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group = await _group(session, settings, token, "Team")
    with pytest.raises(Refused) as refused:
        await graph(session, settings, "POST", f"/v1.0/groups/{group}/members/other", token=token)
    assert refused.value.status == 501
