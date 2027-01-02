"""The user calls of Microsoft Graph that change a person: the fields a patch may change (name,
nick, address, enabled, password and its policies), the address that must stay unique, and the
checks a user can be asked. Each test runs the users handler against the test database; nothing
reaches the network.
"""

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.identity import azure_users
from app.cloud.identity.tables_azure import EntraUser
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    call,
    data,
    make_user,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture

USERS = "/v1.0/users"


def _new_user(enabled: object = True) -> dict:
    return {
        "accountEnabled": enabled,
        "displayName": "Ann",
        "mailNickname": "ann",
        "userPrincipalName": "ann@example.test",
        "passwordProfile": {"password": "a long test password"},
    }


async def test_a_user_needs_an_enabled_flag_that_is_true_or_false(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    for enabled in ("yes", None):
        with pytest.raises(Refused) as refused:
            await azure_users.run(
                call(session, settings, "POST", USERS, body=_new_user(enabled)), []
            )
        assert refused.value.status == 400
        assert refused.value.message == "accountEnabled must be true or false."


async def test_a_user_is_not_made_without_each_field_it_needs(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    body = _new_user()
    del body["displayName"]
    with pytest.raises(Refused) as refused:
        await azure_users.run(call(session, settings, "POST", USERS, body=body), [])
    assert refused.value.status == 400
    assert refused.value.message == "Send displayName; a user needs it."


async def test_a_user_changes_its_nick_address_and_policies_and_keeps_its_address_unique(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    await make_user(session, settings, "Ben", "ben@example.test")
    patch = {"mailNickname": "annie", "passwordPolicies": "DisablePasswordExpiration"}
    changed = await azure_users.run(call(session, settings, "PATCH", USERS, body=patch), [ann])
    assert changed.status_code == 204
    row = await session.get(EntraUser, ann)
    assert row is not None
    assert row.mail_nickname == "annie"
    assert row.password_policies == "DisablePasswordExpiration"
    moved = await azure_users.run(
        call(session, settings, "PATCH", USERS, body={"userPrincipalName": "Ann.New@Example.test"}),
        [ann],
    )
    assert moved.status_code == 204
    await session.refresh(row)
    assert row.user_principal_name == "ann.new@example.test"
    same = await azure_users.run(
        call(session, settings, "PATCH", USERS, body={"userPrincipalName": "ann.new@example.test"}),
        [ann],
    )
    assert same.status_code == 204
    with pytest.raises(Refused) as taken:
        await azure_users.run(
            call(session, settings, "PATCH", USERS, body={"userPrincipalName": "ben@example.test"}),
            [ann],
        )
    assert taken.value.status == 400
    with pytest.raises(Refused) as bad:
        await azure_users.run(
            call(session, settings, "PATCH", USERS, body={"userPrincipalName": "no-at-sign"}),
            [ann],
        )
    assert bad.value.status == 400


async def test_a_user_gets_a_new_password_that_is_not_kept_as_text(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    row = await session.get(EntraUser, ann)
    assert row is not None
    before = row.password_hash
    body = {
        "passwordProfile": {
            "password": "a second long password",
            "forceChangePasswordNextSignIn": True,
        }
    }
    changed = await azure_users.run(call(session, settings, "PATCH", USERS, body=body), [ann])
    assert changed.status_code == 204
    await session.refresh(row)
    assert row.password_hash != before
    assert row.password_hash is not None
    assert "a second long password" not in row.password_hash
    assert row.force_change is True


async def test_a_person_can_be_asked_which_groups_they_hold(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    answer = await azure_users.run(
        call(session, settings, "POST", USERS, body={"securityEnabledOnly": False}),
        [ann, "getMemberGroups"],
    )
    assert answer.status_code == 200
    assert data(answer)["value"] == []


async def test_a_user_that_loses_a_race_for_the_same_address_is_refused(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_on(settings)

    async def lost(*_: object, **__: object) -> None:
        raise IntegrityError("insert", {}, Exception("duplicate key"))

    monkeypatch.setattr(session, "flush", lost)
    with pytest.raises(Refused) as refused:
        await azure_users.run(call(session, settings, "POST", USERS, body=_new_user()), [])
    assert refused.value.status == 400
    assert refused.value.message == (
        "Another object with the same value for userPrincipalName already exists."
    )
