"""The Graph token of an application (client credentials) and the checks every Graph call makes on
its bearer token: the resource, the tenant, the application that still exists, the person whose
account is still enabled. Each test goes through the server's door, and nothing reaches the network.
"""

from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.identity import azure_token
from app.cloud.identity.tables_azure import EntraAppSecret, EntraUser
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    NOW,
    app_token,
    data,
    graph,
    graph_token,
    make_app,
    make_user,
    person_token,
    post_form,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture


def _tenant(settings: Settings) -> str:
    return auth.azure_tenant(settings)


def _grant(client_id: str, secret: str) -> dict[str, str]:
    return {
        "grant_type": "client_credentials",
        "scope": azure_token.GRAPH_SCOPE,
        "client_id": client_id,
        "client_secret": secret,
    }


async def test_an_application_trades_its_secret_for_a_graph_token(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    added = await graph(
        session,
        settings,
        "POST",
        f"/v1.0/applications/{app['id']}/addPassword",
        body={"passwordCredential": {"displayName": "test"}},
        token=app_token(settings, app["id"], app["appId"]),
    )
    secret = data(added)["secretText"]
    path = f"/{_tenant(settings)}/oauth2/v2.0/token"
    answer = await post_form(session, settings, path, _grant(app["appId"], secret))
    assert answer.status_code == 200
    body = data(answer)
    assert body["token_type"] == "Bearer"
    assert body["expires_in"] == settings.identity_azure_token_seconds
    used = await graph(session, settings, "GET", "/v1.0/applications", token=body["access_token"])
    assert used.status_code == 200


async def test_a_client_credentials_token_is_refused_for_another_tenant_or_client(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    other_tenant = await post_form(
        session, settings, "/common/oauth2/v2.0/token", _grant(app["appId"], "a guess")
    )
    assert other_tenant.status_code == 401
    assert data(other_tenant)["error"] == "unauthorized_client"
    path = f"/{_tenant(settings)}/oauth2/v2.0/token"
    unknown = await post_form(session, settings, path, _grant("no-such-client", "a guess"))
    assert unknown.status_code == 401
    assert data(unknown)["error"] == "invalid_client"
    assert data(unknown)["error_description"] == "The client id is not known."


async def test_a_wrong_secret_is_refused_and_a_call_with_no_token_is_asked_for_one(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    path = f"/{_tenant(settings)}/oauth2/v2.0/token"
    wrong = await post_form(session, settings, path, _grant(app["appId"], "not the secret"))
    assert wrong.status_code == 401
    assert data(wrong)["error_description"] == "The client secret is not right."
    with pytest.raises(Refused) as no_token:
        await graph(session, settings, "GET", "/v1.0/applications")
    assert no_token.value.status == 401
    assert "Authorization: Bearer" in no_token.value.message


async def test_a_secret_that_was_made_with_another_server_secret_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    """A stored secret that does not open with this server's key is named as such, not matched."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    session.add(
        EntraAppSecret(
            key_id="old",
            app_object_id=app["id"],
            hint="old",
            start_at=NOW - timedelta(days=1),
            end_at=NOW + timedelta(days=1),
            secret=b"not encrypted with this server secret",
        )
    )
    await session.flush()
    path = f"/{_tenant(settings)}/oauth2/v2.0/token"
    answer = await post_form(session, settings, path, _grant(app["appId"], "anything"))
    assert answer.status_code == 401
    assert "made with another CLOUD_SECRET" in data(answer)["error_description"]


async def _refusal(session: AsyncSession, settings: Settings, path: str, token: str) -> Refused:
    """The refusal a Graph call with this bearer token gets; the door renders it as a 401."""
    with pytest.raises(Refused) as refused:
        await graph(session, settings, "GET", path, token=token)
    return refused.value


async def test_a_graph_call_needs_a_token_of_this_server_for_graph_and_this_tenant(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    path = "/v1.0/applications"
    garbage = await _refusal(session, settings, path, "not-a-token")
    assert garbage.status == 401
    other_resource = graph_token(settings, {"aud": "https://example.test", "oid": app["id"]})
    assert "another resource" in (await _refusal(session, settings, path, other_resource)).message
    other_tenant = graph_token(settings, {"tid": "11111111-2222-4333-8444-555555555555"})
    assert "another resource" in (await _refusal(session, settings, path, other_tenant)).message
    token = app_token(settings, app["id"], app["appId"])
    assert (await graph(session, settings, "GET", path, token=token)).status_code == 200


async def test_a_token_stops_with_its_application_or_its_person(
    session: AsyncSession, settings: Settings
) -> None:
    """An application token of an application that is gone is refused; so is a person's token
    whose application (its appid) is gone or was never named."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    user_id = await make_user(session, settings)
    gone_app = graph_token(settings, {"oid": "no-such-object", "appid": "x"})
    gone = await _refusal(session, settings, "/v1.0/applications", gone_app)
    assert "application of this token is gone" in gone.message
    no_app = graph_token(settings, {"sub": user_id, "oid": user_id, "scp": "User.Read"})
    missing = await _refusal(session, settings, "/v1.0/me", no_app)
    assert "application of this token is gone" in missing.message
    good = person_token(settings, user_id, app["appId"])
    assert (await graph(session, settings, "GET", "/v1.0/me", token=good)).status_code == 200
    user = await session.get(EntraUser, user_id)
    assert user is not None
    user.account_enabled = False
    await session.flush()
    disabled = await _refusal(session, settings, "/v1.0/me", good)
    assert "gone or disabled" in disabled.message


async def test_either_live_secret_of_an_application_gets_a_token(
    session: AsyncSession, settings: Settings
) -> None:
    """An application with two secrets: the one sent is matched against each, so the second works
    as well as the first."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    owner = app_token(settings, app["id"], app["appId"])
    secrets = []
    for name in ("first", "second"):
        added = await graph(
            session,
            settings,
            "POST",
            f"/v1.0/applications/{app['id']}/addPassword",
            body={"passwordCredential": {"displayName": name}},
            token=owner,
        )
        secrets.append(data(added)["secretText"])
    path = f"/{_tenant(settings)}/oauth2/v2.0/token"
    for secret in secrets:
        answer = await post_form(session, settings, path, _grant(app["appId"], secret))
        assert answer.status_code == 200
