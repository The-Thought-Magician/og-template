# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs Microsoft's own client library (msal, the Microsoft Authentication Library for Python)
against
a running server with the Entra sign-in on. msal is not a project dependency: install it only for
this run, in a folder of its own, and do not add it to pyproject.toml.

Set these first, for a server started with IDENTITY_AZURE_ENABLED=true and a tenant of its own:

- LIVE_ENTRA_URL: the address of the server, for example http://127.0.0.1:8443.
- LIVE_ENTRA_TENANT: the tenant id the server prints for itself (it is not a real tenant).
- LIVE_ENTRA_CLIENT_ID: an application registered on the server, with LIVE_ENTRA_REDIRECT as one of
  its redirect addresses.
- LIVE_ENTRA_REDIRECT: that exact redirect address, for example http://localhost:8400/callback.

The steps that need a person's password and an authenticator code are not scripted here: they are
run by hand, once, in a browser. This script checks the addresses a client reads first, the device
code request and its polling, and the refusal of an authorize request without PKCE.
"""

import os

import httpx

URL = os.environ.get("LIVE_ENTRA_URL", "")
TENANT = os.environ.get("LIVE_ENTRA_TENANT", "")
CLIENT_ID = os.environ.get("LIVE_ENTRA_CLIENT_ID", "")
REDIRECT = os.environ.get("LIVE_ENTRA_REDIRECT", "")


def _authority() -> str:
    return f"{URL}/{TENANT}"


def test_discovery_and_keys_are_served() -> None:
    config = httpx.get(f"{_authority()}/v2.0/.well-known/openid-configuration", timeout=10).json()
    assert config["issuer"] == f"{_authority()}/v2.0"
    assert "device_authorization_endpoint" in config
    keys = httpx.get(config["jwks_uri"], timeout=10).json()
    assert keys["keys"][0]["alg"] == "RS256"


def test_msal_reads_the_discovery_address() -> None:
    import msal

    app = msal.ConfidentialClientApplication(
        CLIENT_ID,
        authority=_authority(),
        client_credential="not-used-here",
        instance_discovery=False,
    )
    assert app.authority.authorization_endpoint.startswith(_authority())


def test_device_code_request_and_poll_are_pending() -> None:
    reply = httpx.post(
        f"{_authority()}/oauth2/v2.0/devicecode",
        data={"client_id": CLIENT_ID, "scope": "openid offline_access User.Read"},
        timeout=10,
    ).json()
    assert reply["user_code"] and reply["device_code"]
    assert reply["expires_in"] == 900
    poll = httpx.post(
        f"{_authority()}/oauth2/v2.0/token",
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": CLIENT_ID,
            "device_code": reply["device_code"],
        },
        timeout=10,
    ).json()
    assert poll["error"] == "authorization_pending"


def test_authorize_without_pkce_goes_back_with_an_error() -> None:
    response = httpx.get(
        f"{_authority()}/oauth2/v2.0/authorize",
        params={
            "client_id": CLIENT_ID,
            "response_type": "code",
            "redirect_uri": REDIRECT,
            "scope": "openid",
        },
        follow_redirects=False,
        timeout=10,
    )
    assert response.status_code == 302
    assert "error=invalid_request" in response.headers["location"]
