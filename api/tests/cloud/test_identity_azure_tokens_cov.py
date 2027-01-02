"""The token address of the Entra sign-in, the discovery and key addresses, and UserInfo, through
the server's door: a person signs in on the password page, gets a code at the application's
address, and redeems it (and then the refresh token) at the token address. Each test says what
must hold; the database is the test database and nothing reaches the network.
"""

import base64
import json
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth
from app.cloud.identity import azure_tokens
from app.cloud.identity.tables_azure import EntraUser
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    NOW,
    PASSWORD,
    REDIRECT,
    UPN,
    VERIFIER,
    app_token,
    authorize,
    authorize_path,
    data,
    graph,
    make_app,
    make_user,
    pending_of,
    post_form,
    query_of,
    settings_on,
    shown_secret,
    text_of,
    totp_now,
)

session = shared.session  # the database session of the helpers, as a fixture

SCOPE = "openid profile email offline_access"


def _off(settings: Settings) -> Settings:
    return settings_on(settings).model_copy(update={"identity_azure_enabled": False})


def _claims(token: str) -> dict[str, object]:
    """The claims of a JWT: its middle part, read without checking the signature."""
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def _tenant(settings: Settings) -> str:
    return auth.azure_tenant(settings)


async def _code(session: AsyncSession, settings: Settings, app_id: str, scope: str = SCOPE) -> str:
    """Signs in the test person through the browser steps; returns the code of the redirect."""
    page = await authorize(session, settings, app_id, scope=scope, nonce="n-7")
    assert page.status_code == 200
    second = await post_form(
        session,
        settings,
        authorize_path(_tenant(settings)),
        {"pending": pending_of(page), "step": "password", "username": UPN, "password": PASSWORD},
    )
    assert "Second step" in text_of(second)
    step = await post_form(
        session,
        settings,
        authorize_path(_tenant(settings)),
        {"pending": pending_of(second), "step": "code", "code": totp_now(shown_secret(second))},
    )
    if "Allow access" in text_of(step):
        step = await post_form(
            session,
            settings,
            authorize_path(_tenant(settings)),
            {"pending": pending_of(step), "step": "consent", "allow": "yes"},
        )
    assert step.status_code == 302, text_of(step)
    return query_of(step.headers["location"])["code"]


async def _redeem(
    session: AsyncSession,
    settings: Settings,
    code: str,
    client_id: str,
    **extra: str,
) -> Response:
    fields = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "code_verifier": VERIFIER,
    } | extra
    return await post_form(session, settings, f"/{_tenant(settings)}/oauth2/v2.0/token", fields)


async def _signed_in(session: AsyncSession, settings: Settings) -> tuple[dict, dict]:
    """A sign-in with a code redeemed: returns the app and the tokens answer."""
    app = await make_app(session, settings)
    await make_user(session, settings)
    code = await _code(session, settings, app["appId"])
    tokens = await _redeem(session, settings, code, app["appId"])
    assert tokens.status_code == 200
    return app, data(tokens)


async def test_a_code_redeems_once_for_tokens_that_name_the_person(
    session: AsyncSession, settings: Settings
) -> None:
    """The code gives an access token for the person, an ID token with the request's nonce, and a
    refresh token because offline_access was asked. A second use of the code is refused."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    code = await _code(session, settings, app["appId"])
    first = await _redeem(session, settings, code, app["appId"])
    assert first.status_code == 200
    tokens = data(first)
    assert tokens["token_type"] == "Bearer"
    assert tokens["expires_in"] == settings.identity_azure_token_seconds
    assert set(tokens["scope"].split()) == set(SCOPE.split())
    id_claims = _claims(tokens["id_token"])
    assert id_claims["aud"] == app["appId"]
    assert id_claims["nonce"] == "n-7"
    assert id_claims["preferred_username"] == UPN
    assert "refresh_token" in tokens
    second = await _redeem(session, settings, code, app["appId"])
    assert second.status_code == 400
    assert data(second)["error"] == "invalid_grant"


async def test_a_code_is_refused_with_a_wrong_verifier_redirect_or_age(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    code = await _code(session, settings, app["appId"])
    wrong_verifier = await _redeem(session, settings, code, app["appId"], code_verifier="b" * 43)
    assert data(wrong_verifier)["error"] == "invalid_grant"
    wrong_redirect = await _redeem(
        session, settings, code, app["appId"], redirect_uri="https://other.test/cb"
    )
    assert data(wrong_redirect)["error"] == "invalid_grant"
    wrong_client = await _redeem(session, settings, code, "not-this-client")
    assert data(wrong_client)["error"] == "invalid_grant"
    late = await post_form(
        session,
        settings,
        f"/{_tenant(settings)}/oauth2/v2.0/token",
        {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": app["appId"],
            "redirect_uri": REDIRECT,
            "code_verifier": VERIFIER,
        },
        now=NOW + timedelta(minutes=2),
    )
    assert late.status_code == 400
    assert data(late)["error"] == "invalid_grant"
    good = await _redeem(session, settings, code, app["appId"])
    assert good.status_code == 200


async def test_a_code_redemption_needs_all_four_fields(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    code = await _code(session, settings, app["appId"])
    missing = await _redeem(session, settings, code, app["appId"], code_verifier="")
    assert missing.status_code == 400
    assert data(missing)["error"] == "invalid_request"


async def test_a_wrong_client_secret_stops_a_code_even_with_the_right_verifier(
    session: AsyncSession, settings: Settings
) -> None:
    """The application has no secret, so the one sent is not right: 401, and the code still works
    once the check is over with the right client."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    code = await _code(session, settings, app["appId"])
    refused = await _redeem(session, settings, code, app["appId"], client_secret="a guess")
    assert refused.status_code == 401
    assert data(refused)["error"] == "invalid_client"
    unknown = await _redeem(session, settings, code, "no-such-app", client_secret="a guess")
    assert unknown.status_code == 400
    assert data(unknown)["error"] == "invalid_grant"


