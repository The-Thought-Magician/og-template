"""Access keys and the sign-in checks of the four clouds.

Amazon checks Signature Version 4. Google checks a signed JWT of a service account, or a token our
token address gave out. Azure checks a token our token address gave out. Oracle checks its HTTP
signature. A key is limited to queues, schedule groups and secrets whose names start with its
prefixes.
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import tokens
from app.cloud.call import Call, Refused
from app.cloud.errors import CloudError
from app.config import Settings
from app.models import CloudKey
from app.platforms.aws import sign

# Amazon refuses a request signed more than this long ago or ahead.
SKEW = timedelta(minutes=15)
AUTHORIZATION = re.compile(
    r"AWS4-HMAC-SHA256 Credential=([^/,\s]+)/(\d{8})/([a-z0-9-]+)/([a-z0-9-]+)/aws4_request,"
    r" *SignedHeaders=([a-z0-9;-]+), *Signature=([0-9a-f]{64})"
)
# The audience the official Google client puts in a grant, whatever token address it was given.
GOOGLE_GRANT_AUDIENCE = "https://oauth2.googleapis.com/token"
GOOGLE_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
GRANT_TYPE = "urn:ietf:params:oauth:grant-type:jwt-bearer"
AZURE_AUDIENCE = "https://vault.azure.net"
AZURE_SCOPE = "https://vault.azure.net/.default"
# Azure Resource Manager: the network and SQL calls check it (azure_arm_caller,
# azure_management_caller).
ARM_AUDIENCE = "https://management.azure.com"
ARM_SCOPE = "https://management.azure.com/.default"
ARM_AUDIENCES = frozenset({ARM_AUDIENCE, f"{ARM_AUDIENCE}/"})
# The scopes an Entra client may ask for, each with the one audience its token is for. A token
# for one audience is refused by the others, because each caller checks its own audience.
AZURE_AUDIENCES = {
    AZURE_SCOPE: AZURE_AUDIENCE,
    "https://storage.azure.com/.default": "https://storage.azure.com",
    "https://servicebus.azure.net/.default": "https://servicebus.azure.net",
    # The monitor's APIs: each token is for one of them, and the monitor checks its own audience.
    "https://monitor.azure.com/.default": "https://monitor.azure.com",
    "https://api.loganalytics.io/.default": "https://api.loganalytics.io",
    "https://metrics.monitor.azure.com/.default": "https://metrics.monitor.azure.com",
    "https://monitoring.azure.com/.default": "https://monitoring.azure.com/",
    "https://management.azure.com/.default": "https://management.azure.com/",
    # The mail calls and the Azure OpenAI calls (app/cloud/mailai). Not confirmed: the scope and
    # the audience are as the mailai parts check them, until a live client confirms them.
    "https://communication.azure.com/clients/.default": "https://communication.azure.com/clients",
    "https://cognitiveservices.azure.com/.default": "https://cognitiveservices.azure.com",
    # Cosmos DB for NoSQL (app/cloud/data/azure_cosmos_auth.py).
    "https://cosmos.azure.com/.default": "https://cosmos.azure.com",
    # Microsoft Graph: the identity part answers this scope at the token address (azure_token.py)
    # before the vault's rules read this table, so a vault key does not get a Graph token here.
    "https://graph.microsoft.com/.default": "https://graph.microsoft.com",
}
# The key kinds of Azure: ours (vault, bus and monitor), and the mail and AI keys. A mail or AI
# key gets a token only for its own audience, so it cannot read a secret or a queue.
AZURE_KINDS = frozenset({"azure", "azure-mail", "azure-ai"})
KIND_AUDIENCE = {
    "azure-mail": "https://communication.azure.com/clients",
    "azure-ai": "https://cognitiveservices.azure.com",
}
# Oracle refuses a request whose date is more than this far from its clock.
OCI_SKEW = timedelta(minutes=5)
OCI_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
OCI_HEADERS = frozenset({"(request-target)", "host"})
OCI_BODY_HEADERS = frozenset({"content-length", "content-type", "x-content-sha256"})


def azure_tenant(settings: Settings) -> str:
    """The one tenant of this server. The client takes it from the challenge, which comes before
    any sign-in, and refuses a tenant other than its own. So it cannot be one per key."""
    digest = hmac.new(server_secret(settings).encode(), b"azure tenant", hashlib.sha256).digest()
    return str(uuid.UUID(bytes=digest[:16], version=4))


class SignInError(Exception):
    """A token address refused. `error` is the OAuth error name, and it is sent as it is."""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(error, description, status)
        self.error = error
        self.description = description
        self.status = status


@dataclass(frozen=True)
class Caller:
    key_id: str
    queue_prefix: str | None
    group_prefix: str | None
    cloud: str = "amazon"
    secret_prefix: str | None = None
    monitor_prefix: str | None = None
    # The From addresses this key may send from (`--mail PREFIX`). None: it may send none.
    mail_prefix: str | None = None
    # The model names this key may use (`--ai PREFIX`). None: it may use none.
    ai_prefix: str | None = None
    # The app user whose daily AI limit pays for the key's requests (`--ai-user EMAIL`).
    ai_user_id: uuid.UUID | None = None
    # The table name prefix this key may use (`--dynamodb PREFIX`, and the other data options).
    table_prefix: str | None = None
    # The name prefix of the SQL services (`--sql PREFIX`). None: the key may use no SQL service.
    # It is last, so the positional calls above stay as they are.
    sql_prefix: str | None = None
    # The name prefix of the identity calls (`--identity PREFIX`). None: the key may use none.
    identity_prefix: str | None = None
    # The compute names (`--functions`, `--cloudrun`, `--containers`, `--vms`, `--registry`). None:
    # none.
    # They are last, for the same reason as the SQL one.
    function_prefix: str | None = None
    run_prefix: str | None = None
    container_prefix: str | None = None
    vm_prefix: str | None = None
    registry_prefix: str | None = None
    # The name prefix of the network calls (`--network PREFIX`). None: the key may use no name.
    network_prefix: str | None = None

    def may_use_table(self, name: str) -> bool:
        return self.table_prefix is not None and name.startswith(self.table_prefix)

    def may_use_model(self, name: str) -> bool:
        return self.ai_prefix is not None and name.startswith(self.ai_prefix)

    def may_use_queue(self, name: str) -> bool:
        return self.queue_prefix is not None and name.startswith(self.queue_prefix)

    def may_use_group(self, name: str) -> bool:
        return self.group_prefix is not None and name.startswith(self.group_prefix)

    def may_use_secret(self, name: str) -> bool:
        return self.secret_prefix is not None and name.startswith(self.secret_prefix)

    def may_use_monitor(self, name: str) -> bool:
        return self.monitor_prefix is not None and name.startswith(self.monitor_prefix)

    def may_use_identity(self, name: str) -> bool:
        return self.identity_prefix is not None and name.startswith(self.identity_prefix)

    def may_use_network(self, name: str) -> bool:
        return self.network_prefix is not None and name.startswith(self.network_prefix)


def box(secret: str) -> Fernet:
    """Encrypts access key secrets with CLOUD_SECRET, which is not in the database."""
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def server_secret(settings: Settings) -> str:
    if settings.cloud_secret is None:
        raise ValueError("Set CLOUD_SECRET, a long random value that encrypts the access keys.")
    return settings.cloud_secret.get_secret_value()


def public_url(settings: Settings) -> str:
    """The address the cloud clients reach us at. Key files, challenges and ids show it."""
    if settings.cloud_public_url:
        return settings.cloud_public_url.rstrip("/")
    scheme = "https" if settings.cloud_tls_cert else "http"
    return f"{scheme}://127.0.0.1:{settings.cloud_port}"


async def add_key(
    session: AsyncSession,
    server_secret: str,
    queue_prefix: str | None,
    group_prefix: str | None,
    key_id: str | None = None,
    key_secret: str | None = None,
    secret_prefix: str | None = None,
    monitor_prefix: str | None = None,
    *,
    mail_prefix: str | None = None,
    ai_prefix: str | None = None,
    ai_user_id: uuid.UUID | None = None,
    table_prefix: str | None = None,
    sql_prefix: str | None = None,
    identity_prefix: str | None = None,
    function_prefix: str | None = None,
    container_prefix: str | None = None,
    registry_prefix: str | None = None,
    network_prefix: str | None = None,
) -> tuple[str, str]:
    key_id = key_id or "AKIA" + secrets.token_hex(8).upper()
    key_secret = key_secret or secrets.token_urlsafe(30)
    session.add(
        CloudKey(
            id=key_id,
            secret=box(server_secret).encrypt(key_secret.encode()),
            queue_prefix=queue_prefix,
            group_prefix=group_prefix,
            cloud="amazon",
            secret_prefix=secret_prefix,
            monitor_prefix=monitor_prefix,
            mail_prefix=mail_prefix,
            ai_prefix=ai_prefix,
            ai_user_id=ai_user_id,
            table_prefix=table_prefix,
            sql_prefix=sql_prefix,
            identity_prefix=identity_prefix,
            function_prefix=function_prefix,
            container_prefix=container_prefix,
            registry_prefix=registry_prefix,
            network_prefix=network_prefix,
        )
    )
    return key_id, key_secret


async def authenticate(
    session: AsyncSession,
    *,
    method: str,
    path: str,
    query: str,
    headers: Mapping[str, str],
    body: bytes,
    service: str,
    region: str,
    server_secret: str,
    now: datetime,
) -> Caller:
    """`path` and `query` are as sent, still percent-encoded. Header names are in lower case."""
    if service == "scheduler":
        unknown, mismatch = "UnrecognizedClientException", "InvalidSignatureException"
    else:
        unknown, mismatch = "InvalidClientTokenId", "SignatureDoesNotMatch"
    header = headers.get("authorization")
    if not header:
        raise CloudError("MissingAuthenticationToken", "The request is not signed.")
    found = AUTHORIZATION.fullmatch(header)
    if found is None:
        raise CloudError(mismatch, "Only a Signature Version 4 Authorization header is accepted.")
    key_id, date, key_region, key_service, names, signature = found.groups()
    signed = names.split(";")
    if "host" not in signed or "x-amz-date" not in signed:
        raise CloudError(mismatch, "The host and x-amz-date headers must be signed.")
    # Such as x-amz-target, which names the operation: unsigned, anyone could change it.
    if any(name.startswith("x-amz-") and name not in signed for name in headers):
        raise CloudError(mismatch, "Every x-amz- header must be signed.")
    try:
        when = datetime.strptime(headers.get("x-amz-date", ""), "%Y%m%dT%H%M%SZ")
        when = when.replace(tzinfo=UTC)
    except ValueError:
        raise CloudError(mismatch, "x-amz-date is missing or not a date.") from None
    if abs(now - when) > SKEW:
        raise CloudError(mismatch, "Signature expired: the request's date is too far from now.")
    if date != f"{when:%Y%m%d}" or key_region != region or key_service != service:
        raise CloudError(mismatch, f"The signature's scope must be for {service} in {region}.")
    key = await session.get(CloudKey, key_id)
    if key is None or key.cloud != "amazon" or key.secret is None:
        raise CloudError(unknown, "The security token included in the request is invalid.")
    try:
        key_secret = box(server_secret).decrypt(key.secret).decode()
    except InvalidToken:
        raise CloudError(unknown, "This key was made with another CLOUD_SECRET.") from None
    try:
        url = httpx.URL(f"http://{headers['host']}{path}" + (f"?{query}" if query else ""))
        expected = sign(
            method,
            url,
            {name: headers[name] for name in signed},
            body,
            access_key=key_id,
            secret_key=key_secret,
            region=region,
            service=service,
            when=when,
        )["Authorization"]
    except (KeyError, httpx.InvalidURL, UnicodeError):
        raise CloudError(mismatch, "A signed header is missing or the address is bad.") from None
    if not hmac.compare_digest(expected.rpartition("=")[2], signature):
        raise CloudError(
            mismatch,
            "The request signature we calculated does not match the signature you provided.",
        )
    return Caller(
        key.id,
        key.queue_prefix,
        key.group_prefix,
        "amazon",
        key.secret_prefix,
        key.monitor_prefix,
        mail_prefix=key.mail_prefix,
        ai_prefix=key.ai_prefix,
        ai_user_id=key.ai_user_id,
        table_prefix=key.table_prefix,
        sql_prefix=key.sql_prefix,
        identity_prefix=key.identity_prefix,
        network_prefix=key.network_prefix,
        **compute_names(key),
    )


async def amazon_caller(call: Call, service: str = "secretsmanager") -> Caller:
    """Checks the Signature Version 4 of a call to an Amazon service, Secrets Manager by default."""
    request = call.request
    try:
        return await authenticate(
            call.session,
            method=request.method,
            path=request.raw_path,
            query=request.query,
            headers=request.headers,
            body=request.body,
            service=service,
            region=call.settings.cloud_region,
            server_secret=server_secret(call.settings),
            now=call.now,
        )
    except CloudError as error:
        raise Refused(error.code, error.message, error.status) from None


def bearer(headers: Mapping[str, str]) -> str | None:
    scheme, _, token = headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def compute_names(key: CloudKey) -> dict[str, str | None]:
    """The compute name prefixes of a key row, as the keyword arguments of Caller."""
    return {
        "function_prefix": key.function_prefix,
        "run_prefix": key.run_prefix,
        "container_prefix": key.container_prefix,
        "vm_prefix": key.vm_prefix,
        "registry_prefix": key.registry_prefix,
    }


def _caller(key: CloudKey) -> Caller:
    return Caller(
        key.id,
        key.queue_prefix,
        key.group_prefix,
        key.cloud,
        key.secret_prefix,
        key.monitor_prefix,
        mail_prefix=key.mail_prefix,
        ai_prefix=key.ai_prefix,
        ai_user_id=key.ai_user_id,
        table_prefix=key.table_prefix,
        sql_prefix=key.sql_prefix,
        identity_prefix=key.identity_prefix,
        network_prefix=key.network_prefix,
        **compute_names(key),
    )


def _b64(text: str) -> bytes:
    """Strict: a character outside the alphabet is an error, not skipped."""
    return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)


def _json_object(raw: bytes) -> dict[str, Any]:
    try:
        data: object = json.loads(raw)
    except RecursionError:
        raise ValueError("Nested too deeply.") from None
    if not isinstance(data, dict):
        raise ValueError("Not a JSON object.")
    return data


def _verify_rs256(public_pem: str, signing_input: bytes, signature: bytes) -> None:
    """Raises ValueError when the signature does not match, or the key is not RSA."""
    key = serialization.load_pem_public_key(public_pem.encode())
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("The key is not an RSA key.")
    try:
        key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise ValueError("The signature does not match.") from None


def _read_jwt(token: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("The token is not a signed JWT.")
    try:
        header = _json_object(_b64(parts[0]))
        claims = _json_object(_b64(parts[1]))
        signature = _b64(parts[2])
    except ValueError:
        raise ValueError("The token cannot be read.") from None
    return header, claims, f"{parts[0]}.{parts[1]}".encode(), signature


def _check_jwt(
    key: CloudKey,
    public_pem: str,
    header: dict[str, Any],
    claims: dict[str, Any],
    signing: tuple[bytes, bytes],
    audiences: tuple[str, ...],
    now: datetime,
    scoped: bool = False,
) -> None:
    """Raises ValueError, with a sentence the caller can act on."""
    if header.get("alg") != "RS256":
        raise ValueError("Only RS256 signed tokens are accepted.")
    email = key.settings.get("client_email")
    if claims.get("iss") != email or claims.get("sub", email) != email:
        raise ValueError("The token was not issued for this service account.")
    # A client made with scopes signs the scope in place of the audience.
    by_scope = scoped and "aud" not in claims
    scopes = str(claims.get("scope", "")).split()
    if not (GOOGLE_SCOPE in scopes if by_scope else claims.get("aud") in audiences):
        raise ValueError("The token's audience is not this service.")
    issued, expires = claims.get("iat"), claims.get("exp")
    if not isinstance(issued, int) or not isinstance(expires, int):
        raise ValueError("The token has no valid times.")
    if not 0 < expires - issued <= 3600:
        raise ValueError("The token must live for one hour at most.")
    if issued > now.timestamp() + tokens.SKEW:
        raise ValueError("The token is dated in the future.")
    if now.timestamp() >= expires:
        raise ValueError("The token has expired.")
    _verify_rs256(public_pem, *signing)


async def _google_key(session: AsyncSession, header: dict[str, Any]) -> tuple[CloudKey, str]:
    """The key the token names, and its public key. Google keys hold no secret, only this."""
    key_id = header.get("kid")
    key = await session.get(CloudKey, key_id) if isinstance(key_id, str) else None
    if key is None or key.cloud != "google" or key.public_key is None:
        raise Refused("UNAUTHENTICATED", "The key that signed this token is not known.", 401)
    return key, key.public_key


def _host(call: Call) -> str:
    return urlsplit(f"//{call.request.headers.get('host', '')}").hostname or ""


async def _our_token(call: Call, token: str, cloud: str) -> tuple[dict[str, Any], CloudKey]:
    """A token our token address gave out. It stops working when its key is removed."""
    code = "UNAUTHENTICATED" if cloud == "google" else "Unauthorized"
    try:
        claims = tokens.check(server_secret(call.settings), token, cloud, call.now)
    except tokens.TokenError as error:
        raise Refused(code, str(error), 401) from None
    key_id = claims.get("key")
    key = await call.session.get(CloudKey, key_id) if isinstance(key_id, str) else None
    accepted = AZURE_KINDS if cloud == "azure" else {cloud}
    if key is None or key.cloud not in accepted:
        raise Refused(code, "The key this token was given to is gone.", 401)
    return claims, key


async def google_caller(call: Call, api: str = "secretmanager") -> Caller:
    """A token from our /google/token, or a self-signed JWT of a service account key. `api` is
    the Google API the call is for, whose address is accepted as the token's audience."""
    token = bearer(call.request.headers)
    if token is None:
        raise Refused("UNAUTHENTICATED", "Send an access token as Authorization: Bearer.", 401)
    if token.count(".") == 1:
        _, key = await _our_token(call, token, "google")
        return _caller(key)
    try:
        header, claims, signing, signature = _read_jwt(token)
        key, public = await _google_key(call.session, header)
        audiences = (f"https://{api}.googleapis.com/", f"https://{_host(call)}/")
        signed = (signing, signature)
        _check_jwt(key, public, header, claims, signed, audiences, call.now, scoped=True)
    except ValueError as error:
        raise Refused("UNAUTHENTICATED", str(error), 401) from None
    return _caller(key)


