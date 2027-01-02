"""The sign-in checks of the four clouds, without a database: the access tokens and signed JWTs
of Google and Azure, the HTTP signature of Oracle, the Signature Version 4 of Amazon, and the
client credentials grant of our Entra address. Each refusal names the check that failed."""

import base64
import hashlib
import json
from datetime import UTC, datetime
from typing import cast

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth, tokens
from app.cloud.auth import (
    AZURE_AUDIENCE,
    AZURE_MANAGEMENT_AUDIENCE,
    AZURE_SCOPE,
    GOOGLE_GRANT_AUDIENCE,
    GOOGLE_SCOPE,
    SignInError,
    amazon_caller,
    azure_arm_caller,
    azure_caller,
    azure_client_secret,
    azure_management_caller,
    azure_tenant,
    bearer,
    box,
    google_caller,
    google_grant,
    oracle_caller,
    public_key_pem,
    public_url,
    server_secret,
)
from app.cloud.call import Call, Refused, Request
from app.config import Settings
from app.models import CloudKey
from app.platforms.aws import sign

from .conftest import SECRET

NOW = datetime(2027, 1, 1, tzinfo=UTC)
NOW_TS = int(NOW.timestamp())
DATE = "Fri, 01 Jan 2027 00:00:00 GMT"
KEY_PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KEY_PEM = public_key_pem(KEY_PRIVATE)
OTHER_PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EMAIL = "svc@example.test"
KID = "kid-1"
GOOGLE_AUDIENCE = "https://secretmanager.googleapis.com/"
TOKEN_URL = "https://x.test/google/token"


class _Sessions:
    """Answers `get` from a set of key rows, as the session would."""

    def __init__(self, rows: tuple[CloudKey, ...]) -> None:
        self.rows = {row.id: row for row in rows}

    async def get(self, model: object, key: str) -> CloudKey | None:
        return self.rows.get(key)


def _call(
    rows: tuple[CloudKey, ...],
    settings: Settings,
    headers: dict[str, str] | None = None,
    *,
    method: str = "GET",
    raw_path: str = "/",
    query: str = "",
    body: bytes = b"",
) -> Call:
    session = cast(AsyncSession, _Sessions(rows))
    request = Request(method, raw_path, query, headers or {}, body, "request-1")
    return Call(request=request, session=session, settings=settings, now=NOW)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwt(
    claims: dict[str, object],
    *,
    header: dict[str, object] | None = None,
    private: rsa.RSAPrivateKey = KEY_PRIVATE,
) -> str:
    head = json.dumps(header or {"alg": "RS256", "kid": KID, "typ": "JWT"}).encode()
    body = json.dumps(claims).encode()
    signing = f"{_b64url(head)}.{_b64url(body)}".encode()
    signature = private.sign(signing, padding.PKCS1v15(), hashes.SHA256())
    return f"{signing.decode()}.{_b64url(signature)}"


def _claims(**changes: object) -> dict[str, object]:
    claims: dict[str, object] = {
        "iss": EMAIL,
        "sub": EMAIL,
        "aud": GOOGLE_AUDIENCE,
        "iat": NOW_TS,
        "exp": NOW_TS + 3600,
    }
    claims.update(changes)
    return claims


def _google_key(**changes: object) -> CloudKey:
    fields: dict[str, object] = {
        "id": KID,
        "cloud": "google",
        "public_key": KEY_PEM,
        "settings": {"client_email": EMAIL},
    }
    fields.update(changes)
    return CloudKey(**fields)


def _bearer_headers(token: str) -> dict[str, str]:
    return {"host": "example.test", "authorization": f"Bearer {token}"}


def _signed_oci(
    method: str,
    headers: dict[str, str],
    names: list[str],
    *,
    path: str = "/",
    private: rsa.RSAPrivateKey = KEY_PRIVATE,
) -> dict[str, str]:
    """The headers with an Authorization that signs `names` with `private`, as Oracle does."""
    lines = []
    for name in names:
        if name == "(request-target)":
            lines.append(f"(request-target): {method.lower()} {path}")
        else:
            lines.append(f"{name}: {headers[name]}")
    signature = private.sign("\n".join(lines).encode(), padding.PKCS1v15(), hashes.SHA256())
    auth_header = (
        'Signature version="1",keyId="ocid",algorithm="rsa-sha256",'
        f'headers="{" ".join(names)}",signature="{base64.b64encode(signature).decode()}"'
    )
    return {**headers, "authorization": auth_header}


