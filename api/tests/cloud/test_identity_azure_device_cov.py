"""The device-code sign-in: a device asks for codes and polls; a person types the user code on the
sign-in page, signs in and consents; the device then gets its tokens once. Also a code that is
taken, a code that expires, a poll that comes too soon, a person who declines, and an approval that
comes twice."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth
from app.cloud.identity import azure_device
from app.cloud.identity.azure_tokens import hash_of
from app.cloud.identity.tables_azure import EntraUser
from app.cloud.identity.tables_azure_signin import EntraDeviceCode
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    NOW,
    PASSWORD,
    UPN,
    call,
    data,
    make_app,
    make_user,
    pending_of,
    post_form,
    settings_on,
    shown_secret,
    text_of,
    totp_now,
)

session = shared.session  # the database session of the helpers, as a fixture

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


def _path(settings: Settings, action: str) -> str:
    return f"/{auth.azure_tenant(settings)}/oauth2/v2.0/{action}"


async def _device_code(
    session: AsyncSession, settings: Settings, app_id: str, now: datetime = NOW
) -> dict[str, Any]:
    response = await post_form(
        session,
        settings,
        _path(settings, "devicecode"),
        {"client_id": app_id, "scope": "openid"},
        now,
    )
    assert response.status_code == 200
    return data(response)


async def _poll(
    session: AsyncSession,
    settings: Settings,
    app_id: str,
    device_code: str,
    now: datetime = NOW,
) -> Response:
    fields = {"grant_type": DEVICE_GRANT, "client_id": app_id, "device_code": device_code}
    return await post_form(session, settings, _path(settings, "token"), fields, now)


async def _sign_in(
    session: AsyncSession, settings: Settings, user_code: str, now: datetime = NOW
) -> str:
    """The person types the code, signs in and gets the consent page; returns its pending state."""
    path = _path(settings, "devicelogin")
    page = await post_form(session, settings, path, {"user_code": user_code}, now)
    page = await post_form(
        session,
        settings,
        path,
        {"pending": pending_of(page), "step": "password", "username": UPN, "password": PASSWORD},
        now,
    )
    secret = shown_secret(page)
    page = await post_form(
        session,
        settings,
        path,
        {"pending": pending_of(page), "step": "code", "code": totp_now(secret, now)},
        now,
    )
    return pending_of(page)


async def _approve(
    session: AsyncSession, settings: Settings, pending: str, allow: str = "yes"
) -> Response:
    fields = {"pending": pending, "step": "consent", "allow": allow}
    return await post_form(session, settings, _path(settings, "devicelogin"), fields)


async def test_a_device_code_comes_with_a_user_code_to_type_and_a_page_to_type_it_on(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    made = await _device_code(session, settings, app["appId"])
    assert len(made["user_code"]) == 9 and made["user_code"][4] == "-"
    assert made["verification_uri"].endswith(_path(settings, "devicelogin"))
    assert made["interval"] == 5 and made["expires_in"] == 900


async def test_a_device_code_needs_a_client_that_is_known_and_a_scope_that_is_given(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    unknown = await post_form(
        session, settings, _path(settings, "devicecode"), {"client_id": "nope", "scope": "openid"}
    )
    assert unknown.status_code == 401
    assert data(unknown)["error"] == "invalid_client"
    bad_scope = await post_form(
        session,
        settings,
        _path(settings, "devicecode"),
        {"client_id": app["appId"], "scope": "https://evil.test/x"},
    )
    assert bad_scope.status_code == 400
    assert data(bad_scope)["error"] == "invalid_scope"


async def test_a_device_code_for_another_tenant_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    response = await azure_device.devicecode(
        call(session, settings, "POST", "/x"),
        "common",
        {"client_id": app["appId"], "scope": "openid"},
    )
    assert response.status_code == 400
    assert data(response)["error"] == "unauthorized_client"


async def test_a_user_code_taken_by_another_device_is_skipped_for_a_free_one(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    taken = (await _device_code(session, settings, app["appId"]))["user_code"].replace("-", "")
    free = "BCDFGHJK" if taken != "BCDFGHJK" else "LMNPQRST"
    codes = iter([taken, free])
    monkeypatch.setattr(azure_device, "_new_user_code", lambda: next(codes))
    made = await _device_code(session, settings, app["appId"])
    assert made["user_code"].replace("-", "") == free


async def test_when_five_tries_all_find_a_code_taken_the_device_gets_temporarily_unavailable(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    taken = (await _device_code(session, settings, app["appId"]))["user_code"].replace("-", "")
    monkeypatch.setattr(azure_device, "_new_user_code", lambda: taken)
    response = await post_form(
        session,
        settings,
        _path(settings, "devicecode"),
        {"client_id": app["appId"], "scope": "openid"},
    )
    assert response.status_code == 503
    assert data(response)["error"] == "temporarily_unavailable"


async def test_a_code_taken_between_the_check_and_the_insert_is_temporarily_unavailable(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another request wrote the same code after this one checked: the check does not see it, so the
    code is used once, and the unique code refuses the insert. The device is told to try again."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    drawn: list[str] = []

    def same_code() -> str:
        drawn.append("BCDFGHJK")
        return drawn[-1]

    monkeypatch.setattr(azure_device, "_new_user_code", same_code)
    savepoint = await session.begin_nested()
    session.add(
        EntraDeviceCode(
            device_hash=hash_of("another device's code"),
            user_code="BCDFGHJK",
            client_id=app["appId"],
            scope="openid",
            expires_at=NOW + timedelta(minutes=15),
            interval=5,
        )
    )
    with session.no_autoflush:
        response = await post_form(
            session,
            settings,
            _path(settings, "devicecode"),
            {"client_id": app["appId"], "scope": "openid"},
        )
    assert response.status_code == 503
    assert data(response)["error"] == "temporarily_unavailable"
    assert len(drawn) == 1  # the check accepted the code; the insert is what refused it
    await savepoint.rollback()  # the refused insert ends only its own savepoint


async def test_a_poll_before_the_sign_in_is_pending_and_a_poll_too_soon_is_slow_down(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    made = await _device_code(session, settings, app["appId"])
    pending = await _poll(session, settings, app["appId"], made["device_code"])
    assert data(pending)["error"] == "authorization_pending"
    too_soon = await _poll(session, settings, app["appId"], made["device_code"])
    assert data(too_soon)["error"] == "slow_down"


async def test_a_signed_in_device_gets_its_tokens_once(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    made = await _device_code(session, settings, app["appId"])
    pending = await _sign_in(session, settings, made["user_code"])
    signed = await _approve(session, settings, pending)
    assert "Signed in" in text_of(signed)
    later = NOW + timedelta(seconds=60)
    tokens = await _poll(session, settings, app["appId"], made["device_code"], later)
    assert tokens.status_code == 200
    assert data(tokens)["access_token"]
    again = await _poll(session, settings, app["appId"], made["device_code"], later)
    assert data(again)["error"] == "bad_verification_code"


async def test_a_device_code_that_is_not_known_or_is_for_another_client_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    made = await _device_code(session, settings, app["appId"])
    unknown = await _poll(session, settings, app["appId"], "no-such-device-code")
    assert data(unknown)["error"] == "bad_verification_code"
    other = await _poll(session, settings, "another-client", made["device_code"])
    assert data(other)["error"] == "bad_verification_code"


async def test_an_expired_device_code_is_removed_and_says_so(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    made = await _device_code(session, settings, app["appId"])
    late = NOW + timedelta(seconds=901)
    expired = await _poll(session, settings, app["appId"], made["device_code"], late)
    assert data(expired)["error"] == "expired_token"
    gone = await _poll(session, settings, app["appId"], made["device_code"], late)
    assert data(gone)["error"] == "bad_verification_code"


async def test_a_device_whose_person_was_disabled_gets_invalid_grant(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    user_id = await make_user(session, settings)
    made = await _device_code(session, settings, app["appId"])
    pending = await _sign_in(session, settings, made["user_code"])
    await _approve(session, settings, pending)
    user = await session.get(EntraUser, user_id)
    assert user is not None
    user.account_enabled = False
    await session.flush()
    later = NOW + timedelta(seconds=60)
    refused = await _poll(session, settings, app["appId"], made["device_code"], later)
    assert data(refused)["error"] == "invalid_grant"


async def test_the_entry_page_refuses_a_wrong_code_and_takes_a_right_one_to_sign_in(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    made = await _device_code(session, settings, app["appId"])
    path = _path(settings, "devicelogin")
    blank = await post_form(session, settings, path, {})
    assert blank.status_code == 200
    wrong = await post_form(session, settings, path, {"user_code": "ZZZZZZZZ"})
    assert "not right" in text_of(wrong)
    right = await post_form(session, settings, path, {"user_code": made["user_code"]})
    assert "pending" in text_of(right) and "Email" in text_of(right)


async def test_an_approval_that_comes_a_second_time_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    made = await _device_code(session, settings, app["appId"])
    pending = await _sign_in(session, settings, made["user_code"])
    await _approve(session, settings, pending)
    again = await _approve(session, settings, pending)
    assert again.status_code == 400
    assert "no longer waiting" in text_of(again)


async def test_a_refusal_after_the_approval_does_not_decline_the_code(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    made = await _device_code(session, settings, app["appId"])
    pending = await _sign_in(session, settings, made["user_code"])
    await _approve(session, settings, pending)
    refused = await _approve(session, settings, pending, allow="no")
    assert refused.status_code == 403
    later = NOW + timedelta(seconds=60)
    tokens = await _poll(session, settings, app["appId"], made["device_code"], later)
    assert data(tokens)["access_token"]


async def test_a_person_who_declines_is_told_on_the_next_poll(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    made = await _device_code(session, settings, app["appId"])
    pending = await _sign_in(session, settings, made["user_code"])
    declined = await _approve(session, settings, pending, allow="no")
    assert declined.status_code == 403
    assert "did not allow" in text_of(declined)
    later = NOW + timedelta(seconds=60)
    said = await _poll(session, settings, app["appId"], made["device_code"], later)
    assert data(said)["error"] == "authorization_declined"


async def test_the_entry_address_of_another_tenant_is_not_found(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    response = await azure_device.entry(call(session, settings, "GET", "/x"), "common", {})
    assert response.status_code == 404
