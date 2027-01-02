"""The sign-in addresses of people, through the server's door: the sign-out address, a sign-in that
starts from a posted form, the device code address and its polls, and the client credentials
grant that is not a sign-in. Each test says what must hold; nothing reaches the network.
"""

from urllib.parse import parse_qsl

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    REDIRECT,
    authorize_path,
    authorize_query,
    data,
    graph,
    make_app,
    post_form,
    query_of,
    settings_on,
    text_of,
)

session = shared.session  # the database session of the helpers, as a fixture


def _tenant(settings: Settings) -> str:
    return auth.azure_tenant(settings)


async def test_sign_out_goes_back_to_a_registered_address_only(
    session: AsyncSession, settings: Settings
) -> None:
    """An address an application registered gets the person back with the state; any other address
    gets the plain signed-out page."""
    settings = settings_on(settings)
    await make_app(session, settings)
    path = f"/{_tenant(settings)}/oauth2/v2.0/logout"
    back = await graph(
        session,
        settings,
        "GET",
        path,
        query=f"post_logout_redirect_uri={REDIRECT}&state=s1",
    )
    assert back.status_code == 302
    assert back.headers["location"].startswith(REDIRECT)
    assert query_of(back.headers["location"])["state"] == "s1"
    elsewhere = await graph(
        session,
        settings,
        "GET",
        path,
        query="post_logout_redirect_uri=https://evil.test/x",
    )
    assert elsewhere.status_code == 200
    assert "You are signed out" in text_of(elsewhere)


async def test_a_sign_in_posted_as_a_form_starts_the_password_page(
    session: AsyncSession, settings: Settings
) -> None:
    """A browser that posts the sign-in's parameters (not the query) gets the password page with the
    signed state in it."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    fields = dict(parse_qsl(authorize_query(app["appId"])))
    page = await post_form(session, settings, authorize_path(_tenant(settings)), fields)
    assert page.status_code == 200
    assert "<title>Sign in</title>" in text_of(page)
    assert 'name="pending"' in text_of(page)


async def test_the_device_entry_posted_with_a_code_answers_the_page(
    session: AsyncSession, settings: Settings
) -> None:
    """A user code that is not known gets the entry page again, with a sentence and no sign-in."""
    settings = settings_on(settings)
    page = await post_form(
        session,
        settings,
        f"/{_tenant(settings)}/oauth2/v2.0/devicelogin",
        {"user_code": "BCDF-GHJK"},
    )
    assert "Enter the code" in text_of(page)
    assert 'name="user_code"' in text_of(page)


async def test_a_device_code_is_asked_for_by_an_application(
    session: AsyncSession, settings: Settings
) -> None:
    """The device code address gives a code for the person to type and a code for the device."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    answer = await post_form(
        session,
        settings,
        f"/{_tenant(settings)}/oauth2/v2.0/devicecode",
        {"client_id": app["appId"], "scope": "openid"},
    )
    assert answer.status_code == 200
    body = data(answer)
    assert body["user_code"]
    assert body["device_code"]
    assert body["expires_in"] == 900


async def test_a_device_poll_for_an_unknown_device_code_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    answer = await post_form(
        session,
        settings,
        f"/{_tenant(settings)}/oauth2/v2.0/token",
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": "not-a-code",
            "client_id": app["appId"],
        },
    )
    assert answer.status_code == 400
    assert data(answer)["error"] == "bad_verification_code"


async def test_a_sign_in_address_refuses_a_method_it_does_not_take(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    tenant = _tenant(settings)
    put = await graph(session, settings, "PUT", f"/{tenant}/oauth2/v2.0/devicecode")
    assert put.status_code == 405
    assert data(put)["error"] == "invalid_request"
    no_grant = await graph(session, settings, "GET", f"/{tenant}/oauth2/v2.0/token")
    assert no_grant.status_code == 400
    assert data(no_grant)["error"] == "unsupported_grant_type"


async def test_a_client_credentials_grant_for_another_scope_is_not_a_sign_in(
    session: AsyncSession, settings: Settings
) -> None:
    """Client credentials for a scope other than Graph's go to the Key Vault token, so an unknown
    client is refused there, as a client credentials answer, and not as a sign-in grant."""
    settings = settings_on(settings)
    answer = await post_form(
        session,
        settings,
        f"/{_tenant(settings)}/oauth2/v2.0/token",
        {
            "grant_type": "client_credentials",
            "client_id": "no-such-client",
            "client_secret": "a guess",
            "scope": "https://vault.azure.net/.default",
        },
    )
    assert answer.status_code == 401
    assert data(answer)["error"] == "invalid_client"