def _oracle_key() -> CloudKey:
    return CloudKey(id="ocid", cloud="oracle", public_key=KEY_PEM)


def _body_headers(body: bytes) -> dict[str, str]:
    return {
        "host": "example.test",
        "date": DATE,
        "content-length": str(len(body)),
        "content-type": "application/json",
        "x-content-sha256": base64.b64encode(hashlib.sha256(body).digest()).decode(),
    }


_POST_NAMES = [
    "(request-target)",
    "host",
    "date",
    "content-length",
    "content-type",
    "x-content-sha256",
]
_STORED = box(SECRET).encrypt(b"pw")


def test_a_sign_in_error_keeps_its_name_its_words_and_its_status() -> None:
    error = SignInError("invalid_grant", "The grant is old.", 401)
    assert (error.error, error.description, error.status) == (
        "invalid_grant",
        "The grant is old.",
        401,
    )
    assert SignInError("invalid_scope", "No.").status == 400


def test_each_may_use_check_needs_its_prefix_and_the_name_to_start_with_it() -> None:
    caller = auth.Caller(
        "k",
        None,
        None,
        table_prefix="t-",
        monitor_prefix="m-",
        identity_prefix="i-",
        network_prefix="n-",
        ai_prefix="gpt-",
        secret_prefix="s-",
    )
    assert caller.may_use_table("t-orders")
    assert not caller.may_use_table("x-orders")
    assert caller.may_use_monitor("m-cpu")
    assert not caller.may_use_monitor("cpu")
    assert caller.may_use_identity("i-users")
    assert not caller.may_use_identity("users")
    assert caller.may_use_network("n-lb")
    assert not caller.may_use_network("lb")
    assert caller.may_use_model("gpt-4")
    assert not caller.may_use_model("claude")
    assert caller.may_use_secret("s-db")
    assert not caller.may_use_secret("db")
    # No prefix at all: the key may use none of them.
    assert not auth.Caller("k", None, None).may_use_network("anything")


def test_the_server_secret_is_required_and_a_public_url_comes_from_the_settings(
    settings: Settings,
) -> None:
    with pytest.raises(ValueError, match="CLOUD_SECRET"):
        server_secret(settings)
    with_secret = settings.model_copy(update={"cloud_public_url": "https://x.test/"})
    assert public_url(with_secret) == "https://x.test"
    tls = settings.model_copy(update={"cloud_tls_cert": "cert.pem", "cloud_port": 9000})
    assert public_url(tls) == "https://127.0.0.1:9000"
    assert public_url(settings.model_copy(update={"cloud_port": 9000})) == ("http://127.0.0.1:9000")


def test_a_key_secret_is_boxed_with_the_server_secret_and_the_tenant_is_stable(
    cloud_settings: Settings,
) -> None:
    assert box(SECRET).decrypt(box(SECRET).encrypt(b"value")) == b"value"
    tenant = azure_tenant(cloud_settings)
    assert tenant == azure_tenant(cloud_settings)
    assert len(tenant) == 36


def test_a_bearer_header_needs_the_bearer_scheme_and_a_token() -> None:
    assert bearer({"authorization": "bearer tok"}) == "tok"
    assert bearer({"authorization": "Basic tok"}) is None
    assert bearer({"authorization": "Bearer   "}) is None
    assert bearer({}) is None


def test_a_public_key_is_written_as_a_pem_of_the_public_half() -> None:
    assert KEY_PEM.startswith("-----BEGIN PUBLIC KEY-----")
    assert isinstance(serialization.load_pem_public_key(KEY_PEM.encode()), rsa.RSAPublicKey)


def test_a_payload_that_nests_too_deep_is_refused_as_such(monkeypatch: pytest.MonkeyPatch) -> None:
    def too_deep(raw: bytes) -> object:
        # How deep Python reads depends on its version and on the machine's stack.
        raise RecursionError

    monkeypatch.setattr(auth.json, "loads", too_deep)
    with pytest.raises(ValueError, match="Nested too deeply"):
        auth._json_object(b"[]")


def test_a_json_value_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(ValueError, match="Not a JSON object"):
        auth._json_object(b"[1, 2]")


