"""The token service: ID tokens signed with the server's own RSA key, refresh tokens, the
certificate
and key addresses, and the custom tokens a service account signs.

An ID token is RS256 with a `kid`, as the cloud's are. Its issuer is `https://securetoken.google.com/<project>`,
and its audience is the project. The key is the server's signing key `identity-google`, made by the
signing module and kept encrypted; the certificate of that key is served at the cloud's own
x509 address, and its JWK at our own JWK address.
"""

import base64
import hashlib
import json
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlalchemy import select

from app.cloud.call import Call
from app.cloud.identity.google_projects import Ctx
from app.cloud.identity.google_values import refusal
from app.cloud.identity.tables_google import CloudIdentityRefresh, CloudIdentityUser
from app.cloud.topics import signing
from app.models import CloudKey

KEY_NAME = "identity-google"
ID_LIFETIME = timedelta(hours=1)
ISSUER = "https://securetoken.google.com/"
CUSTOM_AUDIENCE = (
    "https://identitytoolkit.googleapis.com/google.identity.identitytoolkit.v1.IdentityToolkit"
)
CERT_SUBJECT = "securetoken@system.gserviceaccount.com"
RESERVED = frozenset(
    {
        "iss",
        "aud",
        "sub",
        "iat",
        "exp",
        "auth_time",
        "user_id",
        "email",
        "email_verified",
        "firebase",
        "uid",
        "nbf",
        "azp",
        "at_hash",
        "acr",
        "amr",
        "jti",
        "nonce",
    }
)
SKEW = 300


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_of(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def kid_of(private: rsa.RSAPrivateKey) -> str:
    der = private.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha1(der).hexdigest()


async def _signing(call: Call) -> tuple[rsa.RSAPrivateKey, str]:
    private = await signing.private_key(call.session, call.settings, KEY_NAME)
    return private, kid_of(private)


async def id_token(call: Call, project: str, user: CloudIdentityUser, sign_in: str) -> str:
    """An ID token for the account, signed now. Custom claims of the account are added, except
    the names the cloud keeps for itself."""
    private, kid = await _signing(call)
    now = int(call.now.timestamp())
    claims: dict[str, Any] = {k: v for k, v in user.custom_attributes.items() if k not in RESERVED}
    identities: dict[str, Any] = {}
    if user.email:
        identities["email"] = [user.email]
    claims |= {
        "iss": ISSUER + project,
        "aud": project,
        "iat": now,
        "exp": now + int(ID_LIFETIME.total_seconds()),
        "auth_time": now,
        "user_id": user.local_id,
        "sub": user.local_id,
        "email": user.email,
        "email_verified": bool(user.email_verified),
        "firebase": {"identities": identities, "sign_in_provider": sign_in},
    }
    claims = {k: v for k, v in claims.items() if v is not None}
    header = {"alg": "RS256", "kid": kid, "typ": "JWT"}
    signing_input = (
        _b64(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
    )
    signature = signing.sign_rsa(private, signing_input.encode(), "sha256")
    return f"{signing_input}.{_b64(signature)}"


async def new_refresh(call: Call, project: str, local_id: str) -> str:
    """A refresh token for the account. Only its hash is written."""
    token = secrets.token_urlsafe(48)
    call.session.add(
        CloudIdentityRefresh(
            token_hash=hash_of(token), project=project, local_id=local_id, created_at=call.now
        )
    )
    await call.session.flush()
    return token


async def session_for(
    call: Call, project: str, user: CloudIdentityUser, sign_in: str
) -> dict[str, Any]:
    """The answer of a sign-in: the ID token and the refresh token, as the client reads them."""
    refresh = await new_refresh(call, project, user.local_id)
    token = await id_token(call, project, user, sign_in)
    return {
        "kind": "identitytoolkit#VerifyPasswordResponse",
        "localId": user.local_id,
        "email": user.email,
        "displayName": user.display_name or "",
        "idToken": token,
        "registered": True,
        "refreshToken": refresh,
        "expiresIn": str(int(ID_LIFETIME.total_seconds())),
    }


async def refresh(call: Call, ctx: Ctx) -> dict[str, Any]:
    """The token service: a refresh token in a form body gives a new ID token."""
    form = parse_qs(ctx.raw.decode("utf-8", "replace"), keep_blank_values=False)
    if form.get("grant_type") != ["refresh_token"]:
        raise refusal("INVALID_GRANT_TYPE", "grant_type must be refresh_token.")
    token = (form.get("refresh_token") or [""])[0]
    if not token or len(token) > 512:
        raise refusal("MISSING_REFRESH_TOKEN", "Send the refresh token.")
    row = await call.session.get(CloudIdentityRefresh, hash_of(token))
    if ctx.project is None or row is None or row.project != ctx.project.project:
        raise refusal("INVALID_REFRESH_TOKEN", "The refresh token is not valid.", 400)
    user = await call.session.get(CloudIdentityUser, (row.project, row.local_id))
    if user is None or user.disabled:
        raise refusal("USER_DISABLED", "The account is disabled or gone.", 400)
    if user.valid_since and row.created_at.timestamp() < user.valid_since:
        raise refusal("TOKEN_EXPIRED", "The session was ended. Sign in again.", 400)
    new_id = await id_token(call, ctx.project.project, user, "password")
    return {
        "access_token": new_id,
        "expires_in": str(int(ID_LIFETIME.total_seconds())),
        "token_type": "Bearer",
        "refresh_token": token,
        "id_token": new_id,
        "user_id": user.local_id,
        "project_id": ctx.project.project,
    }


async def certificates(call: Call, ctx: Ctx) -> dict[str, Any]:
    """The certificate of the key, by its id, as the cloud's x509 address gives them."""
    del ctx
    _, kid = await _signing(call)
    pem = await signing.certificate_pem(call.session, call.settings, KEY_NAME, CERT_SUBJECT)
    return {kid: pem}


async def jwks(call: Call, ctx: Ctx) -> dict[str, Any]:
    """Our own JWKS address: the same key as a JSON Web Key set."""
    del ctx
    private, kid = await _signing(call)
    return {"keys": [signing.jwk(private.public_key(), kid)]}


def _custom_public(key: CloudKey) -> rsa.RSAPublicKey:
    assert key.public_key is not None
    loaded = serialization.load_pem_public_key(key.public_key.encode())
    if not isinstance(loaded, rsa.RSAPublicKey):
        raise refusal("INVALID_CUSTOM_TOKEN", "The service account key is not RSA.")
    return loaded


async def custom_token(call: Call, token: str) -> tuple[str, CloudKey]:
    """Checks a custom token of a service account of ours. Returns its uid and the key. Raises
    Refused with the cloud's sentence when the token is not one that may sign in."""
    try:
        header_text, claims_text, sig_text = token.split(".")
        header = json.loads(_unb64(header_text))
        claims = json.loads(_unb64(claims_text))
        signature = _unb64(sig_text)
    except (ValueError, TypeError):
        raise refusal("INVALID_CUSTOM_TOKEN", "The custom token cannot be read.") from None
    if not isinstance(header, dict) or header.get("alg") != "RS256":
        raise refusal("INVALID_CUSTOM_TOKEN", "Only RS256 custom tokens are accepted.")
    if not isinstance(claims, dict):
        raise refusal("INVALID_CUSTOM_TOKEN", "The custom token has no claims.")
    email = claims.get("iss")
    rows = (
        (
            await call.session.execute(
                select(CloudKey).where(
                    CloudKey.cloud == "google",
                    CloudKey.settings["client_email"].as_string() == str(email),
                )
            )
        )
        .scalars()
        .all()
    )
    if len(rows) != 1:
        raise refusal(
            "INVALID_CUSTOM_TOKEN", "The service account of this token is not known here."
        )
    key = rows[0]
    if claims.get("sub", email) != email or claims.get("aud") != CUSTOM_AUDIENCE:
        raise refusal("INVALID_CUSTOM_TOKEN", "The custom token was not made for this service.")
    issued, expires, uid = claims.get("iat"), claims.get("exp"), claims.get("uid")
    if not isinstance(issued, int) or not isinstance(expires, int):
        raise refusal("INVALID_CUSTOM_TOKEN", "The custom token has no valid times.")
    if not 0 < expires - issued <= 3600:
        raise refusal("INVALID_CUSTOM_TOKEN", "A custom token lives for one hour at most.")
    now = call.now.timestamp()
    if issued > now + SKEW or now >= expires:
        raise refusal("INVALID_CUSTOM_TOKEN", "The custom token is not valid now.")
    if not isinstance(uid, str) or not 0 < len(uid) <= 128:
        raise refusal(
            "INVALID_CUSTOM_TOKEN", "The custom token needs a uid of 1 to 128 characters."
        )
    try:
        _custom_public(key).verify(
            signature, f"{header_text}.{claims_text}".encode(), padding.PKCS1v15(), hashes.SHA256()
        )
    except InvalidSignature:
        raise refusal(
            "INVALID_CUSTOM_TOKEN", "The custom token's signature does not match."
        ) from None
    return uid, key


async def verified_claims(call: Call, project: str, token: str) -> dict[str, Any]:
    """The claims of an ID token this server signed for the project. Raises Refused when it is not
    ours, is for another project, or has run out."""
    try:
        header_text, claims_text, sig_text = token.split(".")
        header = json.loads(_unb64(header_text))
        claims = json.loads(_unb64(claims_text))
        signature = _unb64(sig_text)
    except (ValueError, TypeError):
        raise refusal("INVALID_ID_TOKEN", "The ID token cannot be read.") from None
    private, kid = await _signing(call)
    if not isinstance(header, dict) or header.get("alg") != "RS256" or header.get("kid") != kid:
        raise refusal("INVALID_ID_TOKEN", "The ID token was not signed by this server.")
    try:
        private.public_key().verify(
            signature, f"{header_text}.{claims_text}".encode(), padding.PKCS1v15(), hashes.SHA256()
        )
    except InvalidSignature:
        raise refusal("INVALID_ID_TOKEN", "The ID token's signature does not match.") from None
    if not isinstance(claims, dict) or claims.get("aud") != project:
        raise refusal("INVALID_ID_TOKEN", "The ID token is for another project.")
    if claims.get("iss") != ISSUER + project:
        raise refusal("INVALID_ID_TOKEN", "The ID token has the wrong issuer.")
    now = int(call.now.timestamp())
    expires, issued = claims.get("exp"), claims.get("iat")
    if not isinstance(expires, int) or not isinstance(issued, int):
        raise refusal("INVALID_ID_TOKEN", "The ID token has no valid times.")
    if expires <= now:
        raise refusal("TOKEN_EXPIRED", "The ID token has expired. Sign in again.")
    if issued > now + SKEW:
        raise refusal("INVALID_ID_TOKEN", "The ID token is dated in the future.")
    return claims
