"""Attacks on the secrets service of the four clouds: a caller with no key, with a key for one
prefix, or with a key of another cloud; names reached through ids, ARNs, batches, lists, filters
and page tokens; tokens and signatures that are changed; and values read past their end.

Every test asserts that the attack fails. No cloud is called; every key is made in the test."""

import base64
import json
from collections.abc import AsyncIterator, Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from sqlalchemy import update

from app.cloud.auth import add_key
from app.cloud.keys import make_azure
from app.config import Settings
from app.models import CloudSecret
from app.platforms.aws import sign

from .conftest import SECRET, Aws
from .secrets_support import b64, jwt, rsa_pair, store_key

ALL = ("brk-all", "brk-all-secret")
APP = ("brk-app", "brk-app-secret")
JSON = {"content-type": "application/x-amz-json-1.1"}
OTHER = "VALUE-OTHER-SECRET"
GOOGLE_EMAIL = "svc@local.iam.gserviceaccount.com"
GOOGLE_AUDIENCE = "https://secretmanager.googleapis.com/"


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def keys(cloud: FastAPI, cloud_settings: Settings) -> dict[str, Any]:
    """Amazon keys for all names and for the app- prefix; a Google key each way; an Azure pair."""
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, *ALL, secret_prefix="")
        await add_key(session, SECRET, None, None, *APP, secret_prefix="app-")
        azure_all = dict(
            line.split("=", 1)
            for line in (await make_azure(session, cloud_settings, "")).splitlines()
        )
        azure_app = dict(
            line.split("=", 1)
            for line in (await make_azure(session, cloud_settings, "app-")).splitlines()
        )
    private, public = rsa_pair()
    await store_key(
        cloud,
        id="g-all",
        cloud="google",
        public_key=public,
        settings={"client_email": GOOGLE_EMAIL},
        secret_prefix="",
    )
    await store_key(
        cloud,
        id="g-app",
        cloud="google",
        public_key=public,
        settings={"client_email": GOOGLE_EMAIL},
        secret_prefix="app-",
    )
    return {"google": private, "azure_all": azure_all, "azure_app": azure_app}


def amazon(http: httpx.AsyncClient, key: tuple[str, str]) -> Aws:
    return Aws(http, *key)


async def amazon_call(client: Aws, op: str, **params: object) -> tuple[int, dict[str, Any]]:
    body = json.dumps(params).encode()
    headers = JSON | {"x-amz-target": f"secretsmanager.{op}"}
    response = await client.send("POST", "/", body, headers, "secretsmanager")
    return response.status_code, response.json()


def google_token(private: rsa.RSAPrivateKey, key_id: str, now: datetime | None = None) -> str:
    issued = int((now or datetime.now(UTC)).timestamp())
    claims = {
        "iss": GOOGLE_EMAIL,
        "aud": GOOGLE_AUDIENCE,
        "iat": issued,
        "exp": issued + 600,
    }
    return jwt(private, {"alg": "RS256", "kid": key_id}, claims)


async def google(
    http: httpx.AsyncClient,
    method: str,
    path: str,
    token: str,
    json: object = None,
    content: bytes | None = None,
    params: dict[str, str] | None = None,
) -> httpx.Response:
    headers = {"authorization": f"Bearer {token}"}
    return await http.request(
        method, path, headers=headers, json=json, content=content, params=params
    )


async def make_amazon(http: httpx.AsyncClient, name: str, value: str) -> str:
    status, data = await amazon_call(
        amazon(http, ALL), "CreateSecret", Name=name, SecretString=value
    )
    assert status == 200, data
    return data["ARN"]


def azure_token(
    http: httpx.AsyncClient, creds: dict[str, str]
) -> Coroutine[Any, Any, httpx.Response]:
    tenant = creds["AZURE_TENANT_ID"]
    return http.post(
        f"/{tenant}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": creds["AZURE_CLIENT_ID"],
            "client_secret": creds["AZURE_CLIENT_SECRET"],
            "scope": "https://vault.azure.net/.default",
        },
    )