def test_a_jwt_that_is_not_three_parts_or_not_readable_is_refused() -> None:
    with pytest.raises(ValueError, match="not a signed JWT"):
        auth._read_jwt("a.b")
    with pytest.raises(ValueError, match="cannot be read"):
        auth._read_jwt("!!.!!.!!")


def test_a_signature_is_checked_against_an_rsa_key_only() -> None:
    ec_pem = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    with pytest.raises(ValueError, match="not an RSA key"):
        auth._verify_rs256(ec_pem, b"input", b"sig")
    with pytest.raises(ValueError, match="does not match"):
        auth._verify_rs256(KEY_PEM, b"input", b"not the signature")


@pytest.mark.parametrize(
    ("claims", "header", "private", "message"),
    [
        (_claims(), {"alg": "HS256", "kid": KID}, KEY_PRIVATE, "Only RS256"),
        (_claims(iss="other@example.test"), None, KEY_PRIVATE, "not issued for this"),
        (_claims(sub="other@example.test"), None, KEY_PRIVATE, "not issued for this"),
        (_claims(aud="https://other.test/"), None, KEY_PRIVATE, "audience"),
        (_claims(iat="soon"), None, KEY_PRIVATE, "no valid times"),
        (_claims(exp=NOW_TS + 7200), None, KEY_PRIVATE, "one hour at most"),
        (_claims(iat=NOW_TS + 3600, exp=NOW_TS + 7200), None, KEY_PRIVATE, "dated in the future"),
        (_claims(iat=NOW_TS - 7200, exp=NOW_TS - 3600), None, KEY_PRIVATE, "expired"),
        (_claims(), None, OTHER_PRIVATE, "does not match"),
        (_claims(), {"alg": "RS256", "kid": "nope"}, KEY_PRIVATE, "not known"),
        (_claims(), {"alg": "RS256", "kid": 5}, KEY_PRIVATE, "not known"),
    ],
)
async def test_a_google_jwt_that_fails_a_check_is_refused_with_its_reason(
    cloud_settings: Settings,
    claims: dict[str, object],
    header: dict[str, object] | None,
    private: rsa.RSAPrivateKey,
    message: str,
) -> None:
    token = _jwt(claims, header=header, private=private)
    call = _call((_google_key(),), cloud_settings, _bearer_headers(token))
    with pytest.raises(Refused, match=message) as refused:
        await google_caller(call)
    assert refused.value.code == "UNAUTHENTICATED"


async def test_a_google_jwt_with_a_scope_in_place_of_an_audience_is_accepted(
    cloud_settings: Settings,
) -> None:
    claims: dict[str, object] = {
        "iss": EMAIL,
        "sub": EMAIL,
        "scope": GOOGLE_SCOPE,
        "iat": NOW_TS,
        "exp": NOW_TS + 60,
    }
    call = _call((_google_key(),), cloud_settings, _bearer_headers(_jwt(claims)))
    caller = await google_caller(call)
    assert caller.key_id == KID
    assert caller.cloud == "google"


async def test_a_google_call_needs_a_bearer_token(cloud_settings: Settings) -> None:
    with pytest.raises(Refused, match="Authorization: Bearer") as refused:
        await google_caller(_call((), cloud_settings, {"host": "example.test"}))
    assert refused.value.status == 401


async def test_our_token_for_a_google_key_is_accepted_and_one_for_a_gone_key_is_not(
    cloud_settings: Settings,
) -> None:
    secret = cloud_settings.cloud_secret
    assert secret is not None
    token = tokens.issue(secret.get_secret_value(), "google", {"key": KID}, NOW)
    caller = await google_caller(_call((_google_key(),), cloud_settings, _bearer_headers(token)))
    assert caller.key_id == KID
    with pytest.raises(Refused, match="is gone"):
        await google_caller(_call((), cloud_settings, _bearer_headers(token)))
    bad_key_id = tokens.issue(secret.get_secret_value(), "google", {"key": 7}, NOW)
    with pytest.raises(Refused, match="is gone"):
        await google_caller(_call((), cloud_settings, _bearer_headers(bad_key_id)))


async def test_our_token_made_with_another_secret_is_refused(cloud_settings: Settings) -> None:
    token = tokens.issue("another secret of some length", "google", {"key": KID}, NOW)
    with pytest.raises(Refused, match="signature does not match") as refused:
        await google_caller(_call((_google_key(),), cloud_settings, _bearer_headers(token)))
    assert refused.value.code == "UNAUTHENTICATED"


