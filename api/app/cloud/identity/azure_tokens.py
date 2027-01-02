"""The token address of the sign-in of people, the tokens it gives out, and the discovery and key
addresses a client reads first.

The ID and access tokens are RS256 JWTs signed with our own key `identity-azure`, whose public half
is served at the keys address. A refresh token is random, kept as its SHA-256 digest, and replaced
each time it is used. Errors are the OAuth names with a plain sentence, as a token address sends
them.
"""

import base64
import hashlib
import hmac
import json
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qsl

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from sqlalchemy import select
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call
from app.cloud.identity import azure_scopes as scopes_rules
from app.cloud.identity import azure_token
from app.cloud.identity.settings_azure import IdentityAzureSettings
from app.cloud.identity.tables_azure import EntraApp, EntraUser
from app.cloud.identity.tables_azure_signin import EntraAuthCode, EntraRefresh
from app.cloud.topics import signing

KEY_NAME = "identity-azure"
CODE_SECONDS = 60
NO_STORE = {"cache-control": "no-store", "pragma": "no-cache"}


def hash_of(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def form_of(body: bytes) -> dict[str, str]:
    return dict(parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True))


def issuer(settings: Any, tenant: str) -> str:
    return f"{auth.public_url(settings)}/{tenant}/v2.0"


def tenant_ok(call: Call, tenant: str) -> bool:
    """This server has one tenant. Other names (common, organizations, other ids) are refused."""
    return tenant == auth.azure_tenant(call.settings)


def json_response(data: dict[str, Any], status: int = 200) -> Response:
    return Response(json.dumps(data), status, headers=NO_STORE, media_type="application/json")


def oauth_error(error: str, description: str, status: int = 400) -> Response:
    return json_response({"error": error, "error_description": description}, status)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _kid(public_der: bytes) -> str:
    return hashlib.sha1(public_der).hexdigest()


async def _signing(call: Call) -> tuple[Any, str]:
    private = await signing.private_key(call.session, call.settings, KEY_NAME)
    der = private.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private, _kid(der)


