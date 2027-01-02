"""The Entra sign-out address, through the dispatcher: a tenant that is not this server's is told
so, a sign-out with no address shows the signed-out page, and the application's own address gets
the person back only when that exact address is registered. The posted form counts as the query."""

from urllib.parse import quote

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.identity import azure
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import REDIRECT, call, make_app, settings_on, text_of

session = shared.session  # the database session of the helpers, as a fixture


def _logout(tenant: str) -> str:
    return f"/{tenant}/oauth2/v2.0/logout"


async def test_a_tenant_that_is_not_this_servers_is_not_found(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    response = await azure.answer(call(session, settings, "GET", _logout("common")))
    assert response.status_code == 404
    assert "no such tenant" in text_of(response)


async def test_a_sign_out_with_no_address_shows_the_signed_out_page(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    tenant = auth.azure_tenant(settings)
    response = await azure.answer(call(session, settings, "GET", _logout(tenant)))
    assert response.status_code == 200
    assert "You are signed out" in text_of(response)


async def test_a_registered_address_gets_the_person_back_with_the_state(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    await make_app(session, settings)
    tenant = auth.azure_tenant(settings)
    query = f"post_logout_redirect_uri={quote(REDIRECT, safe='')}&state=s1"
    response = await azure.answer(call(session, settings, "GET", _logout(tenant), query=query))
    assert response.status_code == 302
    assert response.headers["location"] == f"{REDIRECT}?state=s1"


async def test_a_registered_address_without_a_state_is_sent_back_as_it_is(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    await make_app(session, settings)
    tenant = auth.azure_tenant(settings)
    query = f"post_logout_redirect_uri={quote(REDIRECT, safe='')}"
    response = await azure.answer(call(session, settings, "GET", _logout(tenant), query=query))
    assert response.headers["location"] == REDIRECT


async def test_a_posted_form_names_the_registered_address_too(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    await make_app(session, settings)
    tenant = auth.azure_tenant(settings)
    raw = f"post_logout_redirect_uri={quote(REDIRECT, safe='')}&state=s2".encode()
    headers = {"content-type": "application/x-www-form-urlencoded"}
    posted = call(session, settings, "POST", _logout(tenant), raw=raw, headers=headers)
    response = await azure.answer(posted)
    assert response.status_code == 302
    assert response.headers["location"] == f"{REDIRECT}?state=s2"


async def test_a_posted_form_to_an_unregistered_address_shows_the_page(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    tenant = auth.azure_tenant(settings)
    raw = b"post_logout_redirect_uri=https%3A%2F%2Fevil.test"
    headers = {"content-type": "application/x-www-form-urlencoded"}
    posted = call(session, settings, "POST", _logout(tenant), raw=raw, headers=headers)
    response = await azure.answer(posted)
    assert response.status_code == 200
    assert "You are signed out" in text_of(response)