async def google_grant(call: Call, assertion: str) -> CloudKey:
    """The signed grant the client sends to our /google/token. Raises SignInError."""
    try:
        header, claims, signing, signature = _read_jwt(assertion)
        key, public = await _google_key(call.session, header)
        token_url = f"{public_url(call.settings)}/google/token"
        audiences = (GOOGLE_GRANT_AUDIENCE, token_url)
        _check_jwt(key, public, header, claims, (signing, signature), audiences, call.now)
    except ValueError as error:
        raise SignInError("invalid_grant", str(error)) from None
    except Refused as refused:
        raise SignInError("invalid_grant", refused.message) from None
    return key


async def azure_caller(call: Call, audience: str = AZURE_AUDIENCE) -> Caller:
    """A token of our Microsoft login for `audience`: the vault's by default. Each call checks its
    own audience, so a token for one service is refused by the others."""
    token = bearer(call.request.headers)
    if token is None:
        raise Refused("Unauthorized", "Send a bearer token from the Microsoft login.", 401)
    claims, key = await _our_token(call, token, "azure")
    if claims.get("aud") != audience:
        raise Refused("Unauthorized", "The token is for another resource.", 401)
    return _caller(key)


# Azure Resource Manager's audience, which the SQL part's management calls check (azure_arm.py).
AZURE_MANAGEMENT_AUDIENCE = "https://management.azure.com/"


