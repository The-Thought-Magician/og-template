"""Tests of the Graph calls a signed-in person makes (/me), the deleted items of the directory
(typed lists,
permanent delete) and the directory roles (activation, members, templates).

They go through the dispatcher in app/cloud/identity/azure.py with a bearer token, as a request
does, and
run against the test database. Nothing reaches the network; the tokens are made here with our own
key.
"""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from starlette.responses import Response

from app.auth import passwords
from app.cloud import auth, tokens
from app.cloud.call import Call, Refused, Request
from app.cloud.identity import azure, azure_apps, azure_groups, azure_users
from app.cloud.identity.tables_azure import EntraRoleMember, EntraUser
from app.config import Settings

NOW = datetime(2030, 1, 1, tzinfo=UTC)
TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
GRAPH = "https://graph.microsoft.com"
USER_ADMIN = "fe930be7-5e62-47db-91af-98c3a49a38b1"
PASSWORD = "a test password, long enough"


def _settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "cloud_secret": SecretStr("a long test secret for the identity calls"),
            "cloud_public_url": "https://cloud.test",
            "identity_azure_enabled": True,
        }
    )


def _call(
    session: AsyncSession,
    settings: Settings,
    method: str,
    path: str,
    body: object = None,
    query: str = "",
    token: str | None = None,
) -> Call:
    head = {"content-type": "application/json", "host": "cloud.test"}
    if token is not None:
        head["authorization"] = f"Bearer {token}"
    payload = json.dumps(body).encode() if body is not None else b""
    request = Request(method, path, query, head, payload, "req-test")
    return Call(request=request, session=session, settings=settings, now=NOW)


async def _door(
    session: AsyncSession, settings: Settings, method: str, path: str, **kwargs: Any
) -> Response:
    """One call through the dispatcher, as a request reaches it."""
    return await azure.answer(_call(session, settings, method, path, **kwargs))


def _data(response: Response) -> dict:
    return json.loads(bytes(response.body))


def _token(settings: Settings, claims: dict) -> str:
    base = {"aud": f"{GRAPH}", "tid": auth.azure_tenant(settings)}
    return tokens.issue(auth.server_secret(settings), "azure", base | claims, NOW)


@pytest.fixture
async def session(tables: None) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.connect() as connection:
        trans = await connection.begin()
        yield AsyncSession(bind=connection, expire_on_commit=False)
        await trans.rollback()
    await engine.dispose()


async def _app(session: AsyncSession, settings: Settings) -> tuple[str, str]:
    """An application of this tenant; returns (object id, client id)."""
    call = _call(session, settings, "POST", "/v1.0/applications", {"displayName": "Reports"})
    data = _data(await azure_apps.run(call, []))
    return data["id"], data["appId"]


async def _user(session: AsyncSession, settings: Settings, name: str) -> str:
    call = _call(
        session,
        settings,
        "POST",
        "/v1.0/users",
        {
            "accountEnabled": True,
            "displayName": name,
            "mailNickname": name.lower(),
            "userPrincipalName": f"{name.lower()}@example.com",
            "passwordProfile": {"password": PASSWORD},
        },
    )
    return _data(await azure_users.run(call, []))["id"]


async def _person_token(
    session: AsyncSession, settings: Settings, user_id: str, app_id: str
) -> str:
    return _token(
        settings,
        {
            "sub": user_id,
            "oid": user_id,
            "appid": app_id,
            "scp": "User.Read",
            "upn": "p@example.com",
        },
    )


async def _app_token(settings: Settings, app_object_id: str, app_id: str) -> str:
    return _token(settings, {"oid": app_object_id, "appid": app_id})


# The person's own calls.


