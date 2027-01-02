"""The pure parts of the Entra sign-in of people: the address routes, the scope rules, PKCE, the
redirect and the escaping of the pages. They need no database, no mail and no network; the flows
that use the database run in tests/live/cloud_identity_entra.py.
"""

import base64
import hashlib

from app.cloud.identity import azure_pages, azure_scopes, azure_signin
from app.cloud.identity.azure_tokens import oauth_error, pkce_ok

TENANT = "11111111-2222-4333-8444-555555555555"


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def test_routes_are_exact() -> None:
    assert azure_signin.route(f"/{TENANT}/oauth2/v2.0/authorize") == ("authorize", TENANT)
    assert azure_signin.route(f"/{TENANT}/oauth2/v2.0/devicecode") == ("devicecode", TENANT)
    assert azure_signin.route(f"/{TENANT}/oauth2/v2.0/devicelogin") == ("devicelogin", TENANT)
    assert azure_signin.route(f"/{TENANT}/oauth2/v2.0/token") == ("token", TENANT)
    assert azure_signin.route(f"/{TENANT}/v2.0/.well-known/openid-configuration") == (
        "config",
        TENANT,
    )
    assert azure_signin.route(f"/{TENANT}/discovery/v2.0/keys") == ("keys", TENANT)
    assert azure_signin.route(f"/{TENANT}/oauth2/v2.0/authorize/extra") is None
    assert azure_signin.route("/v1.0/applications") is None
    assert azure_signin.route(f"/{TENANT}/oauth2/v2.0/logout") == ("logout", TENANT)
    assert azure_signin.route("/oidc/userinfo") == ("userinfo", "")
    assert azure_signin.route("/oidc/userinfo/x") is None


def test_pkce_accepts_only_the_matching_verifier() -> None:
    verifier = "a" * 43
    assert pkce_ok(verifier, _challenge(verifier))
    assert not pkce_ok("b" * 43, _challenge(verifier))
    assert not pkce_ok("a" * 42, _challenge("a" * 42))
    assert not pkce_ok("a" * 42 + "é", _challenge("x"))


def test_scopes_accept_openid_and_graph_only() -> None:
    assert azure_scopes.parse("openid offline_access User.Read") == [
        "User.Read",
        "offline_access",
        "openid",
    ]
    assert azure_scopes.parse("https://graph.microsoft.com/Mail.Read") == [
        "https://graph.microsoft.com/Mail.Read"
    ]
    assert azure_scopes.parse("api://other/read") is None
    assert azure_scopes.parse("https://graph.microsoft.com/") is None
    assert azure_scopes.parse("") is None
    assert azure_scopes.parse(None) is None


def test_audience_is_graph_only_with_a_graph_scope() -> None:
    assert azure_scopes.audience(["openid", "offline_access"]) is None
    assert azure_scopes.audience(["User.Read", "openid"]) == "https://graph.microsoft.com"


def test_pages_escape_every_value() -> None:
    page = azure_pages.password("/x", 'tok"en', "<b>mail</b>", "<i>bad</i>")
    body = bytes(page.body).decode()
    assert "<b>mail</b>" not in body
    assert "&lt;b&gt;mail&lt;/b&gt;" in body
    assert "&lt;i&gt;bad&lt;/i&gt;" in body
    assert "tok&quot;en" in body


def test_pages_send_no_store_headers() -> None:
    page = azure_pages.locked()
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["x-frame-options"] == "DENY"


def test_oauth_errors_are_json_with_the_name() -> None:
    reply = oauth_error("slow_down", "Poll less often.")
    assert reply.status_code == 400
    assert reply.headers["cache-control"] == "no-store"
    assert b'"error": "slow_down"' in reply.body or b'"error":"slow_down"' in reply.body