async def azure_arm_caller(call: Call) -> Caller:
    """A token of our Microsoft login for Azure Resource Manager, for the network calls."""
    token = bearer(call.request.headers)
    if token is None:
        raise Refused("AuthenticationFailed", "Send a bearer token from the Microsoft login.", 401)
    claims, key = await _our_token(call, token, "azure")
    if claims.get("aud") not in ARM_AUDIENCES:
        raise Refused("AuthenticationFailed", "The token is for another resource.", 401)
    return _caller(key)


async def azure_management_caller(call: Call) -> Caller:
    """A token of our Microsoft login for Azure Resource Manager, the audience of the SQL calls."""
    token = bearer(call.request.headers)
    if token is None:
        raise Refused("Unauthorized", "Send a bearer token from the Microsoft login.", 401)
    claims, key = await _our_token(call, token, "azure")
    if claims.get("aud") != AZURE_MANAGEMENT_AUDIENCE:
        raise Refused("Unauthorized", "The token is for another resource.", 401)
    return _caller(key)


async def azure_client_secret(call: Call, form: Mapping[str, str], tenant: str) -> CloudKey:
    """The client credentials grant of our Entra address. Raises SignInError."""
    if form.get("grant_type") != "client_credentials":
        raise SignInError("unsupported_grant_type", "Only client_credentials is accepted.")
    if form.get("scope") not in AZURE_AUDIENCES:
        names = ", ".join(AZURE_AUDIENCES)
        raise SignInError("invalid_scope", f"The scope must be one of: {names}.")
    key = await call.session.get(CloudKey, form.get("client_id", ""))
    if key is None or key.cloud not in AZURE_KINDS or key.secret is None:
        raise SignInError("invalid_client", "The client id is not known.", 401)
    if tenant != azure_tenant(call.settings):
        raise SignInError("unauthorized_client", "The tenant does not match this client.", 401)
    own = KIND_AUDIENCE.get(key.cloud)
    if own is not None and AZURE_AUDIENCES[form["scope"]] != own:
        raise SignInError("invalid_scope", "This key may ask only for its own service's scope.")
    given = (form.get("client_secret") or "").encode()
    try:
        stored = box(server_secret(call.settings)).decrypt(key.secret)
    except InvalidToken:
        raise SignInError(
            "invalid_client", "This key was made with another CLOUD_SECRET.", 401
        ) from None
    if not hmac.compare_digest(given, stored):
        raise SignInError("invalid_client", "The client secret is not right.", 401)
    return key