@pytest.fixture
async def others(http: httpx.AsyncClient, keys: dict[str, Any]) -> str:
    """A secret outside the app- prefix, made through each cloud. Returns its Amazon ARN."""
    arn = await make_amazon(http, "other-x", OTHER)
    await make_amazon(http, "app-x", "VALUE-APP")
    azure = (await azure_token(http, keys["azure_all"])).json()["access_token"]
    await http.put(
        "/secrets/other-x?api-version=7.4",
        json={"value": OTHER},
        headers={"authorization": f"Bearer {azure}"},
    )
    private = keys["google"]
    token = google_token(private, "g-all")
    await google(
        http,
        "POST",
        "/v1/projects/p/secrets?secretId=other-x",
        token,
        json={"replication": {"automatic": {}}},
    )
    await google(
        http,
        "POST",
        "/v1/projects/p/secrets/other-x:addVersion",
        token,
        json={"payload": {"data": b64(OTHER.encode())}},
    )
    return arn


# Amazon: a key for app- must never reach other-x, by name, ARN, batch, filter or page token.


async def test_amazon_batch_get_does_not_return_another_prefix(
    http: httpx.AsyncClient, others: str
) -> None:
    _, data = await amazon_call(
        amazon(http, APP), "BatchGetSecretValue", SecretIdList=["app-x", "other-x"]
    )
    assert OTHER not in json.dumps(data)


async def test_amazon_batch_filter_does_not_list_another_prefix(
    http: httpx.AsyncClient, others: str
) -> None:
    _, data = await amazon_call(
        amazon(http, APP),
        "BatchGetSecretValue",
        Filters=[{"Key": "name", "Values": ["other"]}],
    )
    assert OTHER not in json.dumps(data)
    assert "other-x" not in json.dumps(data)


async def test_amazon_arn_of_another_prefix_is_not_readable(
    http: httpx.AsyncClient, others: str
) -> None:
    status, data = await amazon_call(amazon(http, APP), "GetSecretValue", SecretId=others)
    assert status != 200
    assert OTHER not in json.dumps(data)


async def test_amazon_partial_name_of_another_prefix_is_not_readable(
    http: httpx.AsyncClient, others: str
) -> None:
    status, data = await amazon_call(amazon(http, APP), "DescribeSecret", SecretId="other")
    assert status != 200
    assert "other-x" not in json.dumps(data)


async def test_amazon_list_filter_does_not_reveal_another_prefix(
    http: httpx.AsyncClient, others: str
) -> None:
    _, data = await amazon_call(
        amazon(http, APP), "ListSecrets", Filters=[{"Key": "name", "Values": ["other"]}]
    )
    assert "other-x" not in json.dumps(data)


async def test_amazon_page_token_from_all_names_shows_no_other_prefix(
    http: httpx.AsyncClient, others: str
) -> None:
    await make_amazon(http, "app-y", "VALUE-Y")
    _, first = await amazon_call(amazon(http, ALL), "ListSecrets", MaxResults=1)
    token = first["NextToken"]
    _, data = await amazon_call(amazon(http, APP), "ListSecrets", MaxResults=10, NextToken=token)
    names = [item["Name"] for item in data.get("SecretList", [])]
    assert all(name.startswith("app-") for name in names)


async def test_amazon_tag_of_another_prefix_is_refused(
    http: httpx.AsyncClient, others: str
) -> None:
    status, data = await amazon_call(
        amazon(http, APP),
        "TagResource",
        SecretId="other-x",
        Tags=[{"Key": "k", "Value": "v"}],
    )
    assert status != 200
    assert "other-x" not in json.dumps(data.get("Message", ""))


# Google: the same key, through paths, encoded paths, lists and page tokens.