async def test_a_person_reads_and_changes_their_own_name(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    user_id = await _user(session, settings, "Ada")
    token = await _person_token(session, settings, user_id, app_id)
    got = _data(await _door(session, settings, "GET", "/v1.0/me", token=token))
    assert got["id"] == user_id and got["userPrincipalName"] == "ada@example.com"
    patched = await _door(
        session, settings, "PATCH", "/v1.0/me", body={"displayName": "Ada L"}, token=token
    )
    assert patched.status_code == 204
    named = await session.get(EntraUser, user_id)
    assert named is not None
    assert named.display_name == "Ada L"


async def test_me_refuses_a_field_it_does_not_change(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    user_id = await _user(session, settings, "Bea")
    token = await _person_token(session, settings, user_id, app_id)
    with pytest.raises(Refused) as refused:
        await _door(
            session, settings, "PATCH", "/v1.0/me", body={"accountEnabled": False}, token=token
        )
    assert refused.value.status == 400
    with pytest.raises(Refused) as bad_name:
        await _door(session, settings, "PATCH", "/v1.0/me", body={"displayName": "  "}, token=token)
    assert bad_name.value.status == 400


async def test_me_needs_a_person_not_an_application(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    token = await _app_token(settings, app_oid, app_id)
    with pytest.raises(Refused) as refused:
        await _door(session, settings, "GET", "/v1.0/me", token=token)
    assert refused.value.status == 400


async def test_a_person_can_call_me_only(session: AsyncSession, settings: Settings) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    user_id = await _user(session, settings, "Cy")
    token = await _person_token(session, settings, user_id, app_id)
    with pytest.raises(Refused) as users:
        await _door(session, settings, "GET", "/v1.0/users", token=token)
    assert users.value.status == 403
    with pytest.raises(Refused) as roles:
        await _door(session, settings, "GET", "/v1.0/directoryRoles", token=token)
    assert roles.value.status == 403


async def test_a_disabled_person_loses_the_token(session: AsyncSession, settings: Settings) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    user_id = await _user(session, settings, "Dan")
    token = await _person_token(session, settings, user_id, app_id)
    row = await session.get(EntraUser, user_id)
    assert row is not None
    row.account_enabled = False
    await session.flush()
    with pytest.raises(Refused) as disabled:
        await _door(session, settings, "GET", "/v1.0/me", token=token)
    assert disabled.value.status == 401


async def test_a_token_stops_when_its_application_is_gone(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    user_id = await _user(session, settings, "Eli")
    token = await _person_token(session, settings, user_id, "no-such-client")
    with pytest.raises(Refused) as gone:
        await _door(session, settings, "GET", "/v1.0/me", token=token)
    assert gone.value.status == 401


async def test_the_password_changes_with_the_right_current_one(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    user_id = await _user(session, settings, "Fay")
    token = await _person_token(session, settings, user_id, app_id)
    body = {"currentPassword": PASSWORD, "newPassword": "a new test password, long"}
    assert (
        await _door(session, settings, "POST", "/v1.0/me/changePassword", body=body, token=token)
    ).status_code == 204
    row = await session.get(EntraUser, user_id)
    assert row is not None and row.password_hash is not None
    assert await asyncio.to_thread(passwords.verify, "a new test password, long", row.password_hash)


async def test_a_wrong_current_password_is_answered_and_counted(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    user_id = await _user(session, settings, "Gus")
    token = await _person_token(session, settings, user_id, app_id)
    body = {"currentPassword": "not the password", "newPassword": "a new test password, long"}
    wrong = await _door(
        session, settings, "POST", "/v1.0/me/changePassword", body=body, token=token
    )
    assert wrong.status_code == 400  # an answer, not a raise, so the count is kept
    unchanged = await session.get(EntraUser, user_id)
    assert unchanged is not None and unchanged.password_hash is not None
    assert await asyncio.to_thread(passwords.verify, PASSWORD, unchanged.password_hash)
    last = wrong
    for _ in range(6):
        last = await _door(
            session, settings, "POST", "/v1.0/me/changePassword", body=body, token=token
        )
    assert last.status_code == 403  # after the tries allowed, the person is locked


async def test_change_password_refuses_a_missing_field(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    user_id = await _user(session, settings, "Hal")
    token = await _person_token(session, settings, user_id, app_id)
    with pytest.raises(Refused) as missing:
        await _door(
            session,
            settings,
            "POST",
            "/v1.0/me/changePassword",
            body={"newPassword": "x"},
            token=token,
        )
    assert missing.value.status == 400


async def test_me_member_of_lists_the_groups_of_the_person(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    user_id = await _user(session, settings, "Ida")
    group = _data(
        await azure_groups.run(
            _call(
                session,
                settings,
                "POST",
                "/v1.0/groups",
                {"displayName": "Team", "mailNickname": "team", "securityEnabled": True},
            ),
            [],
        )
    )["id"]
    ref = {"@odata.id": f"{GRAPH}/v1.0/directoryObjects/{user_id}"}
    await azure_groups.run(
        _call(session, settings, "POST", "/v1.0/groups", ref), [group, "members", "$ref"]
    )
    token = await _person_token(session, settings, user_id, app_id)
    listed = _data(await _door(session, settings, "GET", "/v1.0/me/memberOf", token=token))
    assert [item["id"] for item in listed["value"]] == [group]
    found = _data(
        await _door(session, settings, "POST", "/v1.0/me/getMemberGroups", body={}, token=token)
    )
    assert found["value"] == [group]
    with pytest.raises(Refused) as not_built:
        await _door(session, settings, "GET", "/v1.0/me/ownedObjects", token=token)
    assert not_built.value.status == 501


# Deleted items.


async def test_a_deleted_user_is_listed_by_type_and_purged(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    user_id = await _user(session, settings, "Jo")
    token = await _app_token(settings, app_oid, app_id)
    await _door(session, settings, "DELETE", f"/v1.0/users/{user_id}", token=token)
    listed = _data(
        await _door(
            session,
            settings,
            "GET",
            "/v1.0/directory/deletedItems/microsoft.graph.user",
            token=token,
        )
    )
    assert [item["id"] for item in listed["value"]] == [user_id]
    assert listed["value"][0]["userPrincipalName"] == "jo@example.com"
    top = _data(
        await _door(
            session,
            settings,
            "GET",
            "/v1.0/directory/deletedItems/microsoft.graph.user",
            query="$top=1",
            token=token,
        )
    )
    assert len(top["value"]) == 1
    assert (
        await _door(
            session, settings, "DELETE", f"/v1.0/directory/deletedItems/{user_id}", token=token
        )
    ).status_code == 204
    empty = _data(
        await _door(
            session,
            settings,
            "GET",
            "/v1.0/directory/deletedItems/microsoft.graph.user",
            token=token,
        )
    )
    assert empty["value"] == []
    with pytest.raises(Refused) as gone:
        await _door(
            session,
            settings,
            "POST",
            f"/v1.0/directory/deletedItems/{user_id}/restore",
            token=token,
        )
    assert gone.value.status == 404


async def test_the_deleted_list_needs_a_known_type_and_known_options(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    token = await _app_token(settings, app_oid, app_id)
    refusals = [
        ("/v1.0/directory/deletedItems", "", 400),
        ("/v1.0/directory/deletedItems/microsoft.graph.device", "", 400),
        ("/v1.0/directory/deletedItems/microsoft.graph.user", "$filter=displayName eq 'x'", 400),
        ("/v1.0/directory/deletedItems/microsoft.graph.user", "$top=0", 400),
        ("/v1.0/directory/deletedItems/microsoft.graph.user", "$orderby=mail asc", 400),
        ("/v1.0/directory/deletedItems/microsoft.graph.group", "$orderby=userPrincipalName", 400),
    ]
    for path, query, status in refusals:
        with pytest.raises(Refused) as refused:
            await _door(session, settings, "GET", path, query=query, token=token)
        assert refused.value.status == status, path


async def test_a_deleted_item_is_not_read_one_by_one(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    token = await _app_token(settings, app_oid, app_id)
    with pytest.raises(Refused) as one:
        await _door(session, settings, "GET", "/v1.0/directory/deletedItems/abc", token=token)
    assert one.value.status == 501


# Directory roles.


async def test_templates_are_listed_and_one_is_read(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    token = await _app_token(settings, app_oid, app_id)
    listed = _data(
        await _door(session, settings, "GET", "/v1.0/directoryRoleTemplates", token=token)
    )
    assert USER_ADMIN in [item["id"] for item in listed["value"]]
    one = _data(
        await _door(
            session, settings, "GET", f"/v1.0/directoryRoleTemplates/{USER_ADMIN}", token=token
        )
    )
    assert one["displayName"] == "User Administrator"
    with pytest.raises(Refused) as missing:
        await _door(session, settings, "GET", "/v1.0/directoryRoleTemplates/no-such", token=token)
    assert missing.value.status == 404


async def test_a_role_is_activated_once_and_holds_a_user(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    token = await _app_token(settings, app_oid, app_id)
    made = await _door(
        session,
        settings,
        "POST",
        "/v1.0/directoryRoles",
        body={"roleTemplateId": USER_ADMIN},
        token=token,
    )
    assert made.status_code == 201
    role_id = _data(made)["id"]
    with pytest.raises(Refused) as again:
        await _door(
            session,
            settings,
            "POST",
            "/v1.0/directoryRoles",
            body={"roleTemplateId": USER_ADMIN},
            token=token,
        )
    assert again.value.status == 400
    with pytest.raises(Refused) as unknown:
        await _door(
            session,
            settings,
            "POST",
            "/v1.0/directoryRoles",
            body={"roleTemplateId": "nope"},
            token=token,
        )
    assert unknown.value.status == 400
    user_id = await _user(session, settings, "Kim")
    ref = {"@odata.id": f"{GRAPH}/v1.0/directoryObjects/{user_id}"}
    added = await _door(
        session,
        settings,
        "POST",
        f"/v1.0/directoryRoles/{role_id}/members/$ref",
        body=ref,
        token=token,
    )
    assert added.status_code == 204
    with pytest.raises(Refused) as twice:
        await _door(
            session,
            settings,
            "POST",
            f"/v1.0/directoryRoles/{role_id}/members/$ref",
            body=ref,
            token=token,
        )
    assert twice.value.status == 400
    members = _data(
        await _door(
            session, settings, "GET", f"/v1.0/directoryRoles/{role_id}/members", token=token
        )
    )
    assert [item["id"] for item in members["value"]] == [user_id]
    by_template = _data(
        await _door(
            session,
            settings,
            "GET",
            f"/v1.0/directoryRoles/roleTemplateId={USER_ADMIN}",
            token=token,
        )
    )
    assert by_template["id"] == role_id


async def test_a_group_cannot_hold_a_role_and_a_removed_member_is_gone(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    token = await _app_token(settings, app_oid, app_id)
    made = await _door(
        session,
        settings,
        "POST",
        "/v1.0/directoryRoles",
        body={"roleTemplateId": USER_ADMIN},
        token=token,
    )
    role_id = _data(made)["id"]
    group = _data(
        await azure_groups.run(
            _call(
                session,
                settings,
                "POST",
                "/v1.0/groups",
                {"displayName": "Ops", "mailNickname": "ops", "securityEnabled": True},
            ),
            [],
        )
    )["id"]
    with pytest.raises(Refused) as no_group:
        await _door(
            session,
            settings,
            "POST",
            f"/v1.0/directoryRoles/{role_id}/members/$ref",
            body={"@odata.id": f"{GRAPH}/v1.0/directoryObjects/{group}"},
            token=token,
        )
    assert no_group.value.status == 400
    user_id = await _user(session, settings, "Lee")
    await _door(
        session,
        settings,
        "POST",
        f"/v1.0/directoryRoles/{role_id}/members/$ref",
        body={"@odata.id": f"{GRAPH}/v1.0/directoryObjects/{user_id}"},
        token=token,
    )
    removed = await _door(
        session,
        settings,
        "DELETE",
        f"/v1.0/directoryRoles/{role_id}/members/{user_id}/$ref",
        token=token,
    )
    assert removed.status_code == 204
    with pytest.raises(Refused) as not_member:
        await _door(
            session,
            settings,
            "DELETE",
            f"/v1.0/directoryRoles/{role_id}/members/{user_id}/$ref",
            token=token,
        )
    assert not_member.value.status == 404


async def test_deleting_a_user_takes_the_role_with_it(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    token = await _app_token(settings, app_oid, app_id)
    role_id = _data(
        await _door(
            session,
            settings,
            "POST",
            "/v1.0/directoryRoles",
            body={"roleTemplateId": USER_ADMIN},
            token=token,
        )
    )["id"]
    user_id = await _user(session, settings, "Max")
    await _door(
        session,
        settings,
        "POST",
        f"/v1.0/directoryRoles/{role_id}/members/$ref",
        body={"@odata.id": f"{GRAPH}/v1.0/directoryObjects/{user_id}"},
        token=token,
    )
    await _door(session, settings, "DELETE", f"/v1.0/users/{user_id}", token=token)
    assert await session.get(EntraRoleMember, (role_id, user_id)) is None


async def test_role_lists_refuse_query_options_and_unknown_calls(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    app_oid, app_id = await _app(session, settings)
    token = await _app_token(settings, app_oid, app_id)
    with pytest.raises(Refused) as query:
        await _door(
            session, settings, "GET", "/v1.0/directoryRoles", query="$filter=x", token=token
        )
    assert query.value.status == 400
    with pytest.raises(Refused) as unknown_role:
        await _door(session, settings, "GET", "/v1.0/directoryRoles/no-such", token=token)
    assert unknown_role.value.status == 404
    with pytest.raises(Refused) as not_built:
        await _door(session, settings, "DELETE", "/v1.0/directoryRoles/no-such", token=token)
    assert not_built.value.status == 501