async def test_a_google_grant_is_checked_against_our_token_address(
    cloud_settings: Settings,
) -> None:
    settings = cloud_settings.model_copy(update={"cloud_public_url": "https://x.test"})
    for audience in (GOOGLE_GRANT_AUDIENCE, TOKEN_URL):
        grant = _jwt(_claims(aud=audience))
        assert (await google_grant(_call((_google_key(),), settings), grant)).id == KID


@pytest.mark.parametrize(
    "grant",
    [
        _jwt(_claims(aud="https://other.test/")),
        _jwt(_claims(), header={"alg": "RS256", "kid": "nope"}),
        "not a jwt",
    ],
)
async def test_a_google_grant_that_is_not_right_is_an_invalid_grant(
    cloud_settings: Settings, grant: str
) -> None:
    with pytest.raises(SignInError) as refused:
        await google_grant(_call((_google_key(),), cloud_settings), grant)
    assert refused.value.error == "invalid_grant"


async def test_an_azure_token_is_checked_for_its_audience(cloud_settings: Settings) -> None:
    secret = cloud_settings.cloud_secret
    assert secret is not None
    key = CloudKey(id="app", cloud="azure", secret=None)
    ours = tokens.issue(
        secret.get_secret_value(), "azure", {"key": "app", "aud": AZURE_AUDIENCE}, NOW
    )
    headers = {"authorization": f"Bearer {ours}"}
    assert (await azure_caller(_call((key,), cloud_settings, headers))).key_id == "app"
    with pytest.raises(Refused, match="another resource") as other:
        await azure_caller(_call((key,), cloud_settings, headers), "https://other.test")
    assert other.value.code == "Unauthorized"
    with pytest.raises(Refused, match="bearer token"):
        await azure_caller(_call((key,), cloud_settings, {}))


async def test_an_azure_arm_token_is_for_either_form_of_the_management_address(
    cloud_settings: Settings,
) -> None:
    secret = cloud_settings.cloud_secret
    assert secret is not None
    key = CloudKey(id="app", cloud="azure", secret=None)
    for audience in (auth.ARM_AUDIENCE, f"{auth.ARM_AUDIENCE}/"):
        token = tokens.issue(
            secret.get_secret_value(), "azure", {"key": "app", "aud": audience}, NOW
        )
        headers = {"authorization": f"Bearer {token}"}
        assert (await azure_arm_caller(_call((key,), cloud_settings, headers))).key_id == "app"
    other = tokens.issue(secret.get_secret_value(), "azure", {"key": "app", "aud": "x"}, NOW)
    with pytest.raises(Refused, match="another resource") as refused:
        await azure_arm_caller(_call((key,), cloud_settings, {"authorization": f"Bearer {other}"}))
    assert refused.value.code == "AuthenticationFailed"
    with pytest.raises(Refused, match="bearer token"):
        await azure_arm_caller(_call((key,), cloud_settings, {}))


async def test_an_azure_management_token_is_for_the_management_address_only(
    cloud_settings: Settings,
) -> None:
    secret = cloud_settings.cloud_secret
    assert secret is not None
    key = CloudKey(id="app", cloud="azure", secret=None)
    token = tokens.issue(
        secret.get_secret_value(),
        "azure",
        {"key": "app", "aud": AZURE_MANAGEMENT_AUDIENCE},
        NOW,
    )
    headers = {"authorization": f"Bearer {token}"}
    assert (await azure_management_caller(_call((key,), cloud_settings, headers))).key_id == "app"
    vault = tokens.issue(
        secret.get_secret_value(), "azure", {"key": "app", "aud": AZURE_AUDIENCE}, NOW
    )
    with pytest.raises(Refused, match="another resource"):
        await azure_management_caller(
            _call((key,), cloud_settings, {"authorization": f"Bearer {vault}"})
        )
    with pytest.raises(Refused, match="bearer token"):
        await azure_management_caller(_call((key,), cloud_settings, {}))


def _client_secret_key(cloud: str = "azure", secret: bytes | None = _STORED) -> CloudKey:
    return CloudKey(id="app", cloud=cloud, secret=secret)


