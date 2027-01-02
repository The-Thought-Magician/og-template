"""Sign-in of the four clouds: the token addresses, bearer tokens and HTTP signatures."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import FastAPI
from pydantic import SecretStr

from app.cloud import auth, tokens
from app.cloud.auth import box, public_url
from app.cloud.keys import make_azure
from app.config import Settings
from app.models import CloudKey

from .conftest import SECRET, Aws
from .secrets_support import (
    b64,
    body_digest,
    http_date,
    jwt,
    oci_signature,
    rsa_pair,
    store_key,
)

GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
EMAIL = "svc@local.iam.gserviceaccount.com"
GRANT_AUDIENCE = "https://oauth2.googleapis.com/token"
VAULT_SCOPE = "https://vault.azure.net/.default"
OCI_KEY = (
    "ocid1.tenancy.oc1..aaa/ocid1.user.oc1..bbb/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
)


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def google(cloud: FastAPI) -> tuple[rsa.RSAPrivateKey, str]:
    """A service account: its private key, which the test signs with, and its key id."""
    private, public = rsa_pair()
    await store_key(
        cloud,
        id="g-key",
        cloud="google",
        public_key=public,
        settings={"client_email": EMAIL},
    )
    return private, "g-key"


@pytest.fixture
async def azure(cloud: FastAPI, cloud_settings: Settings) -> dict[str, str]:
    async with cloud.state.sessions.begin() as session:
        text = await make_azure(session, cloud_settings, "")
    return dict(line.split("=", 1) for line in text.splitlines())


@pytest.fixture
async def oracle(cloud: FastAPI) -> rsa.RSAPrivateKey:
    private, public = rsa_pair()
    await store_key(cloud, id=OCI_KEY, cloud="oracle", public_key=public, settings={})
    return private


def grant(now: datetime, **changes: int | str) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "iss": EMAIL,
        "aud": GRANT_AUDIENCE,
        "scope": "https://www.googleapis.com/auth/cloud-platform",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
    }
    return claims | changes


def header(**changes: str) -> dict[str, str]:
    return {"alg": "RS256", "typ": "JWT", "kid": "g-key"} | changes


async def post_grant(http: httpx.AsyncClient, assertion: str, **form: str) -> httpx.Response:
    body = {"grant_type": GRANT, "assertion": assertion} | form
    return await http.post("/google/token", data=body)


async def refusal(response: httpx.Response) -> str:
    assert response.status_code == 400
    return response.json()["error"]


async def test_a_signed_grant_gets_a_token_that_opens_the_google_calls(
    http: httpx.AsyncClient, google: tuple[rsa.RSAPrivateKey, str]
) -> None:
    private, kid = google
    assertion = jwt(private, header(), grant(datetime.now(UTC)))
    response = await post_grant(http, assertion)
    assert response.status_code == 200
    assert response.json()["expires_in"] == 3600
    token = response.json()["access_token"]
    answer = await http.get(
        "/v1/projects/local/secrets", headers={"authorization": f"Bearer {token}"}
    )
    assert answer.status_code == 200
    assert answer.json() == {"secrets": [], "totalSize": 0}


async def test_a_bad_grant_is_refused_with_the_oauth_error(
    http: httpx.AsyncClient, google: tuple[rsa.RSAPrivateKey, str]
) -> None:
    private, _ = google
    now = datetime.now(UTC)
    other, _ = rsa_pair()
    past = now - timedelta(hours=3)
    future = now + timedelta(hours=1)
    cases = {
        "another key signed it": jwt(other, header(), grant(now)),
        "HS256 was claimed": jwt(private, header(alg="HS256"), grant(now)),
        "audience is not the token address": jwt(private, header(), grant(now, aud="https://x/")),
        "issuer is another account": jwt(private, header(), grant(now, iss="other@x")),
        "subject is another account": jwt(private, header(), grant(now, sub="other@x")),
        "lifetime is over an hour": jwt(private, header(), grant(now, exp=grant(now)["exp"] + 1)),
        "lifetime is zero": jwt(private, header(), grant(now, exp=grant(now)["iat"])),
        "it has expired": jwt(private, header(), grant(past, exp=int(past.timestamp()) + 3600)),
        "it is dated ahead": jwt(
            private, header(), grant(future, exp=int(future.timestamp()) + 3600)
        ),
        "the times are missing": jwt(private, header(), {"iss": EMAIL, "aud": GRANT_AUDIENCE}),
        "the key is unknown": jwt(private, header(kid="nobody"), grant(now)),
        "the key id is missing": jwt(private, {"alg": "RS256"}, grant(now)),
        "it is not three parts": "just-one-part",
        "a part is not base64": f"{b64(b'{}')}.!!.{b64(b'x')}",
        "the claims are not an object": f"{b64(json.dumps(header()).encode())}.{b64(b'[1]')}.x",
    }
    for name, assertion in cases.items():
        response = await post_grant(http, assertion)
        assert (response.status_code, (await refusal(response))) == (400, "invalid_grant"), name


async def test_the_grant_type_and_the_token_need_the_right_form(
    http: httpx.AsyncClient, google: tuple[rsa.RSAPrivateKey, str]
) -> None:
    private, _ = google
    assertion = jwt(private, header(), grant(datetime.now(UTC)))
    wrong = await http.post(
        "/google/token", data={"grant_type": "password", "assertion": assertion}
    )
    assert await refusal(wrong) == "unsupported_grant_type"


async def test_a_self_signed_token_for_this_service_is_accepted(
    http: httpx.AsyncClient, google: tuple[rsa.RSAPrivateKey, str], cloud: FastAPI
) -> None:
    private, _ = google
    now = datetime.now(UTC)
    for audience in ("https://secretmanager.googleapis.com/", "https://test/"):
        claims = {"iss": EMAIL, "sub": EMAIL, "aud": audience, "iat": int(now.timestamp())}
        claims["exp"] = claims["iat"] + 3600
        token = jwt(private, header(), claims)
        answer = await http.get(
            "/v1/projects/local/secrets", headers={"authorization": f"Bearer {token}"}
        )
        assert answer.status_code == 200, audience
    claims = {"iss": EMAIL, "sub": EMAIL, "aud": "https://elsewhere/", "iat": int(now.timestamp())}
    token = jwt(private, header(), claims | {"exp": claims["iat"] + 3600})
    answer = await http.get(
        "/v1/projects/local/secrets", headers={"authorization": f"Bearer {token}"}
    )
    assert answer.status_code == 401
    assert answer.json()["error"]["status"] == "UNAUTHENTICATED"


async def test_a_self_signed_token_may_name_the_scope_in_place_of_the_audience(
    http: httpx.AsyncClient, google: tuple[rsa.RSAPrivateKey, str], cloud: FastAPI
) -> None:
    private, _ = google
    cloud_platform = "https://www.googleapis.com/auth/cloud-platform"
    issued = int(datetime.now(UTC).timestamp())
    base = {"iss": EMAIL, "sub": EMAIL, "iat": issued, "exp": issued + 3600}
    cases: list[tuple[dict[str, Any], int]] = [
        ({"scope": f"openid {cloud_platform}"}, 200),
        ({"scope": "https://www.googleapis.com/auth/drive"}, 401),
        ({}, 401),
        # A grant is meant for the token address, and is no token for the service.
        ({"scope": cloud_platform, "aud": GRANT_AUDIENCE}, 401),
    ]
    for claims, status in cases:
        token = jwt(private, header(), base | claims)
        answer = await http.get(
            "/v1/projects/local/secrets", headers={"authorization": f"Bearer {token}"}
        )
        assert answer.status_code == status, claims
    no_audience = jwt(private, header(), base | {"scope": cloud_platform})
    assert await refusal(await post_grant(http, no_audience)) == "invalid_grant"


async def test_strange_tokens_are_refused_and_do_not_fail_the_server(
    http: httpx.AsyncClient, cloud: FastAPI
) -> None:
    deep = b64(b"[" * 200_000)
    for token in (b"abc.\xff\xfe", f"{deep}.{deep}.x".encode()[:60_000] + b".a.b"):
        answer = await http.get(
            "/v1/projects/p/secrets", headers={b"authorization": b"Bearer " + token}
        )
        assert answer.status_code == 401
    assert await refusal(await post_grant(http, f"{deep}.{deep}.x")) == "invalid_grant"


async def test_google_refuses_no_token_and_other_clouds_tokens(
    http: httpx.AsyncClient, cloud: FastAPI, azure: dict[str, str]
) -> None:
    assert (await http.get("/v1/projects/p/secrets")).status_code == 401
    azure_token = await _azure_token(http, azure)
    other = await http.get(
        "/v1/projects/p/secrets", headers={"authorization": f"Bearer {azure_token}"}
    )
    assert other.status_code == 401
    forged = tokens.issue(
        SECRET,
        "google",
        {"key": "g-key"},
        datetime.now(UTC),
    )
    tampered = forged[:-2] + ("AA" if forged[-2:] != "AA" else "BB")
    for token in (forged + "x", tampered, "a.b.c.d"):
        answer = await http.get(
            "/v1/projects/p/secrets", headers={"authorization": f"Bearer {token}"}
        )
        assert answer.status_code == 401, token


async def test_a_removed_key_stops_its_tokens(
    http: httpx.AsyncClient, cloud: FastAPI, google: tuple[rsa.RSAPrivateKey, str]
) -> None:
    private, _ = google
    response = await post_grant(http, jwt(private, header(), grant(datetime.now(UTC))))
    token = response.json()["access_token"]
    async with cloud.state.sessions.begin() as session:
        await session.delete(await session.get(CloudKey, "g-key"))
    answer = await http.get("/v1/projects/p/secrets", headers={"authorization": f"Bearer {token}"})
    assert answer.status_code == 401


async def _azure_token(http: httpx.AsyncClient, azure: dict[str, str]) -> str:
    tenant = azure["AZURE_TENANT_ID"]
    response = await http.post(
        f"/{tenant}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": azure["AZURE_CLIENT_ID"],
            "client_secret": azure["AZURE_CLIENT_SECRET"],
            "scope": VAULT_SCOPE,
        },
    )
    assert response.status_code == 200, response.text
    return str(response.json()["access_token"])


async def test_the_entra_address_gives_a_vault_token(
    http: httpx.AsyncClient, azure: dict[str, str]
) -> None:
    tenant = azure["AZURE_TENANT_ID"]
    config = await http.get(f"/{tenant}/v2.0/.well-known/openid-configuration")
    assert config.json()["token_endpoint"] == f"http://127.0.0.1:8200/{tenant}/oauth2/v2.0/token"
    token = await _azure_token(http, azure)
    answer = await http.get(
        "/secrets/one",
        params={"api-version": "7.6"},
        headers={"authorization": f"Bearer {token}"},
    )
    assert answer.status_code == 404
    assert answer.json()["error"]["code"] == "SecretNotFound"


async def test_the_entra_address_refuses_what_it_should(
    http: httpx.AsyncClient, azure: dict[str, str]
) -> None:
    tenant = azure["AZURE_TENANT_ID"]
    base = {
        "grant_type": "client_credentials",
        "client_id": azure["AZURE_CLIENT_ID"],
        "client_secret": azure["AZURE_CLIENT_SECRET"],
        "scope": VAULT_SCOPE,
    }
    cases = {
        "grant": base | {"grant_type": "password"},
        "scope": base | {"scope": "https://graph.microsoft.com/.default"},
        "client": base | {"client_id": "nobody"},
        "secret": base | {"client_secret": "wrong"},
    }
    for name, form in cases.items():
        response = await http.post(f"/{tenant}/oauth2/v2.0/token", data=form)
        assert response.status_code in (400, 401), name
        assert "error" in response.json(), name
    wrong_tenant = await http.post("/another/oauth2/v2.0/token", data=base)
    assert wrong_tenant.json()["error"] == "unauthorized_client"
    common = await http.post("/common/oauth2/v2.0/token", data=base)
    assert common.json()["error"] == "unauthorized_client"


@pytest.mark.parametrize(
    ("scope", "audience"),
    [
        ("https://vault.azure.net/.default", "https://vault.azure.net"),
        ("https://storage.azure.com/.default", "https://storage.azure.com"),
        ("https://servicebus.azure.net/.default", "https://servicebus.azure.net"),
    ],
)
async def test_each_entra_scope_gives_a_token_for_its_own_audience(
    http: httpx.AsyncClient, azure: dict[str, str], scope: str, audience: str
) -> None:
    response = await http.post(
        f"/{azure['AZURE_TENANT_ID']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": azure["AZURE_CLIENT_ID"],
            "client_secret": azure["AZURE_CLIENT_SECRET"],
            "scope": scope,
        },
    )
    assert response.status_code == 200, response.text
    claims = tokens.check(SECRET, response.json()["access_token"], "azure", datetime.now(UTC))
    assert claims["aud"] == audience
    assert claims["key"] == azure["AZURE_CLIENT_ID"]


async def test_a_token_for_the_storage_scope_is_challenged_by_the_vault(
    http: httpx.AsyncClient, azure: dict[str, str]
) -> None:
    response = await http.post(
        f"/{azure['AZURE_TENANT_ID']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": azure["AZURE_CLIENT_ID"],
            "client_secret": azure["AZURE_CLIENT_SECRET"],
            "scope": "https://storage.azure.com/.default",
        },
    )
    token = response.json()["access_token"]
    answer = await http.get("/secrets/one", headers={"authorization": f"Bearer {token}"})
    assert answer.status_code == 401


async def test_the_vault_challenges_a_call_with_no_token(
    http: httpx.AsyncClient, cloud: FastAPI, azure: dict[str, str]
) -> None:
    response = await http.get("/secrets/one")
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge == (
        f'Bearer authorization="http://127.0.0.1:8200/{azure["AZURE_TENANT_ID"]}", '
        'resource="https://vault.azure.net"'
    )
    assert response.json()["error"]["code"] == "Unauthorized"


async def test_a_vault_token_of_the_wrong_audience_or_a_removed_key_is_challenged(
    http: httpx.AsyncClient, cloud: FastAPI, azure: dict[str, str]
) -> None:
    secret = SECRET
    now = datetime.now(UTC)
    client = azure["AZURE_CLIENT_ID"]
    wrong = tokens.issue(secret, "azure", {"key": client, "aud": "https://x"}, now)
    answer = await http.get("/secrets/one", headers={"authorization": f"Bearer {wrong}"})
    assert answer.status_code == 401
    async with cloud.state.sessions.begin() as session:
        await session.delete(await session.get(CloudKey, client))
    token = await _azure_token_or_none(http, azure)
    assert token is None
    gone = tokens.issue(secret, "azure", {"key": client, "aud": "https://vault.azure.net"}, now)
    answer = await http.get("/secrets/one", headers={"authorization": f"Bearer {gone}"})
    assert answer.status_code == 401


async def _azure_token_or_none(http: httpx.AsyncClient, azure: dict[str, str]) -> str | None:
    response = await http.post(
        f"/{azure['AZURE_TENANT_ID']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": azure["AZURE_CLIENT_ID"],
            "client_secret": azure["AZURE_CLIENT_SECRET"],
            "scope": VAULT_SCOPE,
        },
    )
    return None if response.status_code != 200 else str(response.json()["access_token"])


def oracle_headers(
    private: rsa.RSAPrivateKey,
    method: str,
    path: str,
    body: bytes = b"",
    *,
    when: datetime | None = None,
    names: list[str] | None = None,
    key_id: str = OCI_KEY,
    algorithm: str = "rsa-sha256",
    version: str = "1",
) -> dict[str, str]:
    """The headers of a signed Oracle request, as the official client sends them."""
    date = http_date(when or datetime.now(UTC))
    values = {"date": date, "host": "test"}
    if method in ("POST", "PUT", "PATCH"):
        values |= {
            "content-length": str(len(body)),
            "content-type": "application/json",
            "x-content-sha256": body_digest(body),
        }
    signed = names or ["(request-target)", *values]
    # A name the request does not send is signed with a stand-in, and the server must refuse it.
    lines = [
        (name, f"{method.lower()} {path}" if name == "(request-target)" else values.get(name, "-"))
        for name in signed
    ]
    sig = oci_signature(private, lines)
    params = (
        f'version="{version}",keyId="{key_id}",algorithm="{algorithm}",'
        f'headers="{" ".join(signed)}",signature="{sig}"'
    )
    return values | {"authorization": f"Signature {params}"}


async def oracle_call(
    http: httpx.AsyncClient, method: str, path: str, headers: dict[str, str], body: bytes = b""
) -> httpx.Response:
    return await http.request(method, path, content=body, headers=headers)


async def test_a_signed_oracle_call_passes_and_the_rest_is_refused(
    http: httpx.AsyncClient, oracle: rsa.RSAPrivateKey
) -> None:
    path = "/20180608/secrets"
    good = oracle_headers(oracle, "GET", path)
    answer = await oracle_call(http, "GET", path, good)
    assert answer.status_code == 400
    assert answer.json()["code"] == "MissingParameter"
    assert answer.headers["opc-request-id"]
    body = b'{"name": "a"}'
    post = oracle_headers(oracle, "POST", "/20180608/vaults", body)
    assert (await oracle_call(http, "POST", "/20180608/vaults", post, body)).status_code == 404
    other, _ = rsa_pair()
    wrong_key, _ = rsa_pair()
    vault = "/20180608/vaults"
    bad = {
        "another key signed it": ("GET", path, oracle_headers(wrong_key, "GET", path), b""),
        "the key is not known": (
            "GET",
            path,
            oracle_headers(oracle, "GET", path, key_id="x/y/z"),
            b"",
        ),
        "the algorithm is not rsa-sha256": (
            "GET",
            path,
            oracle_headers(oracle, "GET", path, algorithm="hs256"),
            b"",
        ),
        "the version is not 1": (
            "GET",
            path,
            oracle_headers(oracle, "GET", path, version="2"),
            b"",
        ),
        "the date is too old": (
            "GET",
            path,
            oracle_headers(oracle, "GET", path, when=datetime.now(UTC) - timedelta(minutes=6)),
            b"",
        ),
        "the date is not a date": ("GET", path, good | {"date": "yesterday"}, b""),
        "the date has no zone": (
            "GET",
            path,
            good
            | {
                "date": (datetime.now(UTC) - timedelta(minutes=6)).strftime(
                    "%a, %d %b %Y %H:%M:%S -0000"
                )
            },
            b"",
        ),
        "the host is not signed": (
            "GET",
            path,
            oracle_headers(oracle, "GET", path, names=["(request-target)", "date"]),
            b"",
        ),
        "a signed header is missing": (
            "GET",
            path,
            oracle_headers(
                oracle, "GET", path, names=["(request-target)", "date", "host", "x-extra"]
            ),
            b"",
        ),
        "the body changed": ("POST", vault, post, b'{"name": "b"}'),
        "the length is wrong": ("POST", vault, post | {"content-length": "1"}, body),
        "the body is not signed": (
            "POST",
            vault,
            oracle_headers(oracle, "POST", vault, body, names=["(request-target)", "host", "date"]),
            body,
        ),
        "the scheme is not Signature": ("GET", path, good | {"authorization": "Basic abc"}, b""),
        "a parameter is repeated": (
            "GET",
            path,
            good | {"authorization": good["authorization"] + ',version="1"'},
            b"",
        ),
        "a parameter has no quotes": (
            "GET",
            path,
            good | {"authorization": good["authorization"].replace('"1"', "1", 1)},
            b"",
        ),
        "the signature is not base64": (
            "GET",
            path,
            good | {"authorization": good["authorization"].replace('signature="', 'signature="!')},
            b"",
        ),
    }
    for name, (method, target, headers, sent) in bad.items():
        answer = await oracle_call(http, method, target, headers, sent)
        assert answer.status_code == 401, name
        assert answer.json()["code"] == "NotAuthenticated", name


async def test_an_azure_secret_made_under_another_cloud_secret_is_refused(
    cloud: FastAPI, azure: dict[str, str]
) -> None:
    async with cloud.state.sessions.begin() as session:
        key = await session.get(CloudKey, azure["AZURE_CLIENT_ID"])
        assert key is not None
        key.secret = box("another CLOUD_SECRET").encrypt(b"x")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(cloud), base_url="http://test"
    ) as http:
        response = await http.post(
            f"/{azure['AZURE_TENANT_ID']}/oauth2/v2.0/token",
            data={
                "grant_type": "client_credentials",
                "client_id": azure["AZURE_CLIENT_ID"],
                "client_secret": "x",
                "scope": VAULT_SCOPE,
            },
        )
    assert (response.status_code, response.json()["error"]) == (401, "invalid_client")


def test_a_public_key_that_is_not_rsa_is_refused() -> None:
    ec_key = ec.generate_private_key(ec.SECP256R1())
    pem = ec_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    with pytest.raises(ValueError, match="not an RSA key"):
        auth._verify_rs256(pem.decode(), b"x", b"y")  # pyright: ignore[reportPrivateUsage]


async def test_an_amazon_key_of_another_cloud_or_a_wrong_secret_is_refused(
    aws: Aws, cloud: FastAPI
) -> None:
    target = {
        "x-amz-target": "secretsmanager.GetSecretValue",
        "content-type": "application/x-amz-json-1.1",
    }
    answer = await aws.send("POST", "/", b"{}", target, "secretsmanager")
    assert answer.status_code == 400
    assert answer.json()["__type"] == "ValidationException"
    assert answer.headers["x-amzn-errortype"] == "ValidationException"
    await store_key(cloud, id="not-amazon", cloud="google", settings={})
    other = Aws(aws.http, "not-amazon", "x")
    refused = await other.send("POST", "/", b"{}", target, "secretsmanager")
    assert refused.json()["__type"] == "InvalidClientTokenId"
    wrong = Aws(aws.http, "test-key", "wrong")
    refused = await wrong.send("POST", "/", b"{}", target, "secretsmanager")
    assert refused.status_code == 403
    assert refused.json()["__type"] == "SignatureDoesNotMatch"


def test_the_public_address_defaults_to_the_local_one(cloud_settings: Settings) -> None:
    assert public_url(cloud_settings) == "http://127.0.0.1:8200"
    tls = cloud_settings.model_copy(update={"cloud_tls_cert": "c", "cloud_tls_key": "k"})
    assert public_url(tls) == "https://127.0.0.1:8200"
    named = cloud_settings.model_copy(update={"cloud_public_url": "https://cloud.example/"})
    assert public_url(named) == "https://cloud.example"


def test_tls_needs_both_the_certificate_and_the_key(cloud_settings: Settings) -> None:
    with pytest.raises(ValueError, match="CLOUD_TLS_CERT and CLOUD_TLS_KEY"):
        Settings(cloud_tls_cert="c.pem", cloud_secret=SecretStr("x"))  # pyright: ignore[reportCallIssue]
    assert cloud_settings.cloud_tls_cert is None


def test_the_token_of_a_cloud_is_refused_by_the_other_clouds(cloud_settings: Settings) -> None:
    secret = SECRET
    issued = tokens.issue(secret, "azure", {"key": "k"}, datetime.now(UTC))
    assert tokens.check(secret, issued, "azure", datetime.now(UTC))["key"] == "k"
    with pytest.raises(tokens.TokenError):
        tokens.check(secret, issued, "google", datetime.now(UTC))
