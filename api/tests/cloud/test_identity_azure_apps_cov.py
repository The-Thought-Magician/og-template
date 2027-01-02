"""The Entra applications over the Graph door: listing with $orderby, $count and $select, the create
and update bodies and their refusals, client secrets, directory extensions, the deleted items that
an application leaves behind (listed, purged, restored), the membership checks of a directory
object, and the calls this server keeps for contacts and devices."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.identity import azure, azure_checks, azure_deleted
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    GRAPH,
    NOW,
    app_token,
    data,
    graph,
    make_app,
    make_user,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture

APPS = "/v1.0/applications"
GROUPS = "/v1.0/groups"
OBJECTS = f"{GRAPH}/v1.0/directoryObjects"


async def _token(session: AsyncSession, settings: Settings) -> str:
    app = await make_app(session, settings)
    return app_token(settings, app["id"], app["appId"])


async def _app(
    session: AsyncSession,
    settings: Settings,
    token: str,
    name: str,
    at: datetime = NOW,
    **extra: Any,
) -> dict[str, Any]:
    body = {"displayName": name} | extra
    response = await graph(session, settings, "POST", APPS, body=body, token=token, now=at)
    assert response.status_code == 201, response.body
    return data(response)


async def _group(
    session: AsyncSession, settings: Settings, token: str, name: str, security: bool
) -> str:
    body = {"displayName": name, "mailNickname": name.lower(), "securityEnabled": security}
    response = await graph(session, settings, "POST", GROUPS, body=body, token=token)
    assert response.status_code == 201, response.body
    return data(response)["id"]


async def _names(session: AsyncSession, settings: Settings, token: str, query: str) -> list[str]:
    response = await graph(session, settings, "GET", APPS, query=query, token=token)
    assert response.status_code == 200, response.body
    return [item["displayName"] for item in data(response)["value"]]


def _refused(out: Refused, status: int, message: str = "") -> None:
    assert out.status == status, out.message
    assert message in out.message


async def test_listing_orders_counts_and_selects_as_asked(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)  # "Shop"
    await _app(session, settings, token, "Alpha", at=NOW + timedelta(minutes=30))
    assert await _names(session, settings, token, "$orderby=displayName%20desc") == [
        "Shop",
        "Alpha",
    ]
    assert await _names(session, settings, token, "$orderby=displayName") == ["Alpha", "Shop"]
    assert await _names(session, settings, token, "$orderby=createdDateTime") == ["Shop", "Alpha"]
    counted = await graph(session, settings, "GET", APPS, query="$count=true", token=token)
    assert data(counted)["@odata.count"] == 2
    picked = await graph(session, settings, "GET", APPS, query="$select=displayName", token=token)
    assert all(set(item) <= {"id", "displayName"} for item in data(picked)["value"])


async def test_listing_that_matches_nothing_is_an_empty_list(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    query = "$filter=startswith(displayName,'zzz')"
    response = await graph(session, settings, "GET", APPS, query=query, token=token)
    assert response.status_code == 200, response.body
    assert data(response)["value"] == []


async def test_create_refuses_a_body_that_is_not_an_object(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    with pytest.raises(Refused) as not_json:
        await graph(session, settings, "POST", APPS, raw=b"{bad", token=token)
    _refused(not_json.value, 400, "not valid JSON")
    with pytest.raises(Refused) as not_object:
        await graph(session, settings, "POST", APPS, raw=b"[1]", token=token)
    _refused(not_object.value, 400, "must be a JSON object")


async def test_create_takes_the_object_type_annotation_that_graph_clients_send(
    session: AsyncSession, settings: Settings
) -> None:
    # The official Graph SDK sends "@odata.type" in a body; Graph accepts it, so we do too.
    settings = settings_on(settings)
    token = await _token(session, settings)
    body = {"@odata.type": "#microsoft.graph.application", "displayName": "Typed"}
    made = await graph(session, settings, "POST", APPS, body=body, token=token)
    assert made.status_code == 201
    assert data(made)["displayName"] == "Typed"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"displayName": "  "}, "displayName must be text"),
        ({"displayName": "Ok", "signInAudience": "Nowhere"}, "signInAudience is not one"),
        ({"displayName": "Ok", "identifierUris": "api://x"}, "identifierUris must be a list"),
        ({"displayName": "Ok", "identifierUris": [1]}, "text of up to 255"),
        ({"displayName": "Ok", "identifierUris": [""]}, "text of up to 255"),
        ({"displayName": "Ok", "identifierUris": ["u"] * 11}, "identifierUris must be a list"),
        ({"displayName": "Ok", "tags": []}, "does not set tags"),
    ],
)
async def test_create_refuses_a_bad_field_and_says_which(
    session: AsyncSession, settings: Settings, body: dict[str, Any], message: str
) -> None:
    settings = settings_on(settings)
    with pytest.raises(Refused) as refused:
        await graph(
            session, settings, "POST", APPS, body=body, token=await _token(session, settings)
        )
    _refused(refused.value, 400, message)


async def test_create_keeps_each_redirect_address_once_and_refuses_bad_ones(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    made = await _app(
        session, settings, token, "Twice", web={"redirectUris": ["https://a.test/cb"] * 2}
    )
    assert made["web"]["redirectUris"] == ["https://a.test/cb"]
    bad_sections: list[tuple[dict[str, Any], str]] = [
        ({"web": "x"}, "web must be an object"),
        ({"web": {"logoutUrl": "https://a.test"}}, "does not set web.logoutUrl"),
        ({"web": {"redirectUris": "https://a.test"}}, "redirectUris must be a list"),
        ({"web": {"redirectUris": ["https://a.test"] * 101}}, "redirectUris must be a list"),
        ({"web": {"redirectUris": [""]}}, "text of up to 256"),
        ({"web": {"redirectUris": [5]}}, "text of up to 256"),
        ({"web": {"redirectUris": ["shop.test/cb"]}}, "needs a scheme"),
        ({"web": {"redirectUris": ["https://a.test/cb#x"]}}, "needs a scheme"),
    ]
    for extra, message in bad_sections:
        with pytest.raises(Refused) as refused:
            await graph(
                session,
                settings,
                "POST",
                APPS,
                body={"displayName": "Bad"} | extra,
                token=token,
            )
        _refused(refused.value, 400, message)


async def test_update_changes_the_fields_given_and_answers_no_content(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    made = await _app(session, settings, token, "Old")
    body = {
        "displayName": "Store",
        "signInAudience": "AzureADMultipleOrgs",
        "identifierUris": ["api://store"],
        "spa": {"redirectUris": ["https://store.test/cb"]},
    }
    changed = await graph(
        session, settings, "PATCH", f"{APPS}/{made['id']}", body=body, token=token
    )
    assert changed.status_code == 204
    read = await graph(session, settings, "GET", f"{APPS}/{made['id']}", token=token)
    shown = data(read)
    assert shown["displayName"] == "Store"
    assert shown["signInAudience"] == "AzureADMultipleOrgs"
    assert shown["identifierUris"] == ["api://store"]
    assert shown["spa"]["redirectUris"] == ["https://store.test/cb"]
    empty = await graph(session, settings, "PATCH", f"{APPS}/{made['id']}", body={}, token=token)
    assert empty.status_code == 204
    assert (
        data(await graph(session, settings, "GET", f"{APPS}/{made['id']}", token=token))[
            "displayName"
        ]
        == "Store"
    )


async def test_update_refuses_an_unknown_field_and_an_unknown_application(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    made = await _app(session, settings, token, "Old")
    with pytest.raises(Refused) as unknown_field:
        await graph(
            session,
            settings,
            "PATCH",
            f"{APPS}/{made['id']}",
            body={"tags": []},
            token=token,
        )
    _refused(unknown_field.value, 400, "does not set tags")
    with pytest.raises(Refused) as missing:
        await graph(
            session, settings, "PATCH", f"{APPS}/nope", body={"displayName": "x"}, token=token
        )
    _refused(missing.value, 404, "does not exist")
    with pytest.raises(Refused) as not_json:
        await graph(session, settings, "PATCH", f"{APPS}/{made['id']}", raw=b"{", token=token)
    _refused(not_json.value, 400, "not valid JSON")


async def test_client_secret_is_made_with_dates_and_removed_by_its_key(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    made = await _app(session, settings, token, "Key")
    base = f"{APPS}/{made['id']}"
    cred = {"displayName": "ci", "startDateTime": "2030-01-01T00:00:00Z"}
    cred["endDateTime"] = "2031-01-01T00:00:00Z"
    added = await graph(
        session,
        settings,
        "POST",
        f"{base}/addPassword",
        body={"passwordCredential": cred},
        token=token,
    )
    assert added.status_code == 200, added.body
    secret = data(added)
    assert secret["secretText"] and secret["displayName"] == "ci"
    removed = await graph(
        session,
        settings,
        "POST",
        f"{base}/removePassword",
        body={"keyId": secret["keyId"]},
        token=token,
    )
    assert removed.status_code == 204
    with pytest.raises(Refused) as again:
        await graph(
            session,
            settings,
            "POST",
            f"{base}/removePassword",
            body={"keyId": secret["keyId"]},
            token=token,
        )
    _refused(again.value, 404, "does not exist")


@pytest.mark.parametrize(
    ("cred", "message"),
    [
        ("not an object", "Send the passwordCredential object"),
        ({"keyId": "x"}, "does not set keyId"),
        ({"startDateTime": "soon"}, "startDateTime must be a time"),
        ({"startDateTime": "2030-01-01T00:00:00"}, "must say its time zone"),
        (
            {"startDateTime": "2030-01-01T00:00:00Z", "endDateTime": "2029-06-01T00:00:00Z"},
            "endDateTime must be after startDateTime",
        ),
    ],
)
async def test_client_secret_refuses_a_bad_credential(
    session: AsyncSession, settings: Settings, cred: Any, message: str
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    made = await _app(session, settings, token, "Key")
    body = {"passwordCredential": cred}
    with pytest.raises(Refused) as refused:
        await graph(
            session,
            settings,
            "POST",
            f"{APPS}/{made['id']}/addPassword",
            body=body,
            token=token,
        )
    _refused(refused.value, 400, message)


async def test_remove_password_refuses_other_fields_and_a_missing_key(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    made = await _app(session, settings, token, "Key")
    base = f"{APPS}/{made['id']}"
    with pytest.raises(Refused) as other:
        await graph(session, settings, "POST", f"{base}/removePassword", body={"x": 1}, token=token)
    _refused(other.value, 400, "does not set x")
    with pytest.raises(Refused) as missing:
        await graph(
            session, settings, "POST", f"{base}/removePassword", body={"keyId": ""}, token=token
        )
    _refused(missing.value, 400, "keyId must be text")


async def test_extensions_are_made_listed_and_deleted_per_application(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    first = await _app(session, settings, token, "First")
    second = await _app(session, settings, token, "Second")
    base = f"{APPS}/{first['id']}/extensionProperties"
    body = {"name": "Tier", "dataType": "String", "targetObjects": ["User", "User", "Group"]}
    made = await graph(session, settings, "POST", base, body=body, token=token)
    assert made.status_code == 201, made.body
    item = data(made)
    assert item["name"] == f"extension_{first['appId'].replace('-', '')}_Tier"
    assert item["targetObjects"] == ["User", "Group"]
    listed = await graph(session, settings, "GET", base, token=token)
    assert [row["id"] for row in data(listed)["value"]] == [item["id"]]
    with pytest.raises(Refused) as foreign:
        await graph(
            session,
            settings,
            "DELETE",
            f"{APPS}/{second['id']}/extensionProperties/{item['id']}",
            token=token,
        )
    _refused(foreign.value, 404, "does not exist")
    gone = await graph(session, settings, "DELETE", f"{base}/{item['id']}", token=token)
    assert gone.status_code == 204
    with pytest.raises(Refused) as missing:
        await graph(session, settings, "DELETE", f"{base}/{item['id']}", token=token)
    _refused(missing.value, 404, "does not exist")
    # Last: a name taken makes the flush fail, and the session is not usable after that.
    await graph(session, settings, "POST", base, body=body, token=token)
    with pytest.raises(Refused) as clash:
        await graph(session, settings, "POST", base, body=body, token=token)
    _refused(clash.value, 400, "already exists")


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"name": "bad-name", "dataType": "String", "targetObjects": ["User"]}, "name must be"),
        ({"name": "Tier", "dataType": "Float", "targetObjects": ["User"]}, "dataType must be"),
        (
            {
                "name": "Tier",
                "dataType": "String",
                "isMultiValued": "yes",
                "targetObjects": ["User"],
            },
            "isMultiValued must be true or false",
        ),
        ({"name": "Tier", "dataType": "String", "targetObjects": []}, "targetObjects must be"),
        (
            {"name": "Tier", "dataType": "String", "targetObjects": ["Planet"]},
            "targetObjects must be",
        ),
    ],
)
async def test_extension_refuses_a_bad_definition(
    session: AsyncSession, settings: Settings, body: dict[str, Any], message: str
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    made = await _app(session, settings, token, "Ext")
    with pytest.raises(Refused) as refused:
        await graph(
            session,
            settings,
            "POST",
            f"{APPS}/{made['id']}/extensionProperties",
            body=body,
            token=token,
        )
    _refused(refused.value, 400, message)


async def test_an_application_call_that_is_not_built_is_refused_with_501(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    made = await _app(session, settings, token, "Nope")
    with pytest.raises(Refused) as refused:
        await graph(session, settings, "PUT", f"{APPS}/{made['id']}/owners", token=token)
    assert refused.value.status == 501


async def test_deleted_applications_list_by_name_and_restore_back(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    beta = await _app(session, settings, token, "Beta")
    alpha = await _app(session, settings, token, "Alpha")
    for made in (beta, alpha):
        gone = await graph(session, settings, "DELETE", f"{APPS}/{made['id']}", token=token)
        assert gone.status_code == 204
    base = "/v1.0/directory/deletedItems/microsoft.graph.application"
    listed = await graph(session, settings, "GET", base, query="$orderby=displayName", token=token)
    names = [item["displayName"] for item in data(listed)["value"]]
    assert names == ["Alpha", "Beta"]
    assert all(item["appId"] for item in data(listed)["value"])
    desc = await graph(
        session, settings, "GET", base, query="$orderby=displayName%20desc", token=token
    )
    assert [item["displayName"] for item in data(desc)["value"]] == ["Beta", "Alpha"]
    for bad in ("userPrincipalName", "displayName%20a%20b", "tags"):
        with pytest.raises(Refused) as refused:
            await graph(session, settings, "GET", base, query=f"$orderby={bad}", token=token)
        _refused(refused.value, 400, "$orderby takes")
    back = await graph(
        session,
        settings,
        "POST",
        f"/v1.0/directory/deletedItems/{alpha['id']}/restore",
        token=token,
    )
    assert back.status_code == 200, back.body
    assert data(back)["id"] == alpha["id"]
    assert (
        await graph(session, settings, "GET", f"{APPS}/{alpha['id']}", token=token)
    ).status_code == 200


async def test_deleted_users_and_groups_list_their_own_fields(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    bob = await make_user(session, settings, "Bob", "bob@example.test")
    staff = await _group(session, settings, token, "Staff", security=True)
    for path in (f"/v1.0/users/{ann}", f"/v1.0/users/{bob}", f"{GROUPS}/{staff}"):
        assert (await graph(session, settings, "DELETE", path, token=token)).status_code == 204
    users = await graph(
        session,
        settings,
        "GET",
        "/v1.0/directory/deletedItems/microsoft.graph.user",
        query="$orderby=userPrincipalName%20desc",
        token=token,
    )
    assert [u["userPrincipalName"] for u in data(users)["value"]] == [
        "bob@example.test",
        "ann@example.test",
    ]
    groups = await graph(
        session,
        settings,
        "GET",
        "/v1.0/directory/deletedItems/microsoft.graph.group",
        token=token,
    )
    assert [g["displayName"] for g in data(groups)["value"]] == ["Staff"]
    for path, kind in (
        (f"/v1.0/directory/deletedItems/{ann}/restore", "#microsoft.graph.user"),
        (f"/v1.0/directory/deletedItems/{staff}/restore", "#microsoft.graph.group"),
    ):
        back = await graph(session, settings, "POST", path, token=token)
        assert back.status_code == 200, back.body
        assert data(back)["@odata.type"] == kind


async def test_deleted_service_principal_comes_back_as_a_principal(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    token = app_token(settings, app["id"], app["appId"])
    made = await graph(
        session,
        settings,
        "POST",
        "/v1.0/servicePrincipals",
        body={"appId": app["appId"]},
        token=token,
    )
    assert made.status_code == 201, made.body
    sp_id = data(made)["id"]
    gone = await graph(session, settings, "DELETE", f"/v1.0/servicePrincipals/{sp_id}", token=token)
    assert gone.status_code == 204
    back = await graph(
        session, settings, "POST", f"/v1.0/directory/deletedItems/{sp_id}/restore", token=token
    )
    assert back.status_code == 200, back.body
    assert data(back)["id"] == sp_id


async def test_deleted_list_refuses_an_unknown_type_and_a_list_too_long(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    with pytest.raises(Refused) as unknown:
        await graph(
            session,
            settings,
            "GET",
            "/v1.0/directory/deletedItems/microsoft.graph.folder",
            token=token,
        )
    _refused(unknown.value, 400, "keeps deleted")
    for name in ("One", "Two"):
        made = await _app(session, settings, token, name)
        await graph(session, settings, "DELETE", f"{APPS}/{made['id']}", token=token)
    monkeypatch.setattr(azure_deleted, "MAX_LISTED", 1)
    with pytest.raises(Refused) as long:
        await graph(
            session,
            settings,
            "GET",
            "/v1.0/directory/deletedItems/microsoft.graph.application",
            token=token,
        )
    _refused(long.value, 400, "more deleted items")


async def test_purge_removes_a_deleted_item_for_good_and_expired_ones_count_as_gone(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    once = await _app(session, settings, token, "Once")
    later = await _app(session, settings, token, "Later")
    await graph(session, settings, "DELETE", f"{APPS}/{once['id']}", token=token)
    await graph(session, settings, "DELETE", f"{APPS}/{later['id']}", token=token)
    purged = await graph(
        session, settings, "DELETE", f"/v1.0/directory/deletedItems/{once['id']}", token=token
    )
    assert purged.status_code == 204
    with pytest.raises(Refused) as gone:
        await graph(
            session,
            settings,
            "POST",
            f"/v1.0/directory/deletedItems/{once['id']}/restore",
            token=token,
        )
    _refused(gone.value, 404, "does not exist")
    with pytest.raises(Refused) as again:
        await graph(
            session, settings, "DELETE", f"/v1.0/directory/deletedItems/{once['id']}", token=token
        )
    assert again.value.status == 404


async def test_restoring_a_user_whose_name_is_taken_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    await graph(session, settings, "DELETE", f"/v1.0/users/{ann}", token=token)
    await make_user(session, settings, "Ann Two", "ann@example.test")
    with pytest.raises(Refused) as taken:
        await graph(
            session, settings, "POST", f"/v1.0/directory/deletedItems/{ann}/restore", token=token
        )
    assert taken.value.status == 400


async def test_checks_say_which_groups_and_objects_a_directory_object_is_in(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    staff = await _group(session, settings, token, "Staff", security=True)
    club = await _group(session, settings, token, "Club", security=False)
    ref = {"@odata.id": f"{OBJECTS}/{ann}"}
    added = await graph(
        session, settings, "POST", f"{GROUPS}/{staff}/members/$ref", body=ref, token=token
    )
    assert added.status_code == 204, added.body
    base = f"/v1.0/directoryObjects/{ann}"
    by_group = await graph(
        session,
        settings,
        "POST",
        f"{base}/checkMemberGroups",
        body={"groupIds": [staff, club]},
        token=token,
    )
    assert data(by_group)["value"] == [staff]
    by_object = await graph(
        session,
        settings,
        "POST",
        f"{base}/checkMemberObjects",
        body={"ids": [staff, "nobody"]},
        token=token,
    )
    assert data(by_object)["value"] == [staff]
    everything = await graph(
        session, settings, "POST", f"{base}/getMemberGroups", body={}, token=token
    )
    assert data(everything)["value"] == sorted([staff])
    security = await graph(
        session,
        settings,
        "POST",
        f"{base}/getMemberGroups",
        body={"securityEnabledOnly": True},
        token=token,
    )
    assert data(security)["value"] == [staff]
    with pytest.raises(Refused) as refused:
        await graph(
            session,
            settings,
            "POST",
            f"/v1.0/directoryObjects/{staff}/getMemberGroups",
            body={"securityEnabledOnly": True},
            token=token,
        )
    _refused(refused.value, 400, "only for users and service principals")


async def test_checks_refuse_a_bad_body_an_unknown_object_and_an_unbuilt_action(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    base = f"/v1.0/directoryObjects/{ann}"
    bad_bodies: list[tuple[str, dict[str, Any], str]] = [
        ("checkMemberGroups", {"groupIds": "x"}, "groupIds must be a list"),
        ("checkMemberGroups", {"groupIds": ["g"] * 21}, "groupIds must be a list"),
        ("checkMemberObjects", {"ids": [""]}, "Each of ids must be an id"),
        ("checkMemberGroups", {"groupIds": ["g"], "extra": 1}, "does not set extra"),
        ("getMemberGroups", {"securityEnabledOnly": "yes"}, "must be true or false"),
    ]
    for action, body, message in bad_bodies:
        with pytest.raises(Refused) as refused:
            await graph(session, settings, "POST", f"{base}/{action}", body=body, token=token)
        _refused(refused.value, 400, message)
    with pytest.raises(Refused) as get_only:
        await graph(session, settings, "GET", f"{base}/checkMemberGroups", token=token)
    assert get_only.value.status == 501
    with pytest.raises(Refused) as unbuilt:
        await graph(session, settings, "POST", f"{base}/adminUnits", body={}, token=token)
    assert unbuilt.value.status == 501
    with pytest.raises(Refused) as unknown:
        await graph(
            session,
            settings,
            "POST",
            "/v1.0/directoryObjects/nobody/getMemberGroups",
            body={},
            token=token,
        )
    assert unknown.value.status == 404
    staff = await _group(session, settings, token, "Staff", security=True)
    added = await graph(
        session,
        settings,
        "POST",
        f"{GROUPS}/{staff}/members/$ref",
        body={"@odata.id": f"{OBJECTS}/{ann}"},
        token=token,
    )
    assert added.status_code == 204, added.body
    monkeypatch.setattr(azure_checks, "MAX_RESULTS", 0)
    with pytest.raises(Refused) as too_many:
        await graph(session, settings, "POST", f"{base}/getMemberGroups", body={}, token=token)
    _refused(too_many.value, 400, "too many groups")


async def test_contacts_devices_and_service_principals_are_routed_as_the_server_keeps_them(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    for path in ("/v1.0/contacts", "/v1.0/devices"):
        with pytest.raises(Refused) as refused:
            await graph(session, settings, "GET", path, token=token)
        _refused(refused.value, 400, "no organizational contacts or devices")
    listed = await graph(session, settings, "GET", "/v1.0/servicePrincipals", token=token)
    assert listed.status_code == 200
    assert isinstance(data(listed)["value"], list)


def test_the_cloud_door_claims_only_graph_paths() -> None:
    assert azure.matches("/v1.0/applications", {})
    assert azure.matches("/v1.0/contacts", {})
    assert azure.matches("/oidc/userinfo", {})
    assert not azure.matches("/some/other/path", {})