def _form(**changes: str) -> dict[str, str]:
    form = {
        "grant_type": "client_credentials",
        "scope": AZURE_SCOPE,
        "client_id": "app",
        "client_secret": "pw",
    }
    form.update(changes)
    return form


async def test_an_azure_client_secret_grant_gives_its_key_back(cloud_settings: Settings) -> None:
    call = _call((_client_secret_key(),), cloud_settings)
    assert (await azure_client_secret(call, _form(), azure_tenant(cloud_settings))).id == "app"


@pytest.mark.parametrize(
    ("rows", "form", "tenant_of", "error", "message"),
    [
        ((), _form(grant_type="password"), True, "unsupported_grant_type", "client_credentials"),
        ((), _form(scope="https://nope/.default"), True, "invalid_scope", "must be one of"),
        ((), _form(client_id="missing"), True, "invalid_client", "not known"),
        ((_client_secret_key("google"),), _form(), True, "invalid_client", "not known"),
        ((_client_secret_key(secret=None),), _form(), True, "invalid_client", "not known"),
        ((_client_secret_key(),), _form(), False, "unauthorized_client", "tenant does not"),
        (
            (_client_secret_key("azure-mail"),),
            _form(scope="https://cognitiveservices.azure.com/.default"),
            True,
            "invalid_scope",
            "its own service",
        ),
        (
            (_client_secret_key(secret=box("another secret").encrypt(b"pw")),),
            _form(),
            True,
            "invalid_client",
            "another CLOUD_SECRET",
        ),
        ((_client_secret_key(),), _form(client_secret="nope"), True, "invalid_client", "not right"),
    ],
)
async def test_an_azure_client_secret_grant_that_is_not_right_is_refused(
    cloud_settings: Settings,
    rows: tuple[CloudKey, ...],
    form: dict[str, str],
    tenant_of: bool,
    error: str,
    message: str,
) -> None:
    tenant = azure_tenant(cloud_settings) if tenant_of else "other-tenant"
    with pytest.raises(SignInError, match=message) as refused:
        await azure_client_secret(_call(rows, cloud_settings), form, tenant)
    assert refused.value.error == error


def test_an_oracle_header_needs_the_signature_scheme() -> None:
    with pytest.raises(ValueError, match="Signature scheme"):
        auth._oci_params("Basic abc")


def test_oracle_signature_parameters_are_read_strictly() -> None:
    assert auth._oci_params('Signature version="1",keyId="ocid"') == {
        "version": "1",
        "keyId": "ocid",
    }
    with pytest.raises(ValueError, match="not readable"):
        auth._oci_params("Signature keyId")
    with pytest.raises(ValueError, match="repeated"):
        auth._oci_params('Signature keyId="a",keyId="b"')


def test_an_oracle_date_is_read_in_either_header_and_must_be_near_our_clock() -> None:
    assert auth._oci_date({"date": DATE}, NOW) == "date"
    assert auth._oci_date({"date": DATE, "x-date": DATE}, NOW) == "x-date"
    # A date without a zone is taken as UTC.
    assert auth._oci_date({"date": "Fri, 01 Jan 2027 00:00:00 -0000"}, NOW) == "date"
    with pytest.raises(Refused, match="not a date"):
        auth._oci_date({}, NOW)
    with pytest.raises(Refused, match="five minutes") as late:
        auth._oci_date({"date": "Thu, 31 Dec 2026 23:00:00 GMT"}, NOW)
    assert late.value.code == "NotAuthenticated"


async def test_an_oracle_get_signed_over_its_headers_is_accepted(cloud_settings: Settings) -> None:
    headers = _signed_oci("GET", {"host": "example.test", "date": DATE}, _names("host", "date"))
    caller = await oracle_caller(_call((_oracle_key(),), cloud_settings, headers))
    assert caller.key_id == "ocid"
    assert caller.cloud == "oracle"


async def test_an_oracle_signature_covers_the_query_too(cloud_settings: Settings) -> None:
    names = _names("host", "date")
    headers = _signed_oci("GET", {"host": "example.test", "date": DATE}, names, path="/?a=1")
    call = _call((_oracle_key(),), cloud_settings, headers, query="a=1")
    assert (await oracle_caller(call)).key_id == "ocid"