async def test_google_access_of_another_prefix_is_refused(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    token = google_token(keys["google"], "g-app")
    for path in (
        "/v1/projects/p/secrets/other-x/versions/latest:access",
        "/v1/projects/p/secrets/other%2Dx/versions/latest:access",
        "/v1/projects/p/secrets/other-x%3Aaccess",
        "/v1/projects/p/secrets/app-x%2F..%2Fother-x/versions/1:access",
        "/v1/projects/p/secrets/other-x/versions/1:access",
    ):
        response = await google(http, "GET", path, token)
        assert response.status_code != 200, path
        assert OTHER not in response.text, path


async def test_google_list_and_page_token_do_not_show_another_prefix(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    all_token = google_token(keys["google"], "g-all")
    first = (await google(http, "GET", "/v1/projects/p/secrets?pageSize=1", all_token)).json()
    app_token = google_token(keys["google"], "g-app")
    response = await google(
        http,
        "GET",
        f"/v1/projects/p/secrets?pageSize=10&pageToken={first.get('nextPageToken', '')}",
        app_token,
    )
    assert "other-x" not in response.text


async def test_google_token_from_another_key_has_no_access_to_its_secrets(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    unknown = google_token(keys["google"], "no-such-key")
    response = await google(http, "GET", "/v1/projects/p/secrets/other-x", unknown)
    assert response.status_code in (401, 403, 404)
    assert OTHER not in response.text


# Azure: a key for app- through its vault addresses.


async def test_azure_read_of_another_prefix_is_refused(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    token = (await azure_token(http, keys["azure_app"])).json()["access_token"]
    for path in ("/secrets/other-x", "/secrets/other-x/", "/secrets/other%2Dx"):
        response = await http.get(
            f"{path}?api-version=7.4", headers={"authorization": f"Bearer {token}"}
        )
        assert response.status_code != 200, path
        assert OTHER not in response.text, path


async def test_azure_token_of_another_cloud_is_refused_on_google_and_amazon(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    azure = (await azure_token(http, keys["azure_all"])).json()["access_token"]
    google_response = await google(
        http, "GET", "/v1/projects/p/secrets/other-x/versions/latest:access", azure
    )
    assert google_response.status_code in (401, 403)
    assert OTHER not in google_response.text
    amazon_response = await http.post(
        "/",
        content=b"{}",
        headers=JSON
        | {
            "x-amz-target": "secretsmanager.GetSecretValue",
            "authorization": f"Bearer {azure}",
        },
    )
    assert amazon_response.status_code != 200
    assert OTHER not in amazon_response.text


# Sign-in: a token or grant changed in any way is refused.


async def test_a_google_jwt_with_no_signature_or_alg_none_is_refused(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    private = keys["google"]
    token = google_token(private, "g-all")
    head, body, _ = token.split(".")
    unsigned = f"{head}.{body}."
    none_head = base64.urlsafe_b64encode(b'{"alg":"none","kid":"g-all"}').rstrip(b"=").decode()
    none = f"{none_head}.{body}."
    for bad in (unsigned, none):
        response = await google(http, "GET", "/v1/projects/p/secrets/other-x", bad)
        assert response.status_code == 401
        assert OTHER not in response.text


async def test_a_google_jwt_with_a_changed_claim_is_refused(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    token = google_token(keys["google"], "g-app")
    head, body, sig = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(body + "=="))
    claims["exp"] += 100000
    changed = b64(json.dumps(claims).encode())
    response = await google(
        http,
        "GET",
        "/v1/projects/p/secrets/other-x/versions/latest:access",
        f"{head}.{changed}.{sig}",
    )
    assert response.status_code == 401


async def test_an_azure_token_with_a_changed_cloud_claim_is_refused(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    token = (await azure_token(http, keys["azure_all"])).json()["access_token"]
    payload, mac = token.split(".")
    body = json.loads(base64.urlsafe_b64decode(payload + "=="))
    body["cloud"] = "google"
    forged = f"{b64(json.dumps(body, sort_keys=True).encode())}.{mac}"
    response = await http.get(
        "/secrets/other-x?api-version=7.4", headers={"authorization": f"Bearer {forged}"}
    )
    assert response.status_code != 200
    assert OTHER not in response.text


async def test_a_token_of_a_removed_key_stops_working(
    cloud: FastAPI, http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    from app.models import CloudKey

    token = google_token(keys["google"], "g-app")
    async with cloud.state.sessions.begin() as session:
        row = await session.get(CloudKey, "g-app")
        assert row is not None
        await session.delete(row)
    response = await google(
        http, "GET", "/v1/projects/p/secrets/app-x/versions/latest:access", token
    )
    assert response.status_code == 401


# Values read past their end.


async def test_a_google_version_past_its_scheduled_destroy_is_not_read(
    cloud: FastAPI, http: httpx.AsyncClient, keys: dict[str, Any]
) -> None:
    token = google_token(keys["google"], "g-all")
    await google(
        http,
        "POST",
        "/v1/projects/p/secrets?secretId=app-z",
        token,
        json={"replication": {"automatic": {}}},
    )
    await google(
        http,
        "POST",
        "/v1/projects/p/secrets/app-z:addVersion",
        token,
        json={"payload": {"data": b64(b"VALUE-Z")}},
    )
    await google(
        http,
        "POST",
        "/v1/projects/p/secrets/app-z/versions/1:disable",
        token,
        json={},
    )
    from app.models import CloudSecretVersion

    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(CloudSecretVersion)
            .where(CloudSecretVersion.state == "DISABLED")
            .values(settings={"scheduled_destroy_time": past})
        )
    response = await google(http, "GET", "/v1/projects/p/secrets/app-z/versions/1:access", token)
    assert response.status_code != 200
    assert "VALUE-Z" not in response.text


async def test_a_secret_past_its_purge_time_is_not_read_even_before_the_loop(
    cloud: FastAPI, http: httpx.AsyncClient, keys: dict[str, Any]
) -> None:
    app = amazon(http, ALL)
    await amazon_call(app, "CreateSecret", Name="app-old", SecretString="VALUE-OLD")
    past = datetime.now(UTC) - timedelta(minutes=1)
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(CloudSecret).where(CloudSecret.name == "app-old").values(purge_at=past)
        )
    status, data = await amazon_call(app, "GetSecretValue", SecretId="app-old")
    assert status != 200
    assert "VALUE-OLD" not in json.dumps(data)


# Big input and odd input must not hold the server or reach a value.


async def test_a_body_over_the_limit_is_refused_without_a_value(
    http: httpx.AsyncClient, keys: dict[str, Any]
) -> None:
    big = b"x" * (9 * 1024 * 1024)
    response = await http.post(
        "/",
        content=big,
        headers=JSON | {"x-amz-target": "secretsmanager.ListSecrets"},
    )
    assert response.status_code == 413


async def test_a_nul_character_in_a_name_is_refused_not_stored(
    http: httpx.AsyncClient, keys: dict[str, Any]
) -> None:
    status, data = await amazon_call(
        amazon(http, ALL), "CreateSecret", Name="app-\u0000x", SecretString="v"
    )
    assert status != 200
    assert "\x00" not in json.dumps(data)


async def test_an_authorization_header_of_a_hundred_thousand_bytes_is_refused(
    http: httpx.AsyncClient, keys: dict[str, Any]
) -> None:
    response = await http.get(
        "/v1/projects/p/secrets",
        headers={"authorization": "Bearer " + "a" * 100000},
    )
    assert response.status_code == 401


async def test_the_controls_read_the_value_with_the_right_key(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    status, data = await amazon_call(amazon(http, ALL), "GetSecretValue", SecretId="other-x")
    assert status == 200 and data["SecretString"] == OTHER
    token = google_token(keys["google"], "g-all")
    response = await google(
        http, "GET", "/v1/projects/p/secrets/other-x/versions/latest:access", token
    )
    assert response.status_code == 200, response.text
    azure = (await azure_token(http, keys["azure_all"])).json()["access_token"]
    response = await http.get(
        "/secrets/other-x?api-version=7.4", headers={"authorization": f"Bearer {azure}"}
    )
    assert response.status_code == 200, response.text


async def test_a_nul_in_a_lookup_key_is_refused_not_a_crash(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    status, data = await amazon_call(amazon(http, ALL), "GetSecretValue", SecretId="app-\u0000")
    assert 400 <= status < 500, data
    response = await google(
        http, "GET", "/v1/projects/p/secrets/app%00", google_token(keys["google"], "g-app")
    )
    assert 400 <= response.status_code < 500, response.text
    azure = (await azure_token(http, keys["azure_app"])).json()["access_token"]
    response = await http.get(
        "/secrets/app%00?api-version=7.4", headers={"authorization": f"Bearer {azure}"}
    )
    assert 400 <= response.status_code < 500, response.text


async def test_an_amazon_value_of_more_than_64_kb_in_bytes_is_refused(
    http: httpx.AsyncClient, keys: dict[str, Any]
) -> None:
    status, data = await amazon_call(
        amazon(http, ALL), "CreateSecret", Name="app-big", SecretString="\u00e9" * 40000
    )
    assert status != 200, data


async def test_a_google_value_of_more_than_64_kb_is_refused(
    http: httpx.AsyncClient, keys: dict[str, Any]
) -> None:
    token = google_token(keys["google"], "g-all")
    await google(
        http,
        "POST",
        "/v1/projects/p/secrets?secretId=app-big2",
        token,
        json={"replication": {"automatic": {}}},
    )
    response = await google(
        http,
        "POST",
        "/v1/projects/p/secrets/app-big2:addVersion",
        token,
        json={"payload": {"data": b64(b"x" * (64 * 1024 + 1))}},
    )
    assert response.status_code == 400


async def test_a_deeply_nested_body_is_refused_as_bad_json(
    http: httpx.AsyncClient, keys: dict[str, Any]
) -> None:
    body = b"[" * 200000 + b"]" * 200000
    headers = JSON | {"x-amz-target": "secretsmanager.ListSecrets"}
    response = await amazon(http, ALL).send("POST", "/", body, headers, "secretsmanager")
    assert 400 <= response.status_code < 500


async def test_azure_deleted_and_listed_secrets_of_another_prefix_stay_hidden(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    all_token = (await azure_token(http, keys["azure_all"])).json()["access_token"]
    app_token = (await azure_token(http, keys["azure_app"])).json()["access_token"]
    await make_amazon(http, "app-two", "VALUE-TWO")
    await http.put(
        "/secrets/app-two?api-version=7.4",
        json={"value": "VALUE-TWO"},
        headers={"authorization": f"Bearer {all_token}"},
    )
    await http.delete(
        "/secrets/other-x?api-version=7.4", headers={"authorization": f"Bearer {all_token}"}
    )
    bearer = {"authorization": f"Bearer {app_token}"}
    deleted = await http.get("/deletedsecrets/other-x?api-version=7.4", headers=bearer)
    assert deleted.status_code != 200
    recover = await http.post("/deletedsecrets/other-x/recover?api-version=7.4", headers=bearer)
    assert recover.status_code != 200
    listed = await http.get("/deletedsecrets?api-version=7.4&maxresults=1", headers=bearer)
    assert "other-x" not in listed.text
    first = await http.get("/secrets?api-version=7.4&maxresults=1", headers=bearer)
    assert "other-x" not in first.text
    all_list = await http.get(
        "/deletedsecrets?api-version=7.4&maxresults=1",
        headers={"authorization": f"Bearer {all_token}"},
    )
    next_link = all_list.json().get("nextLink", "")
    if next_link:
        rest = await http.get(next_link.replace("http://test", ""), headers=bearer)
        assert "other-x" not in rest.text


async def test_amazon_restore_of_another_prefix_is_refused(
    http: httpx.AsyncClient, others: str
) -> None:
    await amazon_call(amazon(http, ALL), "DeleteSecret", SecretId="other-x")
    status, data = await amazon_call(amazon(http, APP), "RestoreSecret", SecretId="other-x")
    assert status != 200, data
    status, data = await amazon_call(
        amazon(http, APP), "DeleteSecret", SecretId="other-x", ForceDeleteWithoutRecovery=True
    )
    assert status != 200, data


async def test_google_filter_of_another_prefix_shows_nothing(
    http: httpx.AsyncClient, keys: dict[str, Any], others: str
) -> None:
    token = google_token(keys["google"], "g-app")
    response = await google(http, "GET", "/v1/projects/p/secrets?filter=name:other", token)
    assert "other-x" not in response.text


async def test_an_unsigned_second_amazon_target_header_is_refused(
    http: httpx.AsyncClient, others: str
) -> None:
    """A signed read of other-x, with an unsigned extra x-amz-target: the extra must not count."""
    body = json.dumps({"SecretId": "other-x"}).encode()
    signed = {
        "host": "test",
        "content-type": JSON["content-type"],
        "x-amz-target": "secretsmanager.GetSecretValue",
    }
    auth = sign(
        "POST",
        httpx.URL("http://test/"),
        signed,
        body,
        access_key=ALL[0],
        secret_key=ALL[1],
        region="us-east-1",
        service="secretsmanager",
        when=datetime.now(UTC),
    )
    headers = httpx.Headers(
        [
            ("x-amz-target", "secretsmanager.DeleteSecret"),
            ("host", "test"),
            ("content-type", JSON["content-type"]),
            ("x-amz-target", "secretsmanager.GetSecretValue"),
            *auth.items(),
        ]
    )
    response = await http.post("/", content=body, headers=headers)
    assert response.status_code != 200, response.text
    status, data = await amazon_call(amazon(http, ALL), "GetSecretValue", SecretId="other-x")
    assert status == 200 and data["SecretString"] == OTHER