def _oci_params(header: str) -> dict[str, str]:
    scheme, _, rest = header.partition(" ")
    if scheme != "Signature":
        raise ValueError("Only the Signature scheme is accepted.")
    params: dict[str, str] = {}
    for part in rest.split(","):
        name, equals, value = part.strip().partition("=")
        if not equals or len(value) < 2 or value[0] != '"' or value[-1] != '"':
            raise ValueError("The signature parameters are not readable.")
        if name in params:
            raise ValueError("A signature parameter is repeated.")
        params[name] = value[1:-1]
    return params


def _oci_refuse(message: str) -> Refused:
    return Refused("NotAuthenticated", message, 401)


def _oci_date(req_headers: Mapping[str, str], now: datetime) -> str:
    name = "x-date" if "x-date" in req_headers else "date"
    try:
        when = parsedate_to_datetime(req_headers.get(name, ""))
    except (TypeError, ValueError):
        raise _oci_refuse("The date header is missing or not a date.") from None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    if abs(now - when) > OCI_SKEW:
        raise _oci_refuse("The request's date is more than five minutes from our clock.")
    return name


async def oracle_caller(call: Call, body_signed: bool = True) -> Caller:
    """Checks the HTTP signature (version 1, rsa-sha256) over the headers the scheme requires.
    With body_signed False the body headers may be left out of the signature, as the NoSQL data
    calls leave them; a body header that is signed is still checked against the body."""
    request = call.request
    try:
        params = _oci_params(request.headers.get("authorization", ""))
    except ValueError as error:
        raise _oci_refuse(str(error)) from None
    if params.get("algorithm") != "rsa-sha256" or params.get("version", "1") != "1":
        raise _oci_refuse("Only version 1 with rsa-sha256 is accepted.")
    key = await call.session.get(CloudKey, params.get("keyId", ""))
    if key is None or key.cloud != "oracle" or key.public_key is None:
        raise _oci_refuse("The key in the signature is not known.")
    names = params.get("headers", "").split(" ")
    required = set(OCI_HEADERS)
    if request.method in OCI_BODY_METHODS and body_signed:
        required |= OCI_BODY_HEADERS
    date_name = _oci_date(request.headers, call.now)
    required.add(date_name)
    if not required <= set(names):
        raise _oci_refuse("The signature must cover the date, host and body headers.")
    if any(name != "(request-target)" and name not in request.headers for name in names):
        raise _oci_refuse("A signed header is missing.")
    if request.method in OCI_BODY_METHODS and (body_signed or "x-content-sha256" in names):
        digest = base64.b64encode(hashlib.sha256(request.body).digest()).decode()
        if request.headers["x-content-sha256"] != digest:
            raise _oci_refuse("The body does not match its x-content-sha256.")
        if request.headers.get("content-length") != str(len(request.body)):
            raise _oci_refuse("The body does not match its content-length.")
    lines = []
    for name in names:
        if name == "(request-target)":
            path = request.raw_path + (f"?{request.query}" if request.query else "")
            lines.append(f"(request-target): {request.method.lower()} {path}")
        else:
            lines.append(f"{name}: {request.headers[name]}")
    try:
        signature = _b64(params.get("signature", ""))
        _verify_rs256(key.public_key, "\n".join(lines).encode(), signature)
    except ValueError:
        raise _oci_refuse("The signature we calculated does not match.") from None
    return _caller(key)


def public_key_pem(private: rsa.RSAPrivateKey) -> str:
    return (
        private.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