async def test_an_oracle_body_signed_with_its_digest_and_length_is_accepted(
    cloud_settings: Settings,
) -> None:
    body = b'{"x": 1}'
    headers = _signed_oci("POST", _body_headers(body), _POST_NAMES)
    call = _call((_oracle_key(),), cloud_settings, headers, method="POST", body=body)
    assert (await oracle_caller(call)).key_id == "ocid"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"x-content-sha256": "wrong"}, "x-content-sha256"),
        ({"content-length": "1"}, "content-length"),
    ],
)
async def test_an_oracle_body_that_does_not_match_its_headers_is_refused(
    cloud_settings: Settings, changes: dict[str, str], message: str
) -> None:
    body = b'{"x": 1}'
    headers = _signed_oci("POST", {**_body_headers(body), **changes}, _POST_NAMES)
    call = _call((_oracle_key(),), cloud_settings, headers, method="POST", body=body)
    with pytest.raises(Refused, match=message) as refused:
        await oracle_caller(call)
    assert refused.value.status == 401


def _names(*extra: str) -> list[str]:
    return ["(request-target)", *extra]


async def test_an_oracle_signature_that_is_not_right_or_not_complete_is_refused(
    cloud_settings: Settings,
) -> None:
    good = {"host": "example.test", "date": DATE}
    wrong_key = _signed_oci("GET", good, _names("host", "date"), private=OTHER_PRIVATE)
    with pytest.raises(Refused, match="does not match"):
        await oracle_caller(_call((_oracle_key(),), cloud_settings, wrong_key))
    uncovered = _signed_oci("GET", good, _names("host"))
    with pytest.raises(Refused, match="must cover"):
        await oracle_caller(_call((_oracle_key(),), cloud_settings, uncovered))
    missing = _signed_oci("GET", {**good, "x-extra": "v"}, _names("host", "date", "x-extra"))
    del missing["x-extra"]
    with pytest.raises(Refused, match="signed header is missing"):
        await oracle_caller(_call((_oracle_key(),), cloud_settings, missing))


@pytest.mark.parametrize(
    ("rows", "old", "new", "message"),
    [
        ((), "", "", "key in the signature is not known"),
        ((CloudKey(id="ocid", cloud="google", public_key=KEY_PEM),), "", "", "not known"),
        ((CloudKey(id="ocid", cloud="oracle", public_key=None),), "", "", "not known"),
        ((_oracle_key(),), "rsa-sha256", "hmac-sha256", "Only version 1 with rsa-sha256"),
        ((_oracle_key(),), 'version="1"', 'version="2"', "Only version 1 with rsa-sha256"),
    ],
)
async def test_an_oracle_call_with_an_unknown_key_or_another_scheme_is_refused(
    cloud_settings: Settings,
    rows: tuple[CloudKey, ...],
    old: str,
    new: str,
    message: str,
) -> None:
    headers = _signed_oci("GET", {"host": "example.test", "date": DATE}, _names("host", "date"))
    headers["authorization"] = headers["authorization"].replace(old, new)
    with pytest.raises(Refused, match=message):
        await oracle_caller(_call(rows, cloud_settings, headers))


async def test_an_oracle_call_with_a_bad_authorization_header_is_refused(
    cloud_settings: Settings,
) -> None:
    with pytest.raises(Refused, match="Signature scheme"):
        await oracle_caller(_call((), cloud_settings, {"authorization": "Basic abc"}))


async def test_an_amazon_call_is_signed_with_the_key_secret_and_refused_when_not(
    cloud_settings: Settings,
) -> None:
    key = CloudKey(id="AKIDX", cloud="amazon", secret=box(SECRET).encrypt(b"s3cret"))
    stamp = "20270101T000000Z"
    signed = sign(
        "GET",
        httpx.URL("http://example.test/"),
        {"host": "example.test", "x-amz-date": stamp},
        b"",
        access_key="AKIDX",
        secret_key="s3cret",
        region="us-east-1",
        service="secretsmanager",
        when=NOW,
    )
    headers = {
        "host": "example.test",
        "x-amz-date": stamp,
        "authorization": signed["Authorization"],
    }
    caller = await amazon_caller(_call((key,), cloud_settings, headers))
    assert caller.key_id == "AKIDX"
    with pytest.raises(Refused, match="not signed") as refused:
        await amazon_caller(_call((key,), cloud_settings, {"host": "example.test"}))
    assert refused.value.code == "MissingAuthenticationToken"
