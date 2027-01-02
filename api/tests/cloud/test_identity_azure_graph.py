"""Tests of the Microsoft Graph users, groups and service principals (and their members, owners,
memberOf and delta calls). They run against the test database, as the other cloud tests do.

Nothing here reaches the network. The calls are run with the handler of each collection, so the
Graph bearer check is not repeated here (test_identity_azure.py covers it).
"""

import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.identity import azure_apps, azure_delta, azure_groups, azure_sp, azure_users
from app.cloud.identity.tables_azure import EntraApp, EntraUser
from app.config import Settings

NOW = datetime(2030, 1, 1, tzinfo=UTC)
TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
# The references a client sends name Graph's own address, as the Graph docs say for @odata.bind.
ROOT = "https://graph.microsoft.com/v1.0"
EVENTUAL = {"consistencylevel": "eventual"}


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
    body: object = None,
    query: str = "",
    headers: dict[str, str] | None = None,
) -> Call:
    head = {"content-type": "application/json", "host": "cloud.test", **(headers or {})}
    payload = json.dumps(body).encode() if body is not None else b""
    request = Request(method, "/v1.0/x", query, head, payload, "req-test")
    return Call(request=request, session=session, settings=settings, now=NOW)


def _data(response: Response) -> dict:
    return json.loads(bytes(response.body))


@pytest.fixture
async def session(tables: None) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.connect() as connection:
        trans = await connection.begin()
        yield AsyncSession(bind=connection, expire_on_commit=False)
        await trans.rollback()
    await engine.dispose()


async def _user(session: AsyncSession, settings: Settings, name: str) -> str:
    call = _call(
        session,
        settings,
        "POST",
        {
            "accountEnabled": True,
            "displayName": name,
            "mailNickname": name.lower(),
            "userPrincipalName": f"{name.lower()}@example.com",
            "passwordProfile": {
                "password": "a test password",
                "forceChangePasswordNextSignIn": True,
            },
        },
    )
    return _data(await azure_users.run(call, []))["id"]


async def _group(session: AsyncSession, settings: Settings, name: str, body: dict) -> str:
    base = {"displayName": name, "mailNickname": name.lower(), "securityEnabled": True}
    call = _call(session, settings, "POST", base | body)
    return _data(await azure_groups.run(call, []))["id"]


