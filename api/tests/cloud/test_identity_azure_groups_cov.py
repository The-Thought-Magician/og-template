"""The Graph groups calls that the other tests do not reach: a group is read by id and in a list,
the list can be counted with ConsistencyLevel eventual, a PATCH changes the name and the nickname,
and a group's memberships are read up and checked against a list of ids."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    app_token,
    data,
    graph,
    make_app,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture

GRAPH_OBJECTS = "https://graph.microsoft.com/v1.0/directoryObjects"
GRAPH_GROUPS = "https://graph.microsoft.com/v1.0/groups"


async def _token(session: AsyncSession, settings: Settings) -> str:
    app = await make_app(session, settings)
    return app_token(settings, app["id"], app["appId"])


async def _group(session: AsyncSession, settings: Settings, token: str, name: str) -> str:
    body = {"displayName": name, "mailNickname": name.lower(), "securityEnabled": True}
    response = await graph(session, settings, "POST", "/v1.0/groups", body=body, token=token)
    assert response.status_code == 201
    return data(response)["id"]


async def _add_member(
    session: AsyncSession, settings: Settings, token: str, group: str, member: str
) -> None:
    ref: dict[str, Any] = {"@odata.id": f"{GRAPH_GROUPS}/{member}"}
    response = await graph(
        session, settings, "POST", f"/v1.0/groups/{group}/members/$ref", body=ref, token=token
    )
    assert response.status_code == 204


async def test_a_patch_changes_the_name_and_the_nickname_of_a_group(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    group = await _group(session, settings, token, "Team")
    patch = {"displayName": "Crew", "mailNickname": "crew"}
    response = await graph(
        session, settings, "PATCH", f"/v1.0/groups/{group}", body=patch, token=token
    )
    assert response.status_code == 204
    read = await graph(session, settings, "GET", f"/v1.0/groups/{group}", token=token)
    assert data(read)["displayName"] == "Crew"
    assert data(read)["mailNickname"] == "crew"


async def test_the_group_list_lists_every_group_and_its_count_needs_eventual_consistency(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    first = await _group(session, settings, token, "Alpha")
    second = await _group(session, settings, token, "Beta")
    listed = await graph(session, settings, "GET", "/v1.0/groups", token=token)
    assert sorted(item["id"] for item in data(listed)["value"]) == sorted([first, second])
    eventual = {"consistencylevel": "eventual"}
    counted = await graph(
        session, settings, "GET", "/v1.0/groups/$count", token=token, headers=eventual
    )
    assert counted.status_code == 200
    assert bytes(counted.body) == b"2"


async def test_the_groups_a_group_is_in_are_listed_directly_and_transitively(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    parent = await _group(session, settings, token, "Parent")
    child = await _group(session, settings, token, "Child")
    await _add_member(session, settings, token, parent, child)
    direct = await graph(session, settings, "GET", f"/v1.0/groups/{child}/memberOf", token=token)
    assert [item["id"] for item in data(direct)["value"]] == [parent]
    nested = await graph(
        session, settings, "GET", f"/v1.0/groups/{child}/transitiveMemberOf", token=token
    )
    assert [item["id"] for item in data(nested)["value"]] == [parent]


async def test_a_membership_check_answers_only_the_groups_the_object_is_in(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    parent = await _group(session, settings, token, "Parent")
    child = await _group(session, settings, token, "Child")
    other = await _group(session, settings, token, "Other")
    await _add_member(session, settings, token, parent, child)
    body = {"groupIds": [parent, other]}
    checked = await graph(
        session, settings, "POST", f"/v1.0/groups/{child}/checkMemberGroups", body=body, token=token
    )
    assert checked.status_code == 200
    assert data(checked)["value"] == [parent]