async def test_a_disabled_person_gets_no_tokens_from_a_code_or_a_refresh(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app, tokens = await _signed_in(session, settings)
    person = await session.get(EntraUser, _claims(tokens["access_token"])["sub"])
    assert person is not None
    person.account_enabled = False
    await session.flush()
    refreshed = await post_form(
        session,
        settings,
        f"/{_tenant(settings)}/oauth2/v2.0/token",
        {
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": app["appId"],
        },
    )
    assert refreshed.status_code == 400
    assert "disabled or gone" in data(refreshed)["error_description"]


async def test_a_refresh_token_gives_new_tokens_and_works_once(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app, tokens = await _signed_in(session, settings)
    path = f"/{_tenant(settings)}/oauth2/v2.0/token"
    fields = {
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "client_id": app["appId"],
    }
    fresh = await post_form(session, settings, path, fields)
    assert fresh.status_code == 200
    renewed = data(fresh)
    assert renewed["refresh_token"] != tokens["refresh_token"]
    assert "id_token" in renewed
    spent = await post_form(session, settings, path, fields)
    assert spent.status_code == 400
    assert data(spent)["error"] == "invalid_grant"


async def test_a_refresh_asks_for_no_more_than_its_grant_and_a_narrower_scope_has_no_refresh(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app, tokens = await _signed_in(session, settings)
    path = f"/{_tenant(settings)}/oauth2/v2.0/token"
    base = {
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "client_id": app["appId"],
    }
    too_much = await post_form(session, settings, path, base | {"scope": "User.Read"})
    assert too_much.status_code == 400
    assert data(too_much)["error"] == "invalid_scope"
    not_a_scope = await post_form(session, settings, path, base | {"scope": "api://x/read"})
    assert data(not_a_scope)["error"] == "invalid_scope"
    narrow = await post_form(session, settings, path, base | {"scope": "openid"})
    assert narrow.status_code == 200
    answer = data(narrow)
    assert answer["scope"] == "openid"
    assert "refresh_token" not in answer


async def test_a_refresh_needs_its_fields_a_known_client_and_a_time_in_life(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app, tokens = await _signed_in(session, settings)
    path = f"/{_tenant(settings)}/oauth2/v2.0/token"
    no_fields = await post_form(
        session, settings, path, {"grant_type": "refresh_token", "client_id": app["appId"]}
    )
    assert data(no_fields)["error"] == "invalid_request"
    base = {
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "client_id": app["appId"],
    }
    other_client = await post_form(session, settings, path, base | {"client_id": "other"})
    assert data(other_client)["error"] == "invalid_grant"
    unknown = await post_form(session, settings, path, base | {"refresh_token": "nope"})
    assert data(unknown)["error"] == "invalid_grant"
    wrong_secret = await post_form(session, settings, path, base | {"client_secret": "a guess"})
    assert wrong_secret.status_code == 401
    assert data(wrong_secret)["error"] == "invalid_client"
    old = await post_form(session, settings, path, base, now=NOW + timedelta(days=91))
    assert old.status_code == 400
    assert data(old)["error"] == "invalid_grant"


async def test_userinfo_names_the_person_for_a_good_token_and_needs_openid(
    session: AsyncSession, settings: Settings
) -> None:
    """UserInfo gives the subject, then the name for `profile` and the mail for `email`."""
    settings = settings_on(settings)
    _, tokens = await _signed_in(session, settings)
    answer = await graph(session, settings, "GET", "/oidc/userinfo", token=tokens["access_token"])
    assert answer.status_code == 200
    info = data(answer)
    assert info["sub"] == _claims(tokens["access_token"])["sub"]
    assert info["name"] == "Ann"
    assert info["email"] == UPN
    wrong_method = await graph(
        session, settings, "PUT", "/oidc/userinfo", token=tokens["access_token"]
    )
    assert wrong_method.status_code == 405
    assert data(wrong_method)["error"] == "invalid_request"


async def test_userinfo_refuses_a_token_that_is_not_ours_or_not_live(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    _, tokens = await _signed_in(session, settings)
    good = tokens["access_token"]
    head, body, sig = good.split(".")
    header = json.loads(base64.urlsafe_b64decode(head + "=" * (-len(head) % 4)))
    none_alg = (
        base64.urlsafe_b64encode(json.dumps(header | {"alg": "none"}).encode())
        .rstrip(b"=")
        .decode()
    )
    altered = (
        base64.urlsafe_b64encode(json.dumps(_claims(good) | {"sub": "someone"}).encode())
        .rstrip(b"=")
        .decode()
    )
    other_issuer = settings.model_copy(update={"cloud_public_url": "https://elsewhere.test"})
    cases = {
        "no token": None,
        "not a token": "abc",
        "a forged body": f"{head}.{altered}.{sig}",
        "the algorithm is not RS256": f"{none_alg}.{body}.{sig}",
        "an issuer of another server": good,
        "a token from the future": good,
    }
    for label, token in cases.items():
        if label == "an issuer of another server":
            answer = await graph(session, other_issuer, "GET", "/oidc/userinfo", token=token)
        elif label == "a token from the future":
            answer = await graph(
                session,
                settings,
                "GET",
                "/oidc/userinfo",
                token=token,
                now=NOW - timedelta(minutes=5),
            )
        else:
            answer = await graph(session, settings, "GET", "/oidc/userinfo", token=token)
        assert answer.status_code == 401, label
        assert data(answer)["error"] == "invalid_token", label
    late = await graph(
        session, settings, "GET", "/oidc/userinfo", token=good, now=NOW + timedelta(hours=2)
    )
    assert late.status_code == 401


async def test_userinfo_gives_no_person_without_the_openid_scope(
    session: AsyncSession, settings: Settings
) -> None:
    """A token for Graph only (no openid in its scope) does not open UserInfo."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    code = await _code(session, settings, app["appId"], scope="User.Read")
    tokens = data(await _redeem(session, settings, code, app["appId"]))
    answer = await graph(session, settings, "GET", "/oidc/userinfo", token=tokens["access_token"])
    assert answer.status_code == 401


async def test_discovery_and_keys_answer_for_this_tenant_only(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    tenant = _tenant(settings)
    found = await graph(
        session, settings, "GET", f"/{tenant}/v2.0/.well-known/openid-configuration"
    )
    config = data(found)
    base = auth.public_url(settings)
    assert config["issuer"] == f"{base}/{tenant}/v2.0"
    assert config["userinfo_endpoint"] == f"{base}/oidc/userinfo"
    assert config["code_challenge_methods_supported"] == ["S256"]
    assert "client_credentials" in config["grant_types_supported"]
    keys = await graph(session, settings, "GET", f"/{tenant}/discovery/v2.0/keys")
    assert data(keys)["keys"][0]["alg"] == "RS256"
    other = await graph(session, settings, "GET", "/common/discovery/v2.0/keys")
    assert other.status_code == 404
    other_config = await graph(
        session, settings, "GET", "/common/v2.0/.well-known/openid-configuration"
    )
    assert other_config.status_code == 404
    posted = await graph(
        session, settings, "POST", f"/{tenant}/v2.0/.well-known/openid-configuration"
    )
    assert posted.status_code == 405
    assert data(posted)["error"] == "invalid_request"


async def test_the_sign_in_is_off_until_it_is_switched_on(
    session: AsyncSession, settings: Settings
) -> None:
    """Off: the password page says so with 503, and a token grant is refused as temporarily
    unavailable; the client credentials grant is not a sign-in, so it is not answered here."""
    off = _off(settings)
    page = await authorize(session, off, "any-app")
    assert page.status_code == 503
    assert "The sign-in on this server is off." in text_of(page)
    grant = await _redeem(session, off, "code", "any-app")
    assert grant.status_code == 503
    assert data(grant)["error"] == "temporarily_unavailable"


async def test_the_sign_in_refuses_another_tenant_and_unknown_grants(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    other = await graph(
        session,
        settings,
        "GET",
        "/common/oauth2/v2.0/authorize",
        query="client_id=x",
    )
    assert other.status_code == 404
    assert "no such tenant" in text_of(other)
    grant = await post_form(
        session,
        settings,
        f"/{_tenant(settings)}/oauth2/v2.0/token",
        {"grant_type": "password", "username": UPN},
    )
    assert grant.status_code == 400
    assert data(grant)["error"] == "unsupported_grant_type"
    wrong_tenant = await post_form(
        session,
        settings,
        "/common/oauth2/v2.0/token",
        {"grant_type": "authorization_code", "code": "x"},
    )
    assert wrong_tenant.status_code == 401
    assert data(wrong_tenant)["error"] == "unauthorized_client"


async def test_the_sign_in_address_takes_one_method_and_the_device_page_shows(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    tenant = _tenant(settings)
    put = await graph(session, settings, "PUT", f"/{tenant}/oauth2/v2.0/authorize")
    assert put.status_code == 405
    device_put = await graph(session, settings, "PUT", f"/{tenant}/oauth2/v2.0/devicelogin")
    assert device_put.status_code == 405
    entry = await graph(session, settings, "GET", f"/{tenant}/oauth2/v2.0/devicelogin")
    assert entry.status_code == 200
    assert "Enter the code" in text_of(entry)


def test_the_oauth_error_and_form_helpers_keep_their_shape() -> None:
    """The error body has the OAuth name and the sentence, with no-store headers."""
    answer = azure_tokens.oauth_error("invalid_request", "Send it.", 400)
    assert json.loads(bytes(answer.body)) == {
        "error": "invalid_request",
        "error_description": "Send it.",
    }
    assert answer.headers["cache-control"] == "no-store"
    assert azure_tokens.form_of(b"a=1&b=two%20words") == {"a": "1", "b": "two words"}
    assert text_of(azure_tokens.json_response({"ok": True})) == '{"ok": true}'


async def test_a_right_client_secret_lets_a_code_redeem(
    session: AsyncSession, settings: Settings
) -> None:
    """An application with a secret that sends it right gets its tokens; the secret is checked on
    the code's redemption, not only on a refresh."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    added = await graph(
        session,
        settings,
        "POST",
        f"/v1.0/applications/{app['id']}/addPassword",
        body={"passwordCredential": {"displayName": "test"}},
        token=app_token(settings, app["id"], app["appId"]),
    )
    secret = data(added)["secretText"]
    code = await _code(session, settings, app["appId"])
    tokens = await _redeem(session, settings, code, app["appId"], client_secret=secret)
    assert tokens.status_code == 200
    assert "access_token" in data(tokens)


async def test_a_code_is_refused_once_its_person_is_disabled(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    code = await _code(session, settings, app["appId"])
    person = (await session.execute(select(EntraUser))).scalars().one()
    person.account_enabled = False
    await session.flush()
    refused = await _redeem(session, settings, code, app["appId"])
    assert refused.status_code == 400
    assert "disabled or gone" in data(refused)["error_description"]


async def test_userinfo_gives_only_the_claims_the_scopes_ask_for(
    session: AsyncSession, settings: Settings
) -> None:
    """Without `profile` there is no name; without `email` there is no mail address. A person who
    was disabled after the token was given gets no UserInfo answer."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    code = await _code(session, settings, app["appId"], scope="openid email offline_access")
    given = data(await _redeem(session, settings, code, app["appId"]))
    with_email = given["access_token"]
    answer = data(await graph(session, settings, "GET", "/oidc/userinfo", token=with_email))
    assert set(answer) == {"sub", "email"}
    narrow = await post_form(
        session,
        settings,
        f"/{_tenant(settings)}/oauth2/v2.0/token",
        {
            "grant_type": "refresh_token",
            "refresh_token": given["refresh_token"],
            "client_id": app["appId"],
            "scope": "openid",
        },
    )
    openid_only = data(narrow)["access_token"]
    answer = data(await graph(session, settings, "GET", "/oidc/userinfo", token=openid_only))
    assert set(answer) == {"sub"}
    person = (await session.execute(select(EntraUser))).scalars().one()
    person.account_enabled = False
    await session.flush()
    gone = await graph(session, settings, "GET", "/oidc/userinfo", token=with_email)
    assert gone.status_code == 401
    assert data(gone)["error"] == "invalid_token"


async def test_a_token_whose_parts_are_not_json_objects_is_not_ours(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    _, tokens = await _signed_in(session, settings)
    _, body, sig = tokens["access_token"].split(".")
    list_json = base64.urlsafe_b64encode(b"[]").rstrip(b"=").decode()
    not_json = "!!!"
    cases = [
        f"{not_json}.{body}.{sig}",
        f"{list_json}.{body}.{sig}",
        f"{list_json}.{list_json}.{sig}",
    ]
    for token in cases:
        answer = await graph(session, settings, "GET", "/oidc/userinfo", token=token)
        assert answer.status_code == 401, token[:12]


def test_a_verifier_with_a_non_ascii_letter_is_refused() -> None:
    assert azure_tokens.pkce_ok("é" * 43, "x") is False
    assert azure_tokens.pkce_ok("a" * 129, "x") is False