async def test_a_user_is_made_with_a_hashed_password_and_never_sent_back(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    user_id = await _user(session, settings, "Ada")
    row = await session.get(EntraUser, user_id)
    assert row is not None and row.password_hash and "a test password" not in row.password_hash
    got = _data(await azure_users.run(_call(session, settings, "GET"), [user_id]))
    assert got["userPrincipalName"] == "ada@example.com"
    assert "passwordProfile" not in got and "password_hash" not in got


async def test_a_user_needs_its_fields_and_a_valid_name(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    with pytest.raises(Refused) as missing:
        await azure_users.run(_call(session, settings, "POST", {"displayName": "x"}), [])
    assert missing.value.status == 400
    bad = {
        "accountEnabled": True,
        "displayName": "x",
        "mailNickname": "x",
        "userPrincipalName": "no-at-sign",
        "passwordProfile": {"password": "p"},
    }
    with pytest.raises(Refused):
        await azure_users.run(_call(session, settings, "POST", bad), [])
    with pytest.raises(Refused) as not_object:
        await azure_users.run(
            _call(
                session,
                settings,
                "POST",
                {
                    "accountEnabled": True,
                    "displayName": "x",
                    "mailNickname": "x",
                    "userPrincipalName": "a@b.c",
                    "passwordProfile": "nope",
                },
            ),
            [],
        )
    assert "passwordProfile" in not_object.value.message


async def test_a_duplicate_user_name_is_refused(session: AsyncSession, settings: Settings) -> None:
    settings = _settings(settings)
    await _user(session, settings, "Dup")
    with pytest.raises(Refused) as again:
        await _user(session, settings, "Dup")
    assert again.value.status == 400


async def test_users_list_filters_pages_and_count(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    for name in ("Ann", "Ben", "Amy"):
        await _user(session, settings, name)
    query = "$filter=startswith(displayName,'A')&$top=1&$count=true"
    page = _data(await azure_users.run(_call(session, settings, "GET", query=query), []))
    assert page["@odata.count"] == 2 and len(page["value"]) == 1
    assert "@odata.nextLink" in page
    eq = _data(
        await azure_users.run(
            _call(session, settings, "GET", query="$filter=displayName eq 'Ben'"), []
        )
    )
    assert [row["displayName"] for row in eq["value"]] == ["Ben"]
    with pytest.raises(Refused):
        await azure_users.run(_call(session, settings, "GET", query="$filter=mail eq 'x'"), [])
    with pytest.raises(Refused):
        await azure_users.run(_call(session, settings, "GET", query="$search=x"), [])
    with pytest.raises(Refused):
        await azure_users.run(
            _call(
                session, settings, "GET", query="$filter=displayName eq 'a'&$orderby=displayName"
            ),
            [],
        )
    sorted_page = await azure_users.run(
        _call(
            session,
            settings,
            "GET",
            query="$filter=startswith(displayName,'A')&$orderby=displayName desc&$count=true",
            headers=EVENTUAL,
        ),
        [],
    )
    assert _data(sorted_page)["value"][0]["displayName"] == "Ann"
    count = await azure_users.run(_call(session, settings, "GET", headers=EVENTUAL), ["$count"])
    assert count.body == b"3"
    with pytest.raises(Refused):
        await azure_users.run(_call(session, settings, "GET"), ["$count"])


async def test_a_user_is_changed_and_removed(session: AsyncSession, settings: Settings) -> None:
    settings = _settings(settings)
    user_id = await _user(session, settings, "Cy")
    patch = _call(session, settings, "PATCH", {"displayName": "Cyrus", "accountEnabled": False})
    assert (await azure_users.run(patch, [user_id])).status_code == 204
    with pytest.raises(Refused):
        await azure_users.run(_call(session, settings, "PATCH", {"unknownField": 1}), [user_id])
    with pytest.raises(Refused) as gone:
        await azure_users.run(_call(session, settings, "GET"), ["missing-id"])
    assert gone.value.status == 404
    assert (await azure_users.run(_call(session, settings, "DELETE"), [user_id])).status_code == 204


async def test_group_members_owners_and_nesting_follow_the_rules(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    ann = await _user(session, settings, "Gina")
    team = await _group(session, settings, "Team", {})
    inner = await _group(session, settings, "Inner", {})
    office = await _group(
        session, settings, "Office", {"groupTypes": ["Unified"], "securityEnabled": False}
    )
    base = f"{ROOT}/directoryObjects"
    ref = lambda oid: {"@odata.id": f"{base}/{oid}"}  # noqa: E731
    add = _call(session, settings, "POST", ref(ann))
    assert (await azure_groups.run(add, [team, "members", "$ref"])).status_code == 204
    with pytest.raises(Refused) as twice:
        await azure_groups.run(
            _call(session, settings, "POST", ref(ann)), [team, "members", "$ref"]
        )
    assert twice.value.status == 400
    nested = {"@odata.id": f"{ROOT}/groups/{inner}"}
    assert (
        await azure_groups.run(_call(session, settings, "POST", nested), [team, "members", "$ref"])
    ).status_code == 204
    with pytest.raises(Refused):
        await azure_groups.run(
            _call(session, settings, "POST", {"@odata.id": f"{ROOT}/groups/{team}"}),
            [team, "members", "$ref"],
        )
    with pytest.raises(Refused):
        await azure_groups.run(
            _call(session, settings, "POST", nested), [office, "members", "$ref"]
        )
    with pytest.raises(Refused):
        await azure_groups.run(
            _call(session, settings, "POST", {"@odata.id": f"{ROOT}/widgets/x"}),
            [team, "members", "$ref"],
        )
    with pytest.raises(Refused) as missing:
        await azure_groups.run(
            _call(session, settings, "POST", {"@odata.id": f"{base}/none"}),
            [team, "members", "$ref"],
        )
    assert missing.value.status == 404
    listed = _data(await azure_groups.run(_call(session, settings, "GET"), [team, "members"]))
    assert {item["id"] for item in listed["value"]} == {ann, inner}
    cast = _data(
        await azure_groups.run(
            _call(session, settings, "GET"), [team, "members", "microsoft.graph.user"]
        )
    )
    assert [item["id"] for item in cast["value"]] == [ann]
    count = await azure_groups.run(
        _call(session, settings, "GET", headers=EVENTUAL), [team, "members", "$count"]
    )
    assert count.body == b"2"
    with pytest.raises(Refused):
        await azure_groups.run(_call(session, settings, "GET"), [team, "members", "$count"])
    with pytest.raises(Refused) as device:
        await azure_groups.run(
            _call(session, settings, "GET"), [team, "members", "microsoft.graph.device"]
        )
    assert device.value.status == 400
    with pytest.raises(Refused) as unified:
        await azure_groups.run(
            _call(session, settings, "GET"), [office, "members", "microsoft.graph.group"]
        )
    assert unified.value.code == "Request_UnsupportedQuery"
    with pytest.raises(Refused) as not_built:
        await azure_groups.run(_call(session, settings, "GET"), [team, "members", "a", "b"])
    assert not_built.value.status == 501
    owner = _call(session, settings, "POST", ref(ann))
    assert (await azure_groups.run(owner, [team, "owners", "$ref"])).status_code == 204
    assert (
        _data(await azure_groups.run(_call(session, settings, "GET"), [team, "owners"]))["value"][
            0
        ]["id"]
        == ann
    )
    removed = _call(session, settings, "DELETE")
    assert (await azure_groups.run(removed, [team, "members", ann, "$ref"])).status_code == 204
    with pytest.raises(Refused) as not_member:
        await azure_groups.run(_call(session, settings, "DELETE"), [team, "members", ann, "$ref"])
    assert not_member.value.status == 404


async def test_a_group_takes_a_bind_list_and_a_member_is_found_by_memberof(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    ann = await _user(session, settings, "Hal")
    team = await _group(session, settings, "Bind", {})
    bind = {"members@odata.bind": [f"{ROOT}/directoryObjects/{ann}"]}
    assert (
        await azure_groups.run(_call(session, settings, "PATCH", bind), [team])
    ).status_code == 204
    with pytest.raises(Refused):
        await azure_groups.run(
            _call(session, settings, "PATCH", {"members@odata.bind": "x"}), [team]
        )
    with pytest.raises(Refused):
        await azure_groups.run(
            _call(session, settings, "PATCH", {"members@odata.bind": [1]}), [team]
        )
    too_many = {"members@odata.bind": [f"{ROOT}/directoryObjects/{ann}"] * 21}
    with pytest.raises(Refused):
        await azure_groups.run(_call(session, settings, "PATCH", too_many), [team])
    memberof = _data(await azure_users.run(_call(session, settings, "GET"), [ann, "memberOf"]))
    assert [item["id"] for item in memberof["value"]] == [team]
    transitive = await azure_users.run(_call(session, settings, "GET"), [ann, "transitiveMemberOf"])
    assert _data(transitive)["value"][0]["id"] == team
    with pytest.raises(Refused):
        await azure_groups.run(_call(session, settings, "PATCH", {"description": 1}), [team])


async def test_a_group_is_made_with_its_types_and_removed(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    unified = _data(
        await azure_groups.run(
            _call(session, settings, "POST", {"displayName": "M365", "groupTypes": ["Unified"]}), []
        )
    )
    assert unified["mailEnabled"] is True and unified["securityEnabled"] is False
    with pytest.raises(Refused):
        await azure_groups.run(
            _call(session, settings, "POST", {"displayName": "x", "groupTypes": ["Dynamic"]}), []
        )
    with pytest.raises(Refused):
        await azure_groups.run(
            _call(
                session,
                settings,
                "POST",
                {"displayName": "x", "groupTypes": ["Unified"], "securityEnabled": True},
            ),
            [],
        )
    security = _data(
        await azure_groups.run(_call(session, settings, "POST", {"displayName": "S"}), [])
    )
    assert security["securityEnabled"] is True and security["groupTypes"] == []
    assert (
        await azure_groups.run(_call(session, settings, "DELETE"), [security["id"]])
    ).status_code == 204


async def test_a_service_principal_needs_an_application_of_this_tenant(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    with pytest.raises(Refused) as unknown:
        await azure_sp.run(_call(session, settings, "POST", {"appId": "no-such"}), [])
    assert unknown.value.status == 400
    session.add(
        EntraApp(
            id="app-1",
            app_id="client-1",
            display_name="Shop",
            sign_in_audience="AzureADMyOrg",
            identifier_uris=[],
            created_at=NOW,
        )
    )
    await session.flush()
    made = _data(await azure_sp.run(_call(session, settings, "POST", {"appId": "client-1"}), []))
    assert made["displayName"] == "Shop" and made["appId"] == "client-1"
    with pytest.raises(Refused):
        await azure_sp.run(_call(session, settings, "POST", {"appId": "client-1"}), [])
    patched = await azure_sp.run(
        _call(session, settings, "PATCH", {"accountEnabled": False}), [made["id"]]
    )
    assert patched.status_code == 204
    await azure_apps.run(_call(session, settings, "DELETE"), ["app-1"])
    with pytest.raises(Refused) as gone:
        await azure_sp.run(_call(session, settings, "GET"), [made["id"]])
    assert gone.value.status == 404


async def test_the_delta_call_gives_everything_then_only_the_changes(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    first_id = await _user(session, settings, "Dee")
    first = _data(await azure_delta.delta(_call(session, settings, "GET"), azure_users.USERS))
    assert [item["id"] for item in first["value"]] == [first_id]
    link = first["@odata.deltaLink"]
    token = link.split("$deltatoken=")[1]
    await _user(session, settings, "Eve")
    later = _data(
        await azure_delta.delta(
            _call(session, settings, "GET", query=f"$deltatoken={token}"), azure_users.USERS
        )
    )
    assert len(later["value"]) == 1 and "@odata.deltaLink" in later
    removed = _call(session, settings, "DELETE")
    await azure_users.run(removed, [first_id])
    after = _data(
        await azure_delta.delta(
            _call(
                session,
                settings,
                "GET",
                query=f"$deltatoken={later['@odata.deltaLink'].split('$deltatoken=')[1]}",
            ),
            azure_users.USERS,
        )
    )
    assert after["value"] == [{"id": first_id, "@removed": {"reason": "deleted"}}]


async def test_a_bad_delta_token_or_option_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    for query in (
        "$deltatoken=garbage",
        "$deltatoken=chg:1:x",
        "$deltatoken=nope:0:",
        "$filter=mail eq 'x'",
        "$top=1",
        "$select=nothing",
        "$select=members",
    ):
        with pytest.raises(Refused):
            await azure_delta.delta(_call(session, settings, "GET", query=query), azure_users.USERS)


async def test_an_unknown_group_path_is_not_built(
    session: AsyncSession, settings: Settings
) -> None:
    settings = _settings(settings)
    with pytest.raises(Refused) as unknown:
        await azure_groups.run(_call(session, settings, "GET"), ["x", "photo"])
    assert unknown.value.status == 501
    with pytest.raises(Refused) as bad_user:
        await azure_users.run(_call(session, settings, "GET"), ["x", "ownedObjects"])
    assert bad_user.value.status == 501
