"""The service principal calls of Microsoft Graph: made for an application of this tenant, listed
and counted, changed, checked for groups, and removed. Each test runs the collection's handler the
way the dispatcher does, against the test database; nothing reaches the network.
"""

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.identity import azure_apps, azure_sp
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    call,
    data,
    make_app,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture

EVENTUAL = {"consistencylevel": "eventual"}
SP = "/v1.0/servicePrincipals"


async def _made(session: AsyncSession, settings: Settings, app_id: str) -> dict:
    made = await azure_sp.run(call(session, settings, "POST", SP, body={"appId": app_id}), [])
    return data(made)


async def test_a_service_principal_is_made_once_for_an_application_of_this_tenant(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    made = await _made(session, settings, app["appId"])
    assert made["appId"] == app["appId"]
    assert made["accountEnabled"] is True
    with pytest.raises(Refused) as taken:
        await azure_sp.run(call(session, settings, "POST", SP, body={"appId": app["appId"]}), [])
    assert taken.value.status == 400
    with pytest.raises(Refused) as unknown:
        await azure_sp.run(call(session, settings, "POST", SP, body={"appId": "no-such"}), [])
    assert unknown.value.status == 400


async def test_a_service_principal_is_listed_counted_and_read_back(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    made = await _made(session, settings, app["appId"])
    listed = data(await azure_sp.run(call(session, settings, "GET", SP), []))
    assert [row["id"] for row in listed["value"]] == [made["id"]]
    count = await azure_sp.run(call(session, settings, "GET", SP, headers=EVENTUAL), ["$count"])
    assert count.body == b"1"
    delta = data(await azure_sp.run(call(session, settings, "GET", SP), ["delta"]))
    assert [row["id"] for row in delta["value"]] == [made["id"]]
    assert "@odata.deltaLink" in delta
    one = data(await azure_sp.run(call(session, settings, "GET", SP), [made["id"]]))
    assert one["id"] == made["id"]


async def test_a_service_principal_is_disabled_by_a_patch_and_an_empty_patch_changes_nothing(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    made = await _made(session, settings, app["appId"])
    empty = await azure_sp.run(call(session, settings, "PATCH", SP, body={}), [made["id"]])
    assert empty.status_code == 204
    still = data(await azure_sp.run(call(session, settings, "GET", SP), [made["id"]]))
    assert still["accountEnabled"] is True
    off = await azure_sp.run(
        call(session, settings, "PATCH", SP, body={"accountEnabled": False}), [made["id"]]
    )
    assert off.status_code == 204
    after = data(await azure_sp.run(call(session, settings, "GET", SP), [made["id"]]))
    assert after["accountEnabled"] is False


async def test_a_service_principal_has_no_groups_until_one_holds_it(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    made = await _made(session, settings, app["appId"])
    direct = data(await azure_sp.run(call(session, settings, "GET", SP), [made["id"], "memberOf"]))
    assert direct["value"] == []
    transitive = data(
        await azure_sp.run(call(session, settings, "GET", SP), [made["id"], "transitiveMemberOf"])
    )
    assert transitive["value"] == []
    checked = await azure_sp.run(
        call(
            session,
            settings,
            "POST",
            SP,
            body={"securityEnabledOnly": False},
        ),
        [made["id"], "getMemberGroups"],
    )
    assert checked.status_code == 200
    assert data(checked)["value"] == []


async def test_a_service_principal_is_removed_and_then_is_not_found(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    made = await _made(session, settings, app["appId"])
    gone = await azure_sp.run(call(session, settings, "DELETE", SP), [made["id"]])
    assert gone.status_code == 204
    with pytest.raises(Refused) as missing:
        await azure_sp.run(call(session, settings, "GET", SP), [made["id"]])
    assert missing.value.status == 404


async def test_a_service_principal_call_that_is_not_built_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    with pytest.raises(Refused) as refused:
        await azure_sp.run(call(session, settings, "PUT", SP), [])
    assert refused.value.status == 501
    assert refused.value.code == "NotImplemented"


async def test_deleting_an_application_takes_its_service_principal_with_it(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    made = await _made(session, settings, app["appId"])
    removed = await azure_apps.run(
        call(session, settings, "DELETE", "/v1.0/applications"), [app["id"]]
    )
    assert removed.status_code == 204
    with pytest.raises(Refused) as missing:
        await azure_sp.run(call(session, settings, "GET", SP), [made["id"]])
    assert missing.value.status == 404


async def test_an_application_with_no_service_principal_is_deleted_alone(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    removed = await azure_apps.run(
        call(session, settings, "DELETE", "/v1.0/applications"), [app["id"]]
    )
    assert removed.status_code == 204


async def test_a_service_principal_that_loses_a_race_for_the_same_application_is_refused(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)

    async def lost(*_: object, **__: object) -> None:
        raise IntegrityError("insert", {}, Exception("duplicate key"))

    monkeypatch.setattr(session, "flush", lost)
    with pytest.raises(Refused) as refused:
        await azure_sp.run(call(session, settings, "POST", SP, body={"appId": app["appId"]}), [])
    assert refused.value.status == 400
    assert refused.value.message == "A service principal for this application already exists."