async def _jwt(call: Call, claims: dict[str, Any]) -> str:
    private, kid = await _signing(call)
    header = {"alg": "RS256", "kid": kid, "typ": "JWT"}
    head = _b64(json.dumps(header, separators=(",", ":")).encode())
    body = _b64(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
    signature = signing.sign_rsa(private, f"{head}.{body}".encode(), "sha256")
    return f"{head}.{body}.{_b64(signature)}"


def pkce_ok(verifier: str, challenge: str) -> bool:
    """S256 only: the challenge must be the encoded SHA-256 of the verifier (RFC 7636, section
    4.6)."""
    if not 43 <= len(verifier) <= 128:
        return False
    try:
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(_b64(digest), challenge)


async def _new_refresh(call: Call, user: EntraUser, client_id: str, scope: str) -> str:
    token = secrets.token_urlsafe(48)
    call.session.add(
        EntraRefresh(
            token_hash=hash_of(token),
            user_id=user.id,
            client_id=client_id,
            scope=scope,
            created_at=call.now,
            expires_at=call.now
            + timedelta(days=IdentityAzureSettings().identity_azure_refresh_days),
        )
    )
    await call.session.flush()
    return token


async def issue(
    call: Call, tenant: str, user: EntraUser, client_id: str, scopes: list[str], nonce: str | None
) -> dict[str, Any]:
    """The answer of a token address: an access token, and an ID token and a refresh token when
    the scopes ask for them. Refresh tokens are made only for `offline_access`."""
    now = int(call.now.timestamp())
    life = call.settings.identity_azure_token_seconds
    base = issuer(call.settings, tenant)
    access_claims = {
        "aud": scopes_rules.audience(scopes) or client_id,
        "iss": base,
        "iat": now,
        "nbf": now,
        "exp": now + life,
        "sub": user.id,
        "oid": user.id,
        "tid": tenant,
        "appid": client_id,
        "upn": user.user_principal_name,
        "ver": "2.0",
        "scp": " ".join(scope for scope in scopes if not scopes_rules.is_openid(scope)),
        # Every scope asked, so that the UserInfo address can tell whether openid was granted.
        "scope": scopes_rules.text_of(scopes),
    }
    answer: dict[str, Any] = {
        "token_type": "Bearer",
        "scope": scopes_rules.text_of(scopes),
        "expires_in": life,
        "access_token": await _jwt(call, access_claims),
    }
    if "openid" in scopes:
        id_claims: dict[str, Any] = {
            "aud": client_id,
            "iss": base,
            "iat": now,
            "nbf": now,
            "exp": now + life,
            "sub": user.id,
            "oid": user.id,
            "tid": tenant,
            "name": user.display_name,
            "preferred_username": user.user_principal_name,
            "ver": "2.0",
        }
        if nonce:
            id_claims["nonce"] = nonce
        answer["id_token"] = await _jwt(call, id_claims)
    if "offline_access" in scopes:
        answer["refresh_token"] = await _new_refresh(
            call, user, client_id, scopes_rules.text_of(scopes)
        )
    return answer


async def _usable_user(call: Call, user_id: str) -> EntraUser | None:
    user = await call.session.get(EntraUser, user_id)
    return user if user is not None and user.account_enabled else None


async def _check_secret(call: Call, client_id: str, form: dict[str, str]) -> Response | None:
    """A confidential client that sends its secret must send the right one. Not sending it is
    allowed; PKCE is what protects the code then (see the docs)."""
    given = form.get("client_secret")
    if not given:
        return None
    app = (
        await call.session.execute(select(EntraApp).where(EntraApp.app_id == client_id))
    ).scalar_one_or_none()
    if app is None or not await azure_token._secret_matches(call, app.id, given.encode()):
        return oauth_error("invalid_client", "The client secret is not right.", 401)
    return None


async def authorization_code(call: Call, tenant: str, form: dict[str, str]) -> Response:
    """Redeems a code once, with its PKCE verifier, for the tokens of the sign-in it came from."""
    code, client_id = form.get("code", ""), form.get("client_id", "")
    redirect_uri, verifier = form.get("redirect_uri", ""), form.get("code_verifier", "")
    if not code or not client_id or not redirect_uri or not verifier:
        return oauth_error(
            "invalid_request", "Send the code, client_id, redirect_uri and code_verifier."
        )
    row = await call.session.get(EntraAuthCode, hash_of(code), with_for_update=True)
    bad = (
        row is None
        or row.used
        or row.expires_at <= call.now
        or row.client_id != client_id
        or row.redirect_uri != redirect_uri
        or not pkce_ok(verifier, row.code_challenge)
    )
    if bad:
        return oauth_error(
            "invalid_grant", "The authorization code is not valid, or it has expired."
        )
    assert row is not None
    if (refused := await _check_secret(call, client_id, form)) is not None:
        return refused
    user = await _usable_user(call, row.user_id)
    if user is None:
        return oauth_error("invalid_grant", "The account of this code is disabled or gone.")
    row.used = True
    scopes = scopes_rules.parse(row.scope) or []
    return json_response(await issue(call, tenant, user, client_id, scopes, row.nonce))


async def refresh(call: Call, tenant: str, form: dict[str, str]) -> Response:
    """Trades a refresh token for new tokens. The old refresh token is removed, so it works once."""
    token, client_id = form.get("refresh_token", ""), form.get("client_id", "")
    if not token or not client_id:
        return oauth_error("invalid_request", "Send the refresh_token and client_id.")
    row = await call.session.get(EntraRefresh, hash_of(token), with_for_update=True)
    if row is None or row.client_id != client_id or row.expires_at <= call.now:
        return oauth_error("invalid_grant", "The refresh token is not valid. Sign in again.")
    user = await _usable_user(call, row.user_id)
    if user is None:
        return oauth_error("invalid_grant", "The account of this token is disabled or gone.")
    granted = set(row.scope.split())
    scopes = sorted(granted)
    if form.get("scope"):
        asked = scopes_rules.parse(form["scope"])
        if asked is None or not set(asked) <= granted:
            return oauth_error(
                "invalid_scope", "The scope must be part of the one the token was given for."
            )
        scopes = asked
    if (refused := await _check_secret(call, client_id, form)) is not None:
        return refused
    await call.session.delete(row)
    return json_response(await issue(call, tenant, user, client_id, scopes, None))


async def discovery(call: Call, tenant: str) -> Response:
    """The OpenID configuration: the addresses a client needs, all on this server."""
    if not tenant_ok(call, tenant):
        return oauth_error("not_found", "This server has no such tenant.", 404)
    base = auth.public_url(call.settings)
    path = f"{base}/{tenant}"
    return json_response(
        {
            "issuer": f"{path}/v2.0",
            "authorization_endpoint": f"{path}/oauth2/v2.0/authorize",
            "token_endpoint": f"{path}/oauth2/v2.0/token",
            "device_authorization_endpoint": f"{path}/oauth2/v2.0/devicecode",
            "jwks_uri": f"{path}/discovery/v2.0/keys",
            # The UserInfo address is on this server, not on Graph's host as Entra has it.
            "userinfo_endpoint": f"{base}/oidc/userinfo",
            "end_session_endpoint": f"{path}/oauth2/v2.0/logout",
            "response_types_supported": ["code"],
            "response_modes_supported": ["query", "fragment", "form_post"],
            "grant_types_supported": [
                "authorization_code",
                "refresh_token",
                "urn:ietf:params:oauth:grant-type:device_code",
                "client_credentials",
            ],
            "subject_types_supported": ["pairwise"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "none"],
            "scopes_supported": sorted(scopes_rules.OPENID) + ["User.Read"],
            "claims_supported": [
                "sub",
                "oid",
                "tid",
                "name",
                "preferred_username",
                "email",
                "nonce",
            ],
        }
    )


async def keys(call: Call, tenant: str) -> Response:
    """The public key of the tokens, as a JSON Web Key Set."""
    if not tenant_ok(call, tenant):
        return oauth_error("not_found", "This server has no such tenant.", 404)
    private, kid = await _signing(call)
    return json_response({"keys": [signing.jwk(private.public_key(), kid)]})


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _invalid_token() -> Response:
    body = {"error": "invalid_token", "error_description": "The access token is not valid."}
    headers = NO_STORE | {"www-authenticate": 'Bearer error="invalid_token"'}
    return Response(json.dumps(body), 401, headers=headers, media_type="application/json")


async def _claims_of(call: Call, token: str) -> dict[str, Any] | None:
    """The claims of one of our access tokens, when its RS256 signature, key, tenant, issuer and
    times
    all hold. The signature is checked with the public half of our own key; nothing here is our own
    crypto."""
    head, _, rest = token.partition(".")
    body, _, sig = rest.partition(".")
    if not head or not body or not sig or "." in sig:
        return None
    try:
        header = json.loads(_unb64(head))
        claims = json.loads(_unb64(body))
        signature = _unb64(sig)
    except ValueError:  # includes binascii and Unicode errors
        return None
    if not isinstance(header, dict) or not isinstance(claims, dict):
        return None
    private, kid = await _signing(call)
    if header.get("alg") != "RS256" or header.get("kid") != kid:
        return None
    try:
        private.public_key().verify(
            signature, f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256()
        )
    except InvalidSignature:
        return None
    tenant = claims.get("tid")
    if (
        not isinstance(tenant, str)
        or tenant != auth.azure_tenant(call.settings)
        or claims.get("iss") != issuer(call.settings, tenant)
    ):
        return None
    now = int(call.now.timestamp())
    if not isinstance(claims.get("exp"), int) or claims["exp"] <= now:
        return None
    if "nbf" in claims and (not isinstance(claims["nbf"], int) or claims["nbf"] > now):
        return None
    return claims


async def userinfo(call: Call) -> Response:
    """The UserInfo address: the claims of the person whose access token is sent. It needs `openid`
    in the token's scope; `profile` adds the name and `email` adds the mail address, as Entra gives
    them."""
    if call.request.method.upper() not in ("GET", "POST"):
        return oauth_error("invalid_request", "Use GET or POST.", 405)
    token = auth.bearer(call.request.headers)
    claims = await _claims_of(call, token) if token else None
    scope = claims.get("scope") if claims else None
    words = scope.split() if isinstance(scope, str) else []
    if claims is None or "openid" not in words:
        return _invalid_token()
    user = await _usable_user(call, str(claims.get("sub", "")))
    if user is None:
        return _invalid_token()
    body: dict[str, Any] = {"sub": user.id}
    if "profile" in words:
        body["name"] = user.display_name
    if "email" in words:
        body["email"] = user.user_principal_name
    return json_response(body)
